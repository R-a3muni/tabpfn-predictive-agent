"""Build a private offline demo from your own original 2026 grid-loss export."""
import argparse
import csv
import io
import json
import math
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from examples import replay
from lossdesk import desk, model, shape, table

ROOT = Path(__file__).resolve().parent
CSV_HASHES = {
    "data/desk.csv": desk.PIN,
    "data/reveal.csv": "96cf56ab1a1563aa59568bb8d3bbf98349024ec27b5d0d97039111b5e767c119",
    "examples/grid.csv": "a0264156fbfcc9fb4c29b0adb65e0036b6ccd39f047f1195a3768677255fe4da",
}


def original(path):
    if not path.is_file():
        raise ValueError("Provide the original 2026 CSV file from the operator.")
    with path.open("rb") as stream:
        payload = stream.read(5_000_001)
    audit = json.loads((table.PROOF / "audit.json").read_bytes())
    if len(payload) > 5_000_000 or table.digest(payload) != audit["2026"]["sha256"]:
        raise ValueError("Export SHA-256 mismatch. Use the original 1 Jan to 29 Dec 2026 file without edits.")
    return table.parse(payload)


def csv_bytes(name, rows):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=tuple(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    data = buffer.getvalue().encode("utf-8")
    if table.digest(data) != CSV_HASHES[name]:
        raise ValueError(f"Reconstruction differs from the reviewed {name}.")
    return data


def tagged(body):
    # Protect local edits when predictions change and this page is regenerated.
    marker = f"<!-- Before Ten generated page SHA-256 {table.digest(body)} -->\n"
    return marker.encode("ascii") + body


def browser(days, records):
    scores = json.loads((table.PROOF / "scores.json").read_bytes())
    bands = [scores["bands"][str(h)] for h in replay.HOURS]
    if not all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in bands):
        raise ValueError("Invalid uncertainty bands.")
    archive, outcomes = {"bands": bands}, {}
    first, second = desk.DAYS[:2]
    for day in (first, second):
        rows = days[day]
        delta = desk.forecast(day, live=False)
        tilt, _ = shape.profile(day, live=False)
        desk.profile([table.display(r) for r in rows], delta["correction"])
        for result, features, columns in ((delta, rows, table.FEATURES),
                                           (tilt, shape.features(rows), shape.COLUMNS)):
            if result["inputs"]["query"] != table.digest(model.encode(features, columns)):
                raise ValueError(f"The recorded prediction does not match the {day} snapshot.")
        archive[day] = dict(base=[r["base"][0] for r in rows], last=rows[0]["last"],
                            tail=rows[0]["tail"], correction=delta["correction"], tilt=tilt["tilt"])
        outcomes[day] = [r[table.TARGET] for r in rows]

    # The example contract checks that both dates have the same last visible interval.
    row = days[first][0]
    raw = records[date.fromisoformat(first)]
    last = next(i for i, record in enumerate(raw) if record[0].startswith(row["last_start"]))
    interval = raw[last][0].replace(" - ", "–")
    following, _, updated, _, _ = raw[last + 1]
    covered, total = scores["covered"], scores["hours"]
    values = {
        "FIRSTDAY": first, "SECONDDAY": second,
        "FIRSTLABEL": date.fromisoformat(first).strftime("%d %b %Y"),
        "SECONDLABEL": date.fromisoformat(second).strftime("%d %b %Y"),
        "OBSERVATION": f'Measured error for {interval}, updated at {row["latest"]}.',
        "TIMING": (f'On {first}, the next reading ({following}) arrived at {updated:%H:%M}. '
                   'The 09:45 estimate excludes it.'),
        "COVERAGE": (f"In the original annual test the range covered {covered:,} of {total:,} hours "
                     f"({covered / total:.1%}). Your local run may differ."),
        "ARCHIVE": json.dumps(archive, allow_nan=False),
        "OUTCOMES": json.dumps(outcomes, allow_nan=False),
    }
    page = (ROOT / "templates/desk.html.in").read_text(encoding="utf-8")
    for name, value in values.items():
        marker = f"@@{name}@@"
        if marker not in page or "<" in value:
            raise ValueError(f"Invalid template field {name}.")
        page = page.replace(marker, value)
    if "@@" in page:
        raise ValueError("Unresolved demo template field.")
    return tagged(page.encode("utf-8"))


def build(path):
    records = original(path)
    days, facts, outcomes = {}, [], []
    for day in desk.DAYS:
        when = date.fromisoformat(day)
        days[day] = table.examples(when, records[when])
        for row in days[day]:
            if len(set(row["base"])) != 1:
                raise ValueError("This demo requires a flat published plan within each hour.")
            facts.append(table.display(row))
            outcomes.append(dict(day=day, hour=row["hour"], observed_delta=row[table.TARGET]))
    grid = replay.prepare(facts, outcomes)
    outputs = {
        "data/desk.csv": csv_bytes("data/desk.csv", facts),
        "data/reveal.csv": csv_bytes("data/reveal.csv", outcomes),
        "examples/grid.csv": csv_bytes("examples/grid.csv", grid),
    }
    if all((table.PROOF / model.name(day)).is_file() and (shape.DIRECTORY / f"{day}.json").is_file()
           for day in desk.DAYS[:2]):
        outputs["desk.html"] = browser(days, records)
    return outputs


def save(outputs):
    # Keep identical files. Only an unedited generated page may be replaced.
    missing = []
    refresh = None
    for name, data in outputs.items():
        path = ROOT / name
        if path.is_symlink() or path.resolve() != path:
            raise ValueError(f"Refusing a redirected output at {name}.")
        if not path.exists():
            missing.append((path, data))
            continue
        previous = path.read_bytes() if path.is_file() and path.stat().st_size < 1_000_000 else None
        if previous == data:
            continue
        if name == "desk.html" and previous and previous == tagged(previous.partition(b"\n")[2]):
            refresh = path
            continue
        raise ValueError(f"{name} already exists and differs. Preserve it and use a clean checkout.")
    for path, data in missing:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
    if refresh:
        with TemporaryDirectory(dir=ROOT) as folder:
            temporary = Path(folder) / refresh.name
            temporary.write_bytes(outputs["desk.html"])
            temporary.replace(refresh)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path, metavar="PATH-TO-2026.csv")
    args = parser.parse_args()
    try:
        outputs = build(args.export)
        save(outputs)
    except (OSError, ValueError, KeyError, TypeError, IndexError, csv.Error, ArithmeticError) as exc:
        parser.error(str(exc))
    print("Three private CSV files ready. No model calls.")
    if "desk.html" in outputs:
        print("Open desk.html locally. Keep it private.")
    else:
        print("Missing local predictions. No desk.html created or updated.")
        print("After preparing the training data, if authorised to send inputs and incur charges, run")
        print("python -B predictions.py demo --live")
        print("Then repeat this prepare.py command to generate desk.html.")
