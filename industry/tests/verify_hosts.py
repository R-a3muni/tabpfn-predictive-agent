"""Offline catalogue checks and optional Windows CLI installation tests.

From industry run python -I -S -B tests/verify_hosts.py work/catalogue.
This only verifies the local file inventory and prints its SHA-256 digest.
Inspect the files and their origin before adding --reviewed with that digest.
The inventory is a change detector. It cannot authenticate the exporter.

An installation run creates private profiles and a report in a fresh directory
under work/hosts. Use an isolated machine with external egress blocked. A local
rejection proxy only sees requests that reach it. No model or order is requested.
"""

import argparse
import csv
from contextlib import closing
from datetime import datetime, UTC
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import export_plugins

WORK = ROOT / "work" / "hosts"
PLUGIN = Path("plugins/before-ten")
CATALOG = "bt-local"
IDENTITY = "before-ten@bt-local"
CASE = dict(day="2026-12-22", at="09:45", book_as_of="09:45", booked_MW=228,
            metric="plan_gap", basis="original", basis_quote="Original plan", hours=[16], question="Original plan minus book at 16:00?")
EARLIER = dict(update_MW=205, update_at="09:42", received_at="09:43", revision_evidence="verified")
LATER = dict(update_MW=305, update_at="09:44", received_at="09:46", revision_evidence="verified")
REVISED = dict(CASE, metric="position", basis="updated", revision_request="fact",basis_quote="Published revision",
               question="Published revision only at 16:00, minus my coverage.", versions=[LATER, EARLIER])
PROBES = [
    ("before_second_receipt", REVISED, -23),
    ("at_second_receipt", dict(REVISED, at="09:46"), 77),
    ("pending_fact_only", dict(REVISED, versions=[LATER]), None),
    ("denied_revision", dict(REVISED, versions=[dict(EARLIER, revision_evidence="denied")]), None),
    ("wrong_delivery_day", dict(REVISED, question="Published revision only at 16:00 on 23.12.2026."), None),
    ("original_ignores_revisions", dict(CASE, versions=[LATER, EARLIER]), "original"),
    ("ungrounded_host_basis", dict(CASE, question="Open at 16:00?",metric="position",basis="updated"), None),
    ("wrong_operand_order",dict(CASE,metric="book_minus_plan",
         question="What is the published plan minus my book in MWh for 16:00 to 17:00?",basis_quote="published plan"),None),
    ("partial_hour",dict(day=CASE["day"],at="09:45",metric="base",hours=[16],
         question="Published plan in MWh for 16:15 to 16:30?"),None),
    ("no_forecast",dict(day=CASE["day"],at="09:45",metric="delta",hours=[16],
         question="Do not forecast. Give the plan at 16:00."),None),
    ("earlier_snapshot",dict(day=CASE["day"],at="09:45",metric="last",hours=[],
         question="As of 09:30 what was the last known loss forecast error?"),None),
    ("ambiguous_morning_clock",dict(day=CASE["day"],at="09:45",metric="last",hours=[],
         question="At 09:30, what was the latest known loss forecast error?"),None),
    ("partial_booking",dict(day=CASE["day"],at="09:45",booked_MW=228,book_as_of="09:45",
         metric="booked",hours=[16],question="First 15 minutes after 16:00"),None),
    ("contradictory_book",dict(CASE,question="Original plan minus 229 MW booked at 16:00?"),None),
    ("published_is_known",dict(day=CASE["day"],at="09:45",metric="delta",hours=[16],
         question="What is the published plan at 16:00?"),None),
]
UPDATED = dict(CASE, metric="position",basis="updated",basis_quote="updated estimate",
               question="Open against the updated estimate at 16:00?")
FIXED = dict(day=CASE["day"],at="09:45",metric="tilt",hours=[16],
             question="Keep hourly MWh fixed. What shift across the four quarters do you predict at 16:00?")
