"""Verify the current export and exercise both host entry points offline."""
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import export_plugins
from . import verify_hosts
from lossdesk import desk, portable, tools


class TableReview(unittest.TestCase):
    def test_summary_never_opens_a_file_or_predicts(self):
        request = verify_hosts.TABLE
        expected = portable.review(request["rows"], request["target"])
        with patch("builtins.open", side_effect=AssertionError), \
                patch("io.open", side_effect=AssertionError), \
                patch.object(portable, "predict", side_effect=AssertionError), \
                patch.object(portable.transport, "regress", side_effect=AssertionError), \
                patch.dict(os.environ, {"BEFORE_TEN_LIVE": "1"}):
            result = tools.call("review_table", request)
            self.assertEqual(result["digest"], expected["digest"])
            self.assertEqual(result["tabpfn_calls"], 0)
            self.assertNotIn("rows", result)
            self.assertNotIn("predictions", result)
            for extra in (dict(path="example.csv"), dict(live=True), dict(approve=expected["digest"])):
                with self.assertRaises(ValueError):
                    tools.call("review_table", request | extra)

    def test_incomplete_or_unsafe_inputs_stop(self):
        rows = verify_hosts.TABLE["rows"]
        modified = [dict(rows[0], plan=x) for x in (False, None, float("inf"), "example.csv", [11])]
        modified += [dict(rows[0], delta=None), dict(rows[0], time_id=4), {"x": 1, "delta": 3}]
        for bad in modified:
            with self.assertRaises(ValueError):
                tools.call("review_table", dict(target="delta", rows=[bad]+rows[1:]))
        for cols in (rows*25, rows[:-1], [dict(row, plan=row["delta"]) for row in rows[:-1]]+rows[-1:]):
            with self.assertRaises(ValueError):
                tools.call("review_table", dict(target="delta", rows=cols))

    def test_readme_example_matches_the_tool(self):
        guide = (export_plugins.ROOT / "packaging/before-ten/README.md").read_text(encoding="utf-8")
        section = guide.split("## Check another table offline", 1)[1]
        sample = json.loads(section.split("```json", 1)[1].split("```", 1)[0])
        report = tools.call("review_table", sample)
        self.assertEqual(report["columns"], ["plan"])
        self.assertEqual((report["training"],report["queries"],report["tabpfn_calls"]), (4,1,0))


class ExportBoundary(unittest.TestCase):
    def test_only_the_local_snapshot_is_allowed(self):
        names = set(export_plugins.sources().values())
        self.assertEqual(export_plugins.INPUTS["data/desk.csv"], desk.PIN)
        self.assertEqual({name for name in names if name.startswith("data/")}, {"data/desk.csv"})
        self.assertEqual({name for name in names if name.startswith("proof/")},
                         {name for name in export_plugins.INPUTS if name.startswith("proof/")}
                         | set(export_plugins.RECEIPTS))
        self.assertFalse(any(name.startswith("work/") for name in names))
        for name in names - {"data/desk.csv"} - set(export_plugins.RECEIPTS):
            self.assertTrue((export_plugins.ROOT/name).is_file(), name)

    def test_no_export_without_reviewed_local_table(self):
        with tempfile.TemporaryDirectory(prefix="before ten empty ") as parent:
            base = Path(parent).resolve()
            source = base / "source"
            for name in export_plugins.sources().values():
                if name.startswith("packaging/"):
                    target = source / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(export_plugins.ROOT / name, target)
            catalog = source / "work/catalogue"
            with patch.object(export_plugins, "ROOT", source):
                with self.assertRaisesRegex(ValueError, "prepare.py"):
                    export_plugins.export(catalog)
                (source / "data").mkdir()
                (source / "data/desk.csv").write_text("day,hour,base,delta\nsynthetic,12,10,7\n")
                with self.assertRaisesRegex(ValueError, "Input differs"):
                    export_plugins.export(catalog)
            self.assertFalse(catalog.exists())

    def test_missing_local_predictions_do_not_trigger_requests_or_partial_output(self):
        with tempfile.TemporaryDirectory(prefix="before ten missing ") as parent:
            source = Path(parent).resolve()
            catalog = source / "work/catalogue"
            for name in export_plugins.sources().values():
                if name in export_plugins.RECEIPTS or name == "data/desk.csv":
                    continue
                target = source / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(export_plugins.ROOT / name, target)
            sample = b"synthetic missing-receipt fixture\n"
            (source / "data").mkdir()
            (source / "data/desk.csv").write_bytes(sample)
            with (patch.object(export_plugins, "ROOT", source),
                  patch.dict(export_plugins.INPUTS, {"data/desk.csv": export_plugins.sha256(sample).hexdigest()}),
                  patch("socket.socket", side_effect=AssertionError),
                  self.assertRaisesRegex(ValueError, "Missing local prediction")):
                export_plugins.export(catalog)
            self.assertFalse(catalog.exists())

    def test_output_must_be_a_new_direct_child_of_private_work(self):
        with tempfile.TemporaryDirectory(prefix="before ten paths ") as parent:
            source = Path(parent).resolve()
            with patch.object(export_plugins, "ROOT", source), \
                    patch.object(export_plugins, "reviewed_files", side_effect=AssertionError):
                for target in ("catalogue", "work/data/nested", "work/../outside", "work/.cache"):
                    with self.assertRaisesRegex(ValueError, "private catalogue"):
                        export_plugins.export(source / target)


