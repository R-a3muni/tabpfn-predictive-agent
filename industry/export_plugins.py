"""Build a private plugin catalogue under industry/work from reviewed inputs."""
from hashlib import sha256
from pathlib import Path
from datetime import datetime
import json
import math
import re
import sys

ROOT=Path(__file__).resolve().parent
PACKAGE="plugins/before-ten/"
CLIENTS=(".agents/plugins/marketplace.json",".claude-plugin/marketplace.json")
SHELL=("README.md","plugin.json",".claude-plugin/plugin.json","mcp.json",".mcp.json",
       "hooks/codex.json","hooks/claude.json","scripts/server.py","scripts/hook.py",
       "skills/before-ten/SKILL.md")
MODULES=("__init__","tools","reference","desk","planner","sap","table","model","shape","transport","portable")
# Pin the complete input files, not just selected columns. Extra target values,
# appended rows and additional JSON fields must fail before any file is created.
INPUTS = {
    "data/desk.csv": "aad3269a61a0c3f4e9f549aad1d70efc597d978c5e4e1a9aa8f1b5b2d9b840af",
    "proof/scores.json": "1ba1c655da5e2f218a36a9b622145c6b3021b4730a9554ead44ed0a39bbd43cd",
    "proof/inputs.json": "8dfe6508fe8feee2c5643545dd0ec6ab825be5f5fbe27773405ac825c04d41ec",
    "proof/audit.json": "be8ccfc4be0624b67457c109681ca9d985acdb6ff04266567739bfdd6b67fe32",
    "proof/shape/train.json": "d177a2c92ac74711dc9cb8d19ebdbc130d7e019acde934511e597b7a025b0266",
}
# SHA-256 of canonical input descriptors only. The predictions are generated
# privately and can vary between runs for the same reviewed input.
RECEIPTS = {
    "proof/2026-04-01-full.json": "f908c0f38ba3d3e45579eee9cf89d81efc45ae770b162fcc717484f1d192a0fb",
    "proof/2026-06-14-full.json": "de1119fbafd10ab8e580c49b3d0196dc538f4ef796bc88bdafa39a535e48e97e",
    "proof/2026-12-22-full.json": "102543d17cdb7717bdd9d7184f8e9835fc6016dadcd6e4a91faa982e3dfb4cb9",
    "proof/shape/2026-06-14.json": "bb25e2b1548430eb555912ad659efa9db9271d520b5375bc8b5580ac63454e8e",
    "proof/shape/2026-12-22.json": "112b7978410e2916fa63cef6106c785488e7bdb28585ef6efad511aa8164bae4",
}
EVIDENCE=(*INPUTS, *RECEIPTS, "LICENSE","NOTICE.md","tests/__init__.py","tests/test_sap.py",
          "docs/sap.md","pyproject.toml","pylock.toml")


def reviewed_receipt(src, data):
    """Validate the request identity and export only the documented result fields."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate key")
        return result

    def number(x):
        return type(x) in (float, int) and math.isfinite(x)

    try:
        record = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
        descriptor = json.dumps(record["inputs"], sort_keys=True, separators=(",", ":")).encode()
        key = "correction" if src.endswith("-full.json") else "tilt"
        required = {"inputs", "metadata", "quoted_tokens", "completed", key}
        if key == "correction":
            required.add("seconds")
        meta = record["metadata"]
        values = record[key]
        stamp = record["completed"]
        if (set(record) != required or sha256(descriptor).hexdigest() != RECEIPTS[src]
                or not isinstance(meta, dict) or meta.get("billing_model_version") != "v4"
                or set(meta) - {"billing_model_version", "n_estimators", "execution_mode"}
                or meta.get("n_estimators", 4) != 4 or meta.get("execution_mode", "standard") != "standard"
                or not number(record["quoted_tokens"]) or not 0 <= record["quoted_tokens"] <= 50_000
                or not number(record.get("seconds", 0)) or record.get("seconds", 0) < 0
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?\+00:00", stamp)
                or datetime.fromisoformat(stamp).tzinfo is None
                or type(values) is not list or len(values) != 12 or not all(map(number, values))):
            raise ValueError
        return (json.dumps(record, sort_keys=True, allow_nan=False) + "\n").encode()
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        raise ValueError(f"Input differs from the reviewed format or request: {src}") from None


def sources():
    files={p:"packaging/"+p for p in CLIENTS}
    files.update({PACKAGE+p:"packaging/before-ten/"+p for p in SHELL})
    files.update({PACKAGE+p:p for p in EVIDENCE})
    files.update({PACKAGE+"lossdesk/"+m+".py":"lossdesk/"+m+".py" for m in MODULES})
    return files


def plugin_notice(data):
    """Keep local links usable when exporting just the runtime and its evidence."""
    def reference(match):
        label, target = match.groups()
        if target.startswith(("https://", "#")) or target.split("#", 1)[0] in EVIDENCE:
            return match.group()
        return label
    return re.sub(r"\[([^\]\n]+)\]\(([^)\n]+)\)", reference, data.decode("utf-8")).encode("utf-8")


def reviewed_files():
    blobs={}
    for dest,src in sources().items():
        path=ROOT/src
        if src=="data/desk.csv" and not path.is_file():
            raise ValueError("Missing local snapshot. Run python -B prepare.py PATH_TO_EXPORT first.")
        if src in RECEIPTS and not path.is_file():
            raise ValueError(f"Missing local prediction: {src}. See predictions.py demo --live in the setup guide. No request made.")
        if not path.is_file() or path.resolve(strict=True) != path:
            raise ValueError(f"Expected a local regular file at {src}")
        data=path.read_bytes()
        if src in INPUTS:
            if src.endswith(".json"):
                data=data.replace(b"\r\n", b"\n")
            if sha256(data).hexdigest()!=INPUTS[src]:
                raise ValueError(f"Input differs from the reviewed version: {src}")
        if src in RECEIPTS:
            data=reviewed_receipt(src,data)
        if src=="NOTICE.md":
            data=plugin_notice(data)
        if src.endswith(".json"):
            json.loads(data.decode("utf-8-sig"))
        blobs[dest]=data
    return blobs


def export(target):
    work=ROOT/"work"
    target=target.absolute()
    if (target.parent!=work or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", target.name)
            or work.is_symlink() or work.is_junction() or work.resolve()!=work
            or target.is_symlink() or target.is_junction()):
        raise ValueError("Choose a new private catalogue directory under industry/work, e.g. work/catalogue.")
    blobs=reviewed_files()
    target.mkdir(parents=True,exist_ok=False)
    for name,payload in blobs.items():
        path=target/name
        path.parent.mkdir(exist_ok=True,parents=True)
        with path.open("xb") as file:
            file.write(payload)
    hashes={k:sha256(data).hexdigest() for k,data in blobs.items()}
    with (target/"provenance.json").open("x",encoding="utf-8",newline="\n") as file:
        json.dump({"sha256":hashes},file,sort_keys=True,indent=2)
        file.write("\n")
    print(len(blobs),"private catalogue files plus SHA-256 inventory. Keep local, including host caches.")


if __name__=="__main__":
    if len(sys.argv)!=2:
        sys.exit("Usage: python -I -S -B export_plugins.py work/catalogue")
    try:
        export(Path(sys.argv[1]))
    except (ValueError, OSError) as exc:
        sys.exit(str(exc) if isinstance(exc, ValueError) else "Cannot create the local catalogue. Check the files and use a new name.")