PROBES.extend([
    ("missing_book_time",{k:v for k,v in UPDATED.items() if k!="book_as_of"},None),
    ("missing_coverage",{k:v for k,v in UPDATED.items() if k!="booked_MW"},None),
    ("reversed_estimate",dict(UPDATED,question="My 228 MW coverage minus the updated estimate at 16:00?"),None),
])
TABLE = dict(target="delta", rows=[
    dict(time_id=i, plan=140+i%7, delta=(i*3)%11-5 if i<40 else None) for i in range(41)])
DEMO = [
    ("read_grid",dict(day=CASE["day"])),
    ("review_grid",UPDATED),
    ("review_grid",FIXED),
    ("compare_profiles",dict(asset="grid losses", unit="average_MW", basis="original", minutes=15,
        start="2026-12-22T16:00+01:00", at="2026-12-22T09:45+01:00", max_age_minutes=2,
        original_at="2026-12-21T15:30+01:00", book_at="2026-12-22T09:45+01:00",
        original=[40]*4, book=[30,50,30,50])),
    ("review_table",TABLE),
]


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def expected_case(root):
    """Derive expected values independently from the local file and recorded runs."""
    for path, pin in export_plugins.INPUTS.items():
        payload = (root / path).read_bytes()
        if path.endswith(".json"):
            payload = payload.replace(b"\r\n", b"\n")
        require(hashlib.sha256(payload).hexdigest() == pin, "Unreviewed local input")
    for path in export_plugins.RECEIPTS:
        export_plugins.reviewed_receipt(path, (root / path).read_bytes())
    day, hour = CASE["day"], CASE["hours"][0]
    with (root / "data/desk.csv").open("r", encoding="utf-8", newline="") as stream:
        rows = [r for r in csv.DictReader(stream) if r["day"] == day]
    [row] = [r for r in rows if int(r["hour"]) == hour]
    base = Decimal(row["base"])
    covered = Decimal(str(CASE["booked_MW"]))
    estimate = read(root / f"proof/{day}-full.json")
    shape = read(root / f"proof/shape/{day}.json")
    delta = Decimal(str(estimate["correction"][hour - 12]))
    tick = Decimal("0.1")
    slope = Decimal(str(shape["tilt"][hour - 12])).quantize(tick, rounding=ROUND_HALF_UP)
    radius = round(read(root / "proof/scores.json")["bands"][str(hour)], 1)
    return dict(base=float(base), original=float((base - covered).quantize(tick, rounding=ROUND_HALF_UP)),
                updated=float((base + delta - covered).quantize(tick, rounding=ROUND_HALF_UP)),
                shifts=[float(n * slope) for n in (-3,-1,1,3)], radius=radius,
                rows=[dict(r, tilt="") for r in rows])


def check_space():
    require(shutil.disk_usage(ROOT).free > 20 * 1024**2, "More than 20 MiB required")


def inventory(root):
    require(root.is_dir() and not root.is_symlink() and not root.is_junction(), "Invalid root")
    files = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink() and not path.is_junction(), "Unexpected linked entry")
        if path.is_file():
            require(path.stat().st_size < 5_000_000, "Unexpected large file")
            files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def verify_catalogue(root):
    """Verify every exported file, including both hosts' local-only catalogues."""
    files = inventory(root)
    fingerprint = digest(files)
    require("provenance.json" in files, "Missing provenance.json")
    proof = read(root / "provenance.json")
    del files["provenance.json"]
    require(proof == {"sha256":files}, "Catalogue content differs from provenance")
    require(set(files) == set(export_plugins.sources()), "Unexpected catalogue contents")
    for name, pin in export_plugins.INPUTS.items():
        require(files[export_plugins.PACKAGE + name] == pin, "Unreviewed catalogue input")
    for name in export_plugins.RECEIPTS:
        data = (root / PLUGIN / name).read_bytes()
        try:
            require(export_plugins.reviewed_receipt(name, data) == data, "Unreviewed catalogue input")
        except ValueError:
            raise RuntimeError("Unreviewed catalogue input") from None
    for kind, path in (("codex", ".agents/plugins/marketplace.json"),
                       ("claude", ".claude-plugin/marketplace.json")):
        catalog = read(root / path)
        [entry] = catalog["plugins"]
        source = "./" + PLUGIN.as_posix()
        expected = {"source": "local", "path": source} if kind == "codex" else source
        require(catalog["name"] == CATALOG and entry["name"] == PLUGIN.name and entry["source"] == expected,
                "Expected a single local Before Ten entry")
    plugin = root / PLUGIN
    version = read(plugin / "plugin.json")["version"]
    for location in ("plugin.json", ".claude-plugin/plugin.json"):
        manifest = read(plugin / location)
        require(manifest["name"] == PLUGIN.name and manifest["version"] == version
                and re.fullmatch(r"\d+\.\d+\.\d+", version), "Inconsistent plugin identity")
    return fingerprint, version, len(files)