@contextmanager
def private_copy():
    """Keep generated data and relocated test catalogues inside ignored work/."""
    root = export_plugins.ROOT
    work = root / "work"
    if work.resolve() != work or work.is_symlink() or work.is_junction():
        raise ValueError("Expected a private work directory")
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="before ten ", dir=work) as parent:
        base = Path(parent).resolve()
        source = base / "source only"
        for name in export_plugins.sources().values():
            path = root / name
            if path.resolve(strict=True) != path:
                raise ValueError("Expected local source files")
            target = source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        with patch.object(export_plugins, "ROOT", source):
            yield base, source, source / "work/catalogue"


@unittest.skipUnless(all((export_plugins.ROOT / name).is_file()
                         for name in ("data/desk.csv", *export_plugins.RECEIPTS)),
                     "Prepare the private snapshot and predictions first")
class Plugin(unittest.TestCase):
    def test_published_example_through_exported_server(self):
        guide = (export_plugins.ROOT / "packaging/before-ten/README.md").read_text(encoding="utf-8")
        question = next(line[2:] for line in guide.splitlines() if line.startswith("> Using the published"))
        prefix = "io.modelcontextprotocol/"
        meta = {prefix+"protocolVersion": "2026-07-28", prefix+"clientCapabilities": {}}
        calls = []
        for phrase, metric, basis in [("published loss plan", "plan_gap", "original"),
                                      ("updated estimate", "position", "updated")]:
            args = dict(day="2026-12-22", at="09:45", book_as_of="09:45", booked_MW=228, hours=[16],
                        metric=metric, basis=basis, basis_quote=phrase,
                        question=question.replace("published loss plan", phrase))
            calls.append(dict(jsonrpc="2.0", id=len(calls)+1, method="tools/call",
                              params=dict(_meta=meta, name="review_grid", arguments=args)))
        replies = self.session(calls)
        self.assertEqual(len(replies), 2)
        local = verify_hosts.expected_case(export_plugins.ROOT)
        for response, basis in zip(replies, ("original", "updated"), strict=True):
            result = response["result"]["structuredContent"]["result"]
            self.assertTrue(result["hours"][0]["open_MW"] == local[basis], "Unexpected balance")
            self.assertEqual(result["tabpfn_calls"], 0)

    def session(self, messages):
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "SystemDrive") if k in os.environ}
        payload = "".join((m if type(m) is str else json.dumps(m))+"\n" for m in messages)
        with private_copy() as (_, _, catalog):
            export_plugins.export(catalog)
            script = catalog / verify_hosts.PLUGIN / "scripts/server.py"
            out = verify_hosts.run([sys.executable, "-I", "-S", "-B", str(script)],
                                   script.parent, env, None, payload)
        return [json.loads(line) for line in out.splitlines()]

    def test_stateless_requests_and_protocol_errors(self):
        prefix = "io.modelcontextprotocol/"
        version = prefix+"protocolVersion"
        meta = {version:"2026-07-28", prefix+"clientCapabilities":{}}

        def request(key, method, metadata=meta, **params):
            return dict(id=key, jsonrpc="2.0", method=method, params=dict(_meta=metadata, **params))

        replies = self.session([
            request(1, "tools/list"),
            request(2, "server/discover"),
            request(3, "tools/list", {version:meta[version]}),
            request(4, "tools/list", meta | {version:"2099-01-01"}),
            request(5, "tools/call", name="not_available", arguments={}),
            request(6, "tools/call", name="review_table", arguments=[]),
            request(7, "tools/call", name="review_table", arguments={"path":"private-marker.csv"}),
            dict(jsonrpc="2.0", method="notifications/cancelled", params=dict(requestId=7)),
            request(8, "ping"),
            request(9, "tools/list", {}),
            request(10, "tools/call", name="review_table", arguments=verify_hosts.TABLE),
        ])
        self.assertEqual([r["id"] for r in replies], list(range(1,11)))
        self.assertEqual([tool["name"] for tool in replies[0]["result"]["tools"]],
                         ["read_grid","review_grid","compare_profiles","review_table"])
        self.assertEqual(replies[1]["result"]["supportedVersions"],
                         ["2026-07-28","2025-11-25","2025-06-18"])
        for index in (0,1,6,9):
            result = replies[index]["result"]
            self.assertEqual(result["resultType"], "complete")
            self.assertEqual(result["_meta"][prefix+"serverInfo"]["name"], "before-ten")
        for index,code in ((2,-32602),(3,-32022),(4,-32602),(5,-32602),(7,-32601),(8,-32602)):
            self.assertEqual(replies[index]["error"]["code"], code)
        self.assertEqual(replies[3]["error"]["data"]["supported"], replies[1]["result"]["supportedVersions"])
        self.assertTrue(replies[6]["result"]["isError"])
        self.assertNotIn("private-marker", json.dumps(replies))
        summary = replies[9]["result"]["structuredContent"]["result"]
        self.assertEqual((summary["training"],summary["queries"],summary["tabpfn_calls"]), (40,1,0))

    def test_legacy_handshake_and_invalid_messages(self):
        def request(key, method, **params):
            return dict(id=key, jsonrpc="2.0", method=method, params=params)
        notice = dict(jsonrpc="2.0", method="notifications/initialized")
        for requested, negotiated in [("2025-11-25","2025-11-25"),("2025-06-18","2025-06-18"),
                                      ("2099-01-01","2025-11-25")]:
            with self.subTest(version=requested):
                init = request(3,"initialize",protocolVersion=requested,capabilities={},
                               clientInfo=dict(name="offline",version="1"))
                replies = self.session([
                    notice, request(1,"tools/list"), request(2,"initialize"), init,
                    request(4,"tools/list"), notice, request(5,"ping"), request(6,"tools/list"),
                    dict(init, id=7), request(None,"ping"), request(False,"ping"),
                    '{"jsonrpc":"2.0","id":9,"id":10,"method":"ping"}',
                    '{"jsonrpc":"2.0","id":1e999,"method":"ping"}',
                    "{"*1048577, request("ok","ping"),
                ])
                self.assertEqual(len(replies), 13)
                self.assertEqual(replies[2]["result"]["protocolVersion"], negotiated)
                self.assertEqual(replies[4]["result"], {})
                self.assertEqual(len(replies[5]["result"]["tools"]), 4)
                self.assertEqual([r["error"]["code"] for r in replies if "error" in r],
                                 [-32602]*4 + [-32600]*2 + [-32700]*2 + [-32600])
                self.assertEqual(replies[-1], dict(jsonrpc="2.0", id="ok", result={}))

    def test_hook_rejects_malformed_input_without_disclosing_it(self):
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "SystemDrive") if k in os.environ}
        with private_copy() as (_, _, catalog):
            export_plugins.export(catalog)
            script = catalog / verify_hosts.PLUGIN / "scripts/hook.py"
            command = [sys.executable, "-I", "-S", "-B", str(script)]
            for data in ('{"tool_input":', '{"a":1,"a":2}', '{"a":NaN}', " "*1048577,
                         json.dumps(dict(hook_event_name="PreToolUse", tool_name="mcp__before-ten__review_table",
                                         tool_input={"path":"private-marker.csv"}))):
                denied = verify_hosts.run(command, script.parent, env, None, data)
                self.assertEqual(json.loads(denied)["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertNotIn("private-marker", denied)

    def test_adapter(self):
        # A standalone source copy has neither a repository nor any local host records.
        with private_copy() as (base, source, catalog):
            (source / "packaging/before-ten/local.txt").write_text("exclude me")
            (source / "data/reveal.csv").write_text("exclude me")
            export_plugins.export(catalog)
            with self.assertRaises(FileExistsError):
                export_plugins.export(catalog)
            catalog = catalog.rename(base / "moved catalogue")
            digest, version, count = verify_hosts.verify_catalogue(catalog)
            files = export_plugins.sources()
            self.assertEqual(version, "2.0.0")
            self.assertEqual(count, len(files))
            self.assertEqual(len(digest), 64)
            self.assertEqual(set(verify_hosts.inventory(catalog)), set(files) | {"provenance.json"})
            for path, original in files.items():
                expected = (source / original).read_bytes()
                if original == "NOTICE.md":
                    expected = export_plugins.plugin_notice(expected)
                    self.assertIn(b"https://", expected)
                if original.startswith("proof/"):
                    expected = expected.replace(b"\r\n", b"\n")
                if original in export_plugins.RECEIPTS:
                    expected = export_plugins.reviewed_receipt(original, expected)
                self.assertTrue((catalog / path).read_bytes() == expected, path)

            plugin = catalog / verify_hosts.PLUGIN
            for guide in plugin.rglob("*.md"):
                links = re.findall(r"\]\(([^)\n]+)\)", guide.read_text(encoding="utf-8"))
                for link in links:
                    if not link.startswith(("https://", "#")):
                        target = (guide.parent / link.split("#", 1)[0]).resolve()
                        self.assertTrue(target.is_relative_to(plugin.resolve()) and target.is_file(),
                                        f"Broken plugin reference in {guide.name}: {link}")
            env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "SystemDrive") if k in os.environ}
            for host in ("codex", "claude"):
                with self.subTest(host=host):
                    results = verify_hosts.verify_mcp(plugin, host, base, env, None, version)
                    self.assertEqual(results["demo"]["recorded_targets"], ["delta", "tilt"])
                    self.assertEqual(results["demo"]["tabpfn_calls"], 0)
                    self.assertEqual(results["demo"]["gross_MWh"], 10)
                    hooks = verify_hosts.verify_hook(plugin, host, base, env, None)
                    self.assertEqual(hooks["direct_entry"]["stale"], "deny")
                    self.assertEqual(hooks["direct_entry"]["pending"], "deny")

            # The inventory must reject even one changed receipt or an extra file.
            extra = plugin / "local.txt"
            extra.write_text("unexpected")
            with self.assertRaisesRegex(RuntimeError, "differs from provenance"):
                verify_hosts.verify_catalogue(catalog)
            extra.unlink()
            receipt = plugin / "proof/2026-12-22-full.json"
            receipt.write_text(json.dumps({}), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "differs from provenance"):
                verify_hosts.verify_catalogue(catalog)
            files = verify_hosts.inventory(catalog)
            del files["provenance.json"]
            (catalog/"provenance.json").write_text(json.dumps({"sha256": files}), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Unreviewed catalogue input"):
                verify_hosts.verify_catalogue(catalog)

    def test_hidden_values_rejected_before_output(self):
        with private_copy() as (_, source, catalog):
            for name in ("data/desk.csv", "proof/2026-12-22-full.json"):
                path = source/name
                before = path.read_bytes()
                if name.endswith(".csv"):
                    changed = before.replace(b",\n", b",7\n", 1)
                else:
                    changed = json.dumps(dict(json.loads(before), actual=[7])).encode()
                path.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, "Input differs"):
                    export_plugins.export(catalog)
                self.assertFalse(catalog.exists())
                path.write_bytes(before)

    def test_replay_accepts_a_new_result_only_for_the_reviewed_input(self):
        with private_copy() as (_, source, catalog):
            name = "proof/2026-12-22-full.json"
            receipt = source / name
            fresh = json.loads(receipt.read_bytes())
            fresh["correction"] = [0.25] * 12
            for row in (dict(fresh, inputs={**fresh["inputs"], "query": "0"*64}),
                        dict(fresh, correction=[False]*12), dict(fresh, correction=[1]*13),
                        dict(fresh, metadata={**fresh["metadata"], "extra": 0})):
                receipt.write_text(json.dumps(row), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Input differs"):
                    export_plugins.export(catalog)
                self.assertFalse(catalog.exists())
            receipt.write_text(json.dumps(fresh), encoding="utf-8")
            export_plugins.export(catalog)
            verify_hosts.verify_catalogue(catalog)
            self.assertEqual(json.loads((catalog / verify_hosts.PLUGIN / name).read_bytes())["correction"],
                             fresh["correction"])
