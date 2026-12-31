"""Recreate local TabPFN-4 predictions. Default mode checks inputs without network access."""
import argparse
import json
import math
import sys

from examples.annual.annual import snapshots
from lossdesk import desk, model, shape, table


def sources():
    training = [r for year in (2023, 2024) for day in snapshots(year, True)[1].values() for r in day]
    query = snapshots(2026)[1]
    if len(training) != 8232 or len(query) != 346:
        raise ValueError("Unexpected coverage. Use the export dates in NOTICE.md.")
    return training, {day.isoformat(): rows for day, rows in query.items()}


def requests(scope, training, queries):
    if scope == "annual":
        rows = [r for day in queries.values() for r in day]
        yield table.PROOF / "2026-full.json", "2026", training + rows, "correction"
    elif scope == "demo":
        for day in desk.DAYS:
            batch = training + queries[day]
            yield table.PROOF / model.name(day), day, batch, "correction"
            if day in desk.DAYS[:2]:
                yield table.PROOF / "shape" / (day + ".json"), day, batch, "tilt"
    else:
        raise ValueError("Unknown scope.")


def validate(reply, inputs, field):
    meta = reply["metadata"]
    values = reply[field]
    if (reply["inputs"] != inputs or meta.get("billing_model_version") != "v4"
            or meta.get("n_estimators", 4) != 4 or meta.get("execution_mode", "standard") != "standard"
            or type(values) is not list or len(values) != inputs["queries"]
            or not all(type(x) in (float, int) and math.isfinite(x) for x in values)):
        raise ValueError("Invalid local prediction. Preserve it for inspection and use a clean directory.")


def run(scope, live=False):
    training, queries = sources()
    todo = []
    for path, day, batch, field in requests(scope, training, queries):
        if path.is_symlink() or path.resolve() != path or not path.parent.is_dir():
            raise ValueError("Unexpected output directory or link.")
        api = model if field == "correction" else shape
        inputs, _ = api.inputs(batch, day)
        if path.exists():
            if not path.is_file() or path.stat().st_size > 2_000_000:
                raise ValueError("Unexpected prediction file.")
            validate(json.loads(path.read_bytes()), inputs, field)
            print(day, field, "validated existing local result")
        else:
            todo.append((path, api, day, batch, field, inputs))
    print(len(todo), "pending requests for", scope)
    if not live:
        print("Offline check only. No data sent.")
        return
    for path, api, day, batch, field, inputs in todo:
        result = api.run(batch, day, live=True)
        validate(result, inputs, field)
        payload = json.dumps(result, allow_nan=False, indent=2) + "\n"
        with path.open("x", encoding="utf-8", newline="\n") as out:
            out.write(payload)
        print(day, field, "saved locally")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("scope", choices=("demo", "annual"))
    parser.add_argument("--live", action="store_true",
                        help="Send numeric inputs to Prior Labs. Uses your quota and may incur costs.")
    args = parser.parse_args()
    try:
        run(args.scope, live=args.live)
    except (OSError, KeyError, TypeError, IndexError, AttributeError):
        sys.exit("Check local input files, permissions and the model response. See README.md.")
    except (ValueError, RuntimeError) as error:
        sys.exit(str(error))