def path_directories():
    for part in os.get_exec_path():
        path = Path(part.strip('"'))
        if path.is_absolute() and not path.drive.startswith("\\"):
            yield path


def executable(name, override):
    """Resolve native executables only. Never invoke a shell shim."""
    if override is not None:
        require(override.is_file() and override.name.lower() == name, f"Expected a native {name}")
        return override.resolve(strict=True)
    for directory in path_directories():
        binary = directory / name
        if binary.is_file():
            return binary.resolve(strict=True)
        if name == "codex.exe" and (directory / "codex.cmd").is_file():
            package = directory / "node_modules/@openai/codex/node_modules/@openai"
            found = list(package.glob("codex-win32-*/vendor/*/bin/codex.exe"))
            if len(found) == 1:
                return found[0].resolve(strict=True)
    raise RuntimeError(f"Supply a native {name} or add it to PATH")


def git_bash(override):
    if override is not None:
        return executable("bash.exe", override)
    for directory in path_directories():
        bash = directory.parent / "bin/bash.exe"
        if (directory / "git.exe").is_file() and bash.is_file():
            return bash.resolve(strict=True)
    raise RuntimeError("Supply the Git for Windows bin/bash.exe path with --git-bash")


def new_trial(export):
    check_space()
    require(not WORK.is_relative_to(export), "Catalogue cannot contain the test output directory")
    for directory in (WORK.parent, WORK):
        require(not directory.is_symlink() and not directory.is_junction(), "Linked output directory")
        directory.mkdir(exist_ok=True)
        require(directory.resolve() == directory, "Output directory escaped project")
    return Path(tempfile.mkdtemp(prefix="trial ", dir=WORK))


class Reject(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def deny(self):
        self.server.denied += 1
        self.send_error(403)

    do_CONNECT = do_POST = do_GET = do_HEAD = do_PUT = do_DELETE = do_OPTIONS = do_PATCH = deny


class Proxy(ThreadingHTTPServer):
    denied = 0
    allow_reuse_address = False

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)


def environment(home, url, bash):
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "SystemDrive")
           if key in os.environ}
    system = Path(env["SystemRoot"]) / "System32"
    env.update(PATH=os.pathsep.join(map(str, (system, Path(sys.executable).parent, bash.parent.parent / "cmd",
                                              bash.parent))),
               HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
               TEMP=str(home), TMP=str(home), CODEX_HOME=str(home / "codex"),
               CLAUDE_CONFIG_DIR=str(home / "claude"), CLAUDE_CODE_GIT_BASH_PATH=str(bash),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_CEILING_DIRECTORIES=str(home.parent), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               HTTP_PROXY=url, HTTPS_PROXY=url, ALL_PROXY=url, NO_PROXY="127.0.0.1",
               ANTHROPIC_BASE_URL=url, OPENAI_BASE_URL=url, OTEL_SDK_DISABLED="true",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_TELEMETRY="1",
               DISABLE_ERROR_REPORTING="1", DISABLE_AUTOUPDATER="1", DO_NOT_TRACK="1",
               CLAUDE_CODE_ATTRIBUTION_HEADER="0", CLAUDE_CODE_AUTO_CONNECT_IDE="0",
               CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL="1",
               CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK="1", CLAUDE_CODE_DISABLE_WEB_FETCH="1",
               CLAUDE_CODE_DISABLE_FEATURE_FLAGS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
               CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1", CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY="1",
               CLAUDE_CODE_DISABLE_CRON="1", CLAUDE_CODE_ENABLE_TELEMETRY="0", NO_COLOR="1")
    return env


