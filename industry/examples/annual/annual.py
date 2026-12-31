"""Score a local annual prediction or verify the archived study. Print only aggregates."""

import argparse
from datetime import datetime, time
from decimal import Decimal as D, ROUND_HALF_UP
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

INDUSTRY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(INDUSTRY))
from lossdesk import model, rivals, table

METHODS = ("unchanged", "last", "tail", "shrunk_tail", "ridge_hour", "boosted_trees", "TabPFN")


def proof(name, fingerprint=None):
    text = (INDUSTRY / "proof" / name).read_text(encoding="utf-8")
    if fingerprint is not None and sha256(text.encode()).hexdigest() != fingerprint:
        raise ValueError(f"Original proof changed: {name}")
    return json.loads(text)


def select(tails, n=10):
    """Rank the last four known quarters' mean errors. Earlier dates win ties."""
    ranked = sorted(tails, key=lambda day: (-abs(tails[day]), day))
    chosen = set()
    for sign in (-1, 1):
        days = [d for d in ranked if sign * tails[d] > 0]
        if len(days) < n:
            raise ValueError("Insufficient eligible mornings")
        chosen.update(days[:n])
    return [day for day in ranked if day in chosen]


def snapshots(year, training=False):
    archive = table.parse(table.reviewed_archive(year))
    eligible = {}
    for day, rows in sorted(archive.items()):
        try:
            if training:
                eligible[day] = table.examples(day, rows)
            else:
                lock = datetime.combine(day, time(9, 45))
                masked = [(s, f, u, b, a) if u and u < lock else (s, f, None, b, "")
                          for s, f, u, b, a in rows]
                eligible[day] = table.snapshot(day, masked)
        except ValueError:
            continue
    return archive, eligible


def score(gaps, hourly):
    if len(gaps) != 48 or len(hourly) != 12:
        raise ValueError("Incomplete afternoon")
    changes = [D(str(v)).quantize(D("0.1"), rounding=ROUND_HALF_UP) for v in hourly]
    error = sum(abs(g - changes[i // 4]) for i, g in enumerate(gaps)) / 4
    opposite = sum(g * changes[i // 4] < 0 for i, g in enumerate(gaps))
    return error, opposite


def validated_corrections(receipt, identity):
    meta = receipt["metadata"]
    values = receipt["correction"]
    if (identity != receipt["inputs"] or type(meta) is not dict
            or meta.get("billing_model_version") != "v4" or meta.get("n_estimators", 4) != 4
            or meta.get("execution_mode", "standard") != "standard"
            or type(values) is not list or len(values) != identity["queries"]
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in values)):
        raise ValueError("Annual model, feature table, target or query order changed")
    return values


def evaluate(mode):
    proof("audit.json", "be8ccfc4be0624b67457c109681ca9d985acdb6ff04266567739bfdd6b67fe32")
    if mode == "verify":
        receipt = proof("2026-full.json", "2ee3c109d528f1d91e7a991dc59ed3af625b8d3de46e4da22278e8b8fc391308")
        scores = proof("scores.json", "1ba1c655da5e2f218a36a9b622145c6b3021b4730a9554ead44ed0a39bbd43cd")
    elif mode == "score":
        receipt = proof("2026-full.json")
    else:
        raise ValueError("Choose score or verify")
    train = [r for year in (2023, 2024) for sample in snapshots(year, True)[1].values() for r in sample]
    archive, eligible = snapshots(2026)
    if len(eligible) != 346 or len(train) != 8232:
        raise ValueError("Annual coverage changed")
    selected = select({day: sample[0]["tail"] for day, sample in eligible.items()})
    query = [r for sample in eligible.values() for r in sample]
    identity, _ = model.inputs(train + query, "2026")
    corrections = validated_corrections(receipt, identity)
    methods = rivals.predict(train, query, table.FEATURES)
    methods.update(unchanged=[0] * len(query), last=[r["last"] for r in query],
                   tail=[r["tail"] for r in query], TabPFN=corrections)

    # Join afternoon measurements only after ranking and checking the annual query.
    pooled = dict.fromkeys(METHODS, D(0))
    subset = dict.fromkeys(METHODS, D(0))
    wins = opposite = 0
    for i, day in enumerate(eligible):
        gaps = [D(a.replace(",", ".")) - D(b.replace(",", "."))
                for _, _, _, b, a in archive[day][48:]]
        daily = {k: score(gaps, methods[k][i * 12:(i + 1) * 12]) for k in METHODS}
        for key in METHODS:
            pooled[key] += daily[key][0]
            if day in selected:
                subset[key] += daily[key][0]
        if day in selected:
            wins += daily["TabPFN"][0] < daily["ridge_hour"][0]
        if day == selected[0]:
            opposite = daily["TabPFN"][1]

    if mode == "verify":
        for key in METHODS:
            if round(pooled[key], 2) != D(str(scores["pooled"][key][0])):
                raise ValueError(f"Annual total diverged for {key}")
        comparison = tuple(round(subset[k], 2) for k in ("unchanged", "ridge_hour", "TabPFN"))
        if comparison != (D("21634.53"), D("19207.98"), D("18946.08")) or (wins, opposite) != (11, 47):
            raise ValueError("The local run does not reproduce the reported study aggregates")
    print("Original study verified" if mode == "verify" else "Local annual prediction scored")
    print(f"{len(selected)} mornings, {wins} wins over ridge, {opposite}/48 opposite on the largest miss")
    print("Total absolute error in MWh")
    for key in ("unchanged", "ridge_hour", "TabPFN"):
        print(f"{key} {subset[key]:,.2f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["score", "verify"])
    args = parser.parse_args()
    try:
        evaluate(args.mode)
    except FileNotFoundError as error:
        sys.exit(f"Missing local study input {Path(error.filename).name}. See examples/annual/README.md.")
    except (ValueError, KeyError, TypeError, ArithmeticError, IndexError):
        sys.exit("Check the original exports, annual input identity and model. Verify requires the archived files.")
