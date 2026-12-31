"""Check the small CSV against its sources, then score two offline baselines."""
import argparse
import csv
import json
import sys
from datetime import time
from math import isfinite
from pathlib import Path
from statistics import fmean

from lossdesk import portable


ROOT = Path(__file__).resolve().parents[1]
HISTORY = ("2026-04-01", "2026-06-14")
QUERY = "2026-12-22"
HOURS = range(12, 24)
GRID = ROOT / "examples/grid.csv"


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def index(records):
    by_hour = {(r["day"], int(r["hour"])): r for r in records}
    if len(by_hour) != len(records):
        raise ValueError("Duplicate day and hour")
    return by_hour


def prepare(snapshot, labels):
    """Reconstruct inputs using only labels from the two historical dates."""
    facts = index(snapshot)
    past = index([r for r in labels if r["day"] in HISTORY])
    rows = []
    for day in (*HISTORY, QUERY):
        snapshot_times = {(facts[day, h]["latest"], facts[day, h]["last_start"]) for h in HOURS}
        if len(snapshot_times) != 1:
            raise ValueError("Inconsistent morning snapshot")
        latest, start = map(time.fromisoformat, snapshot_times.pop())
        if not (start <= time(9, 15) and start < latest < time(9, 45)):
            raise ValueError("Observation outside the morning review window")
        for hour in HOURS:
            row = facts[day, hour]
            rows.append({
                "time_id": day.replace("-", "") + str(hour),
                "hour": str(hour),
                "last": row["last"],
                "tail": row["tail"],
                "base": row["base"],
                "delta": past[day, hour]["observed_delta"] if day in HISTORY else "",
            })
    return rows


def baseline(rows):
    """Calculate the historical mean for each query hour using the labelled prefix."""
    prior = rows[:len(HISTORY) * len(HOURS)]
    return [fmean(float(r["delta"]) for r in prior if int(r["hour"]) == h) for h in HOURS]


def score(predictions, labels):
    """Mean absolute error of the twelve hourly estimates, in MW."""
    observed = index([r for r in labels if r["day"] == QUERY])
    if len(predictions) != len(HOURS) or not all(isfinite(x) for x in predictions):
        raise ValueError("Expected twelve finite hourly estimates")
    return fmean(abs(x - float(observed[QUERY, h]["observed_delta"]))
                 for h, x in zip(HOURS, predictions, strict=True))


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Repeated field")
    return fields


def result_values(path):
    """Validate a saved local output. Matching inputs cannot authenticate the file."""
    expected = portable.review(portable.read_csv(GRID), "delta")
    expected.update(tabpfn_calls=1, confirmed_model="v4")
    if not path.is_file():
        raise ValueError("Expected a file")
    with path.open("rb") as stream:
        raw = stream.read(32769)
    if len(raw) > 32768:
        raise ValueError("Result too large")
    result = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_fields)
    if type(result) is not dict or set(result) != set(expected) | {"predictions", "estimated_tokens"}:
        raise ValueError("Unexpected result fields")
    if any(type(result[k]) is not type(v) or result[k] != v for k, v in expected.items()):
        raise ValueError("Result does not match the grid review")
    quote, values = result["estimated_tokens"], result["predictions"]
    if type(quote) not in (float, int) or not 0 <= quote <= 50_000:
        raise ValueError("Invalid token estimate")
    if (type(values) is not list or len(values) != expected["queries"]
            or any(type(v) not in (int, float) or not abs(v) <= 2**53 - 1 for v in values)):
        raise ValueError("Invalid hourly estimates")
    return values


def replay(result_path=None):
    labels = read(ROOT / "data/reveal.csv")
    rows = prepare(read(ROOT / "data/desk.csv"), labels)
    if rows != read(GRID):
        raise ValueError("Example no longer matches the morning snapshots and historical labels")
    unchanged = score([0] * len(HOURS), labels)
    historical = score(baseline(rows), labels)
    estimate = score(result_values(result_path), labels) if result_path is not None else None
    print("22 Dec 2026 | 12 hourly errors | no model calls")
    print(f"Keep the plan: {unchanged:.4f} MW mean absolute error")
    print(f"Two-day hourly correction: {historical:.4f} MW mean absolute error")
    if estimate is not None:
        print(f"Supplied predictions: {estimate:.4f} MW mean absolute error")
        print(f"Error reduction vs unchanged plan: {unchanged-estimate:+.4f} MW")
        if estimate >= unchanged:
            print("No improvement over the unchanged plan on these twelve hours. "
                  "Test more days before relying on this correction.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--result", type=Path, help="Local JSON from portable predict for this CSV")
    args = parser.parse_args(argv)
    try:
        replay(args.result)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, csv.Error):
        sys.exit("Replay stopped. Check the original grid files and the complete prediction JSON.")


if __name__ == "__main__":
    main()