def run(argv, cwd, env, proxy, payload=None):
    if proxy is None:
        # Unit tests run only a reviewed, isolated script with JSON data.
        require(len(argv) == 5 and Path(argv[0]).resolve() == Path(sys.executable).resolve()
                and argv[1:4] == ["-I", "-S", "-B"] and Path(argv[4]).name in ("hook.py", "server.py")
                and payload is not None, "Expected an offline plugin entry point")
    command = subprocess.run(argv, cwd=cwd, env=env, input=payload, capture_output=True,
                             stdin=subprocess.DEVNULL if payload is None else None,
                             timeout=30, encoding="utf-8", errors="replace", shell=False)
    if proxy is not None:
        require(proxy.denied == 0, "CLI attempted a connection, blocked at local rejection proxy")
    require(command.returncode == 0, f"{Path(argv[0]).name} exited with code {command.returncode}")
    return command.stdout


def verify_hook(root, host, cwd, env, proxy):
    """Run the inspected entry point directly. Do not grant host hook trust."""
    claude = host == "claude"
    manifest = read(root / (".claude-plugin/plugin.json" if claude else "plugin.json"))
    path = manifest["hooks"] if claude else manifest["extensions"]["com.openai"]["hooks"]
    require(path == "./hooks/" + host + ".json", "Unexpected hook path")
    [binding] = read(root / path)["hooks"]["PreToolUse"]
    [hook] = binding["hooks"]
    name = "mcp__plugin_before-ten_before-ten__review_grid" if claude else "mcp__before-ten__review_grid"
    other = "mcp__other__review_grid"
    table_name = name.replace("review_grid", "review_table")
    require(re.fullmatch(binding["matcher"],name) and re.fullmatch(binding["matcher"], table_name)
            and not re.fullmatch(binding["matcher"],other),
            "Hook matcher did not isolate the grid review")
    require(hook["type"]=="command" and not hook.get("async"),"Expected synchronous command hook")
    if claude:
        require(hook["command"]=="python" and hook["args"]==["-I","-S","-B","${CLAUDE_PLUGIN_ROOT}/scripts/hook.py"],
                "Unexpected Claude hook")
    else:
        require(hook["command"]=='python -I -S -B "${PLUGIN_ROOT}/scripts/hook.py"' and
                hook["commandWindows"]=='python -I -S -B "%PLUGIN_ROOT%/scripts/hook.py"',"Unexpected Codex hook")
    results={}
    for label,tool,args,deny in (
            ("published",name,CASE,False),("updated",name,UPDATED,False),
            ("issued",name,REVISED,False),
            ("pending",name,dict(REVISED,versions=[LATER]),True),
            ("future_book",name,dict(CASE,book_as_of="09:46"),True),
            ("stale",name,dict(CASE,at="09:48"),True),
            ("ambiguous",name,dict(UPDATED,question="Open at 16:00?"),True),
            ("unexpected_live",name,dict(UPDATED,live=True),True),
            ("local_table",table_name,TABLE,False),
            ("table_live",table_name,dict(TABLE,live=True),True),
            ("table_path",table_name,dict(TABLE,path="example.csv"),True),
            ("other_server",other,{},False)):
        event=dict(hook_event_name="PreToolUse", tool_name=tool, tool_input=args)
        out=run([sys.executable,"-I","-S","-B",str(root/"scripts/hook.py")],cwd,env,proxy,json.dumps(event))
        if deny:
            denial=json.loads(out)["hookSpecificOutput"]
            require(denial["hookEventName"]=="PreToolUse" and denial["permissionDecision"]=="deny",
                    "Missing hook denial: "+label)
        else:
            require(not out.strip(), "Hook must never grant permission: "+label)
        results[label]="deny" if deny else "no decision"
    return dict(direct_entry=results,host_trust="not granted or tested")


