"""Local table inspection and opt-in TabPFN-4 regression for numeric CSV files."""
import argparse
import csv
import hashlib
import hmac
import io
import json
import math
import re
import sys
from pathlib import Path

from . import transport

MAX_BYTES = 16 * 1024 * 1024
MAX_CELLS = 1_000_000
MAX_ROWS = 100_000
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,62}")
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _names(names):
    if not 2 <= len(names) <= 102 or any(type(k) is not str or not NAME.fullmatch(k) for k in names):
        raise ValueError("Use simple column names starting with a letter, then letters, digits or underscores.")
    if len({k.casefold() for k in names}) != len(names):
        raise ValueError("Duplicate column name.")


def read_csv(path):
    """Read a local comma-separated UTF-8 table. Empty target cells become None."""
    path = Path(path)
    if not path.is_file() or path.suffix.lower() != ".csv":
        raise ValueError("Select an existing .csv file.")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("CSV exceeds the 16 MiB local limit.")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        names = next(reader, [])
        _names(names)
        rows = []
        for line, fields in enumerate(reader, 2):
            if len(fields) != len(names):
                raise ValueError(f"Wrong column count on row {line}.")
            if line - 1 > MAX_ROWS or (line - 1) * len(names) > MAX_CELLS:
                raise ValueError("Table exceeds the local row or cell limit.")
            row = {}
            for name, value in zip(names, fields, strict=True):
                value = value.strip()
                if not value:
                    row[name] = None
                elif len(value) > 64 or not NUMBER.fullmatch(value):
                    raise ValueError(f"Use numeric values with a decimal point on row {line}.")
                else:
                    row[name] = int(value) if re.fullmatch(r"[+-]?[0-9]+", value) else float(value)
            rows.append(row)
    except (UnicodeError, csv.Error):
        raise ValueError("Expected comma-separated UTF-8 data with one header row.") from None
    return rows


def _finite(v):
    return type(v) in (float, int) and abs(v) <= 2**53 - 1 and math.isfinite(v)


def _csv(matrix, header):
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(matrix)
    return stream.getvalue().encode("ascii")


def _prepare(rows, target):
    if type(rows) is not list or not rows or type(rows[0]) is not dict:
        raise ValueError("Provide a non-empty list of rows.")
    names = list(rows[0])
    _names(names)
    if type(target) is not str or target not in names or target.casefold() == "time_id":
        raise ValueError("Select an existing numeric target other than time_id.")
    if any(n.lower() == "time_id" and n != "time_id" for n in names):
        raise ValueError("Use the exact spelling time_id for an ordering column.")
    columns = [k for k in names if k not in (target, "time_id")]
    if not 1 <= len(columns) <= 100:
        raise ValueError("Select between one and 100 numeric feature columns.")
    if len(rows) > MAX_ROWS or len(rows) * len(names) > MAX_CELLS:
        raise ValueError("Table exceeds the local row or cell limit.")
    train, labels, queries, order = [], [], [], []
    expected = set(names)
    for i, row in enumerate(rows, 1):
        if type(row) is not dict or set(row) != expected:
            raise ValueError(f"Column mismatch at data row {i}.")
        if "time_id" in row:
            stamp = row["time_id"]
            if type(stamp) is not int or not _finite(stamp) or (order and stamp <= order[-1]):
                raise ValueError("time_id must contain strictly increasing integers.")
            order.append(stamp)
        if any(not _finite(row[k]) for k in columns):
            raise ValueError(f"Missing, non-numeric or out-of-range feature at data row {i}.")
        values = [float(row[k]) for k in columns]
        y = row[target]
        if y is None:
            queries.append(values)
        elif queries:
            raise ValueError("Only final rows may have missing targets. Keep the known history first.")
        elif not _finite(y):
            raise ValueError(f"Invalid target at data row {i}.")
        else:
            train.append(values)
            labels.append(float(y))
    if len(train) < 4 or len(set(labels)) < 3:
        raise ValueError("Regression needs at least four labelled rows and three distinct target values.")
    if not queries:
        raise ValueError("Leave the target blank on at least one final row to predict.")
    if any(all(r[j] == y for r, y in zip(train, labels, strict=True)) for j in range(len(columns))):
        raise ValueError("A feature duplicates the target in the training rows. Review for leakage.")
    # Keep arbitrary column names and time identifiers out of the three upload objects.
    generic = [f"f{j}" for j in range(len(columns))]
    blobs = (_csv(train, generic), _csv(([v] for v in labels), ["y"]), _csv(queries, generic))
    summary = dict(training=len(train), queries=len(queries), columns=columns, target=target,
                   ordered=bool(order), model="v4_default", task="regression", tabpfn_calls=0)
    identity = [summary, order, [hashlib.sha256(b).hexdigest() for b in blobs]]
    summary["digest"] = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    return summary, blobs


def review(rows, target):
    """No credentials, file access or model calls. Semantic availability still needs review."""
    return _prepare(rows, target)[0]


def predict(rows, target, *, live=False, approve=None):
    summary, blobs = _prepare(rows, target)
    if live is not True or type(approve) is not str or not re.fullmatch("[a-f0-9]{64}", approve) or not hmac.compare_digest(approve, summary["digest"]):
        raise ValueError("Run check on this table first. Live prediction needs --live and its exact --approve digest.")
    values, meta, quote = transport.regress(*blobs, summary["training"], len(summary["columns"]), summary["queries"])
    if type(meta) is not dict or meta.get("billing_model_version") != "v4":
        raise ValueError("The provider did not confirm TabPFN-4.")
    if type(values) is not list or len(values) != summary["queries"] or not all(_finite(v) for v in values):
        raise ValueError("The provider did not return one finite number per query.")
    if not _finite(quote) or not 0 <= quote <= 50_000:
        raise ValueError("Invalid prediction quote.")
    return {**summary, "tabpfn_calls": 1, "predictions": values, "estimated_tokens": quote,
            "confirmed_model": "v4"}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("check", "predict"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.add_argument("csv", type=Path)
        command.add_argument("--target", required=True)
        if action == "predict":
            command.add_argument("--live", action="store_true", required=True,
                                 help="Upload authorised numeric data to Prior Labs. Charges can apply.")
            command.add_argument("--approve", required=True, help="Digest from the offline check.")
    args = parser.parse_args()
    try:
        rows = read_csv(args.csv)
        result = (review(rows, args.target) if args.action == "check"
                  else predict(rows, args.target, live=args.live, approve=args.approve))
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, KeyError, TypeError, IndexError, UnicodeError, json.JSONDecodeError):
        sys.exit("Unable to read the input or provider reply. Check the CSV, service and account access.")
    except (ValueError, RuntimeError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