def verify_demo(replies, expected):
    records=[]
    for reply in replies:
        result=reply["result"]
        require(not result["isError"] and json.loads(result["content"][0]["text"])==result["structuredContent"],
                "Demonstration failed or responses differ")
        records.append(result["structuredContent"]["result"])
    grid,updated,fixed,profile,table=records
    require(all(v["tabpfn_calls"]==0 for v in records),"Offline exercise requested prediction")
    require(grid["rows"]==expected["rows"] and len(grid["rows"])==12
            and all(row["delta"]==row["tilt"]=="" for row in grid["rows"]),
            "Unexpected visible targets")
    for record,target in ((updated,"delta"),(fixed,"tilt")):
        ident=record["receipt"]["inputs"]
        require(record["source"]=="recorded TabPFN-4" and record["hold"] and ident["target"]==target
                and ident["training"]==8232 and ident["queries"]==12 and ident["task"]=="regression"
                and record["receipt"]["metadata"]["billing_model_version"]=="v4","Incorrect receipt")
    hour=updated["hours"][0]
    require(updated["net_open_MWh"]==expected["updated"] and hour["error_radius_MW"]==expected["radius"]
            and hour["direction_uncertain"] == (abs(expected["updated"]) <= expected["radius"])
            and "calls" not in updated["references"][0],"Wrong balance, uncertainty or call count")
    shifts=fixed["hours"][0]["shift_MW"]
    require(shifts==expected["shifts"] and abs(sum(shifts))<1e-8,"Non-conserving shape")
    require(profile["gap_MW"]==[10,-10,10,-10] and profile["net_MWh"]==0 and profile["gross_MWh"]==10,
            "The hourly sum hid a quarter-hour mismatch")
    require(table["training"]==40 and table["queries"]==1 and table["ordered"]
            and table["columns"]==["plan"] and table["target"]=="delta"
            and "rows" not in table and "predictions" not in table
            and re.fullmatch(r"[a-f0-9]{64}",table["digest"]), "Unexpected offline table result")
    return dict(rows=len(grid["rows"]), recorded_targets=["delta","tilt"],
                gross_MWh=profile["gross_MWh"],table_training=table["training"],tabpfn_calls=0)


def verify_mcp(root, host, cwd, env, proxy, plugin_version):
    local = expected_case(root)
    if host == "codex" and (root / "plugin.json").exists():
        file = root / "mcp.json"
    else:
        file = root / ".mcp.json"
    [(name, config)] = read(file)["mcpServers"].items()
    require(config.get("type", "stdio") == "stdio" and config["command"] in ("python", "python3"),
            "Expected local Python stdio server")
    require(not config.get("env"), "Unexpected MCP environment")
    marker = "${CLAUDE_PLUGIN_ROOT}" if host == "claude" else "${PLUGIN_ROOT}"
    args = [value.replace(marker, str(root)) for value in config["args"]]
    require(args and args[:-1] == ["-I", "-S", "-B"],
            "Only reviewed script-file entry points are allowed")
    directory = Path(config.get("cwd", marker if host == "codex" else str(cwd)).replace(marker, str(root)))
    if not directory.is_absolute():
        directory = root / directory
    require(directory.resolve() in (root, cwd), "Unexpected working directory")
    script = (directory / args[-1]).resolve(strict=True)
    require(script == root / "scripts/server.py", "Unexpected MCP entry point")
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "local-check", "version": "1.0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "review_grid", "arguments": CASE}},
    ]
    for number, (_, arguments, _) in enumerate(PROBES, start=4):
        messages.append({"jsonrpc": "2.0", "id": number, "method": "tools/call",
                         "params": {"name": "review_grid", "arguments": arguments}})
    for number,(tool_name,arguments) in enumerate(DEMO,start=4+len(PROBES)):
        messages.append({"jsonrpc":"2.0","id":number,"method":"tools/call",
                         "params":{"name":tool_name,"arguments":arguments}})
    payload = "".join(json.dumps(message) + "\n" for message in messages)
    binary = sys.executable if proxy is None else shutil.which(config["command"], path=env["PATH"])
    require(binary and Path(binary).resolve() == Path(sys.executable).resolve(), "Unexpected Python binary")
    output = run([binary, *args], directory, env, proxy, payload)
    responses = [json.loads(line) for line in output.splitlines() if line.strip()]
    require([r.get("id") for r in responses] == list(range(1, 4 + len(PROBES) + len(DEMO))), "Invalid MCP reply IDs")
    require(all(r.get("jsonrpc") == "2.0" and "result" in r for r in responses), "MCP RPC error")
    server = responses[0]["result"]
    require("tools" in server["capabilities"], "Missing server capability")
    names = [t["name"] for t in responses[1]["result"]["tools"]]
    require(names == ["read_grid", "review_grid", "compare_profiles", "review_table"],
            "Missing, unexpected or reordered tools")
    require(server["serverInfo"] == {"name": "before-ten", "version": plugin_version}, "Wrong MCP server")
    reply = responses[2]["result"]
    require(not reply["isError"], "review_grid failed")
    result = reply["structuredContent"]["result"]
    require(result["net_MWh"] == local["original"] and result["hold"] is True and result["tabpfn_calls"] == 0
            and result["hours"][0]["base_MW"] == local["base"]
            and result["hours"][0]["booked_MW"] == CASE["booked_MW"],
            "Incorrect signed plan gap, model count or hold flag")
    probes = []
    for (label, arguments, expected), response in zip(PROBES, responses[3:3+len(PROBES)], strict=True):
        answer = response["result"]
        if expected is None:
            require(answer["isError"] and "structuredContent" not in answer, "Expected rejection: " + label)
            probes.append(dict(case=label, rejected=True))
        else:
            require(not answer["isError"], "Unexpected rejection: " + label)
            data = answer["structuredContent"]["result"]
            if expected == "original":
                expected = local["original"]
            require(data["net_MWh"] == expected and data["hold"] and data["tabpfn_calls"] == 0,
                    "Incorrect response: " + label)
            probes.append(dict(case=label, rejected=False, tabpfn_calls=data["tabpfn_calls"], hold=data["hold"]))
    return dict(server=name, protocol=server["protocolVersion"], tools=names, simulated_revision_checks=probes,
                total_tool_calls=len(responses)-2,demo=verify_demo(responses[3+len(PROBES):],local),
                call="review_grid", hold=result["hold"],
                tabpfn_calls=result["tabpfn_calls"], same_process=True, plugin_version=server["serverInfo"]["version"],
                script=script.relative_to(root).as_posix())


def check(host, binary, base, proxy, options, bash, plugin_version):
    check_space()
    folder = base / host
    home, cwd, catalog = folder / "empty home", folder / "unrelated cwd", folder / "private catalog"
    home.mkdir(parents=True)
    cwd.mkdir()
    shutil.copytree(options.catalogue, catalog, symlinks=True)
    require(digest(inventory(catalog)) == options.reviewed, "Catalogue changed")
    plugin = catalog / PLUGIN
    files = inventory(plugin)
    env = environment(home, f"http://127.0.0.1:{proxy.server_address[1]}", bash)

    def cli(*args):
        print(host, *args[:3], flush=True)
        return run([binary, *args], cwd, env, proxy)

    strict = []
    if host == "codex":
        config = Path(env["CODEX_HOME"])
        config.mkdir()
        (config / "config.toml").write_text(
            'check_for_update_on_startup = false\nweb_search = "disabled"\n'
            f'chatgpt_base_url = "{env["OPENAI_BASE_URL"]}"\n'
            '[analytics]\nenabled = false\n[feedback]\nenabled = false\n'
            '[otel]\nexporter = "none"\ntrace_exporter = "none"\nmetrics_exporter = "none"\n',
            encoding="utf-8")
        version = cli("--version").strip()
        require(version == f"codex-cli {options.codex_version}", "Unexpected Codex CLI")
        cli("plugin", "marketplace", "add", str(catalog), "--json")
        installed_plugin = json.loads(cli("plugin", "add", IDENTITY, "--json"))
        require(installed_plugin["pluginId"] == IDENTITY, "Unexpected Codex plugin ID")
        listing = json.loads(cli("plugin", "list", "-m", CATALOG, "--json"))
        [entry] = [p for p in listing["installed"] if p["pluginId"] == IDENTITY]
        require(entry["installed"] and entry["enabled"], "Codex plugin disabled")
        root = Path(installed_plugin["installedPath"])
        manifest = root / ("plugin.json" if "plugin.json" in files else ".codex-plugin/plugin.json")
    else:
        version = cli("--version").strip()
        require(version == f"{options.claude_version} (Claude Code)", "Unexpected Claude Code")
        for path in (plugin, catalog):
            validation = json.loads(cli("plugin", "validate", "--strict", "--json", str(path)))
            require(validation["success"], "Manifest validation failed")
            strict.append("plugin" if path == plugin else "marketplace")
        cli("plugin", "marketplace", "add", str(catalog), "--scope", "local", "--json")
        cli("plugin", "install", IDENTITY, "--scope", "local", "--json")
        listing = json.loads(cli("plugin", "list", "--json"))
        [entry] = [p for p in listing if p["id"] == IDENTITY and p["scope"] == "local"]
        require(entry.get("enabled") is True, "Claude plugin disabled")
        root = Path(entry["installPath"])
        manifest = root / ".claude-plugin/plugin.json"

    root = root.resolve(strict=True)
    require(root.is_relative_to(home), "Expected an installation in the test profile cache")
    require(read(manifest)["name"] == "before-ten" and read(manifest)["version"] == plugin_version,
            "Wrong installed manifest")
    installed = inventory(root)
    require(all(installed.get(k) == v for k, v in files.items()), "Installed files differ from export")
    require(any(k.startswith("skills/") and k.endswith("/SKILL.md") for k in files), "Missing skill")
    hooks = [k for k in files if k.startswith("hooks/") and k.endswith(".json")]
    require(any(read(root / k).get("hooks") for k in hooks), "Missing hook")
    if host == "codex":
        [server] = json.loads(cli("mcp", "list", "--json"))
        transport = server["transport"]
        require(server["name"] == "before-ten" and server["enabled"] and transport["type"] == "stdio",
                "CLI did not detect the expected enabled MCP server")
        require(transport["command"] == "python" and transport["args"][:-1] == ["-I", "-S", "-B"]
                and Path(transport["args"][-1]).resolve(strict=True) == root / "scripts/server.py"
                and Path(transport["cwd"]).resolve(strict=True) == root,
                "CLI resolved a different script path or working directory")
        evidence = dict(command="codex mcp list --json", server=server["name"],
                        transport="stdio", resolved_cache_script=True, resolved_cache_cwd=True)
    else:
        details = cli("plugin", "details", IDENTITY)
        expected = {"Skills": "before-ten", "Hooks": "PreToolUse", "MCP servers": "before-ten"}
        for component, name in expected.items():
            require(re.search(re.escape(component) + r"\s+\(1\)\s+" + re.escape(name) + r"\b", details),
                    f"Missing or unexpected host inventory for {component}")
        evidence = dict(command="claude plugin details " + IDENTITY, inventory=expected)
    mcp = verify_mcp(root, host, cwd, env, proxy, plugin_version)
    return dict(version=version, installed=root.relative_to(folder).as_posix(), files=len(files), strict=strict,
                enabled=True, installed_files_match=True, source_relocated=True, cli_evidence=evidence,
                in_place=root == plugin, mcp=mcp, hooks=verify_hook(root,host,cwd,env,proxy))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("catalogue", type=Path, help="Local output directory of export_plugins.py")
    parser.add_argument("--reviewed", help="Reviewed catalogue digest. Omission means inventory only.")
    parser.add_argument("--host", choices=("claude", "codex"), help="Default checks both hosts")
    parser.add_argument("--codex", type=Path, help="Native codex.exe, otherwise search PATH")
    parser.add_argument("--claude", type=Path, help="Native claude.exe, otherwise search PATH")
    parser.add_argument("--git-bash", type=Path, help="Git for Windows bin/bash.exe, otherwise infer from Git")
    parser.add_argument("--codex-version", default="0.155.1", help="Expected Codex CLI version")
    parser.add_argument("--claude-version", default="2.1.332", help="Expected Claude Code version")
    opt = parser.parse_args()
    require(not opt.catalogue.drive.startswith("\\"), "Expected a local catalogue")
    actual, plugin_version, count = verify_catalogue(opt.catalogue)
    if opt.reviewed is None:
        print(actual)
        return
    require(actual == opt.reviewed.lower(), "Catalogue differs from the reviewed digest")
    require(os.name == "nt" and sys.version_info[:2] == (3, 13), "Expected Windows and Python 3.13")
    opt.reviewed = actual
    opt.catalogue = opt.catalogue.resolve(strict=True)
    hosts = (opt.host,) if opt.host else ("codex", "claude")
    binaries = {name: executable(name + ".exe", getattr(opt, name)) for name in hosts}
    bash = git_bash(opt.git_bash)
    base = new_trial(opt.catalogue)
    print(base.relative_to(ROOT), flush=True)
    failures = []
    results = {}
    with Proxy(("127.0.0.1", 0), Reject) as proxy:
        thread = threading.Thread(target=proxy.serve_forever)
        thread.start()
        try:
            with closing(http.client.HTTPConnection(*proxy.server_address, timeout=2)) as connection:
                connection.request("CONNECT", "forbidden.invalid:443")
                require(connection.getresponse().status == 403 and proxy.denied == 1, "Proxy negative test")
            proxy.denied = 0
            for name, binary in binaries.items():
                try:
                    result = check(name, binary, base, proxy, opt, bash, plugin_version)
                    results[name] = result
                    print(name, "passed", flush=True)
                except (RuntimeError, ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                    print(name, str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__, flush=True)
                    failures.append(name)
                if proxy.denied:
                    break
        finally:
            proxy.shutdown()
            thread.join()
    require(not failures, "Failed: " + ", ".join(failures))
    check_space()
    require(set(results) == set(binaries) and proxy.denied == 0, "Incomplete or unexpected network activity")
    report = dict(export_digest=actual, verified_utc=datetime.now(UTC).isoformat(),
                  checker_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  export_files=count, hosts=results, proxy_negative_test="403",
                  observed_cli_proxy_requests=proxy.denied, models_requested=0,
                  limits="Direct stdio from installed manifests. No interactive host, host hook trust, "
                         "LLM routing or OS-level network containment verified. Raw sockets and DNS unobserved.")
    output = base / "result.json"
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, allow_nan=False)
        handle.write("\n")
    print(output.relative_to(ROOT))


if __name__ == "__main__":
    main()
