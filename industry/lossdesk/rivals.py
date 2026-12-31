"""Chronologically tuned alternatives for the signed hourly loss correction in MW."""

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from math import isfinite, sqrt, sumprod
from statistics import fmean

type _Row = Mapping[str, object]
type _Tree = float | tuple[int, int, _Tree, _Tree]


def _number(row: _Row, key: str) -> float:
    value = row[key]
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"{key} must be finite")
    return float(value)


def _columns(rows: Sequence[_Row], features: tuple[str, ...]) -> dict[str, list[float]]:
    return {key: [_number(row, key) for row in rows] for key in features}


def _tail_slope(pairs: list[tuple[float, float]]) -> float:
    """Constrained least absolute deviation fit through the origin."""
    weight = sum(abs(tail) for tail, _ in pairs)
    if not weight:
        return 0.0
    half = weight / 2
    for ratio, mass in sorted((y / x, abs(x)) for x, y in pairs if x):
        half -= mass
        if half <= 0:
            return min(1.0, max(0.0, ratio))
    raise ArithmeticError("weighted median unavailable")


def _persistence(x, y, query, choices):
    pairs = list(zip(x["tail"], y, strict=True))
    pooled = _tail_slope(pairs)
    groups = {}
    for hour, pair in zip(x["hour"], pairs, strict=True):
        groups.setdefault(hour, []).append(pair)
    local = {hour: _tail_slope(group) for hour, group in groups.items()}
    for share in choices:
        yield [
            tail * (pooled + share * (local.get(hour, pooled) - pooled))
            for hour, tail in zip(query["hour"], query["tail"], strict=True)
        ]


def _solve(gram, rhs, penalty):
    """Solve the positive definite ridge system by Cholesky factorization."""
    lower, forward = [], []
    for i, row in enumerate(gram):
        part = []
        for j in range(i):
            part.append((row[j] - sumprod(part, lower[j][:j])) / lower[j][j])
        diagonal = sqrt(row[i] + penalty - sumprod(part, part))
        forward.append((rhs[i] - sumprod(part, forward)) / diagonal)
        lower.append([*part, diagonal])
    result = [0.0] * len(rhs)
    for i in reversed(range(len(rhs))):
        known = sum(lower[j][i] * result[j] for j in range(i + 1, len(rhs)))
        result[i] = (forward[i] - known) / lower[i][i]
    return result


def _ridge(x, y, query, choices):
    n = len(y)
    combined = {k: col + query[k] for k, col in x.items()}
    columns = []
    interactions = []
    for key, values in combined.items():
        if key == "hour":
            continue
        mean = fmean(values[:n])
        scale = sqrt(fmean((v - mean) ** 2 for v in values[:n]))
        if scale:
            standardized = [(v - mean) / scale for v in values]
            columns.append(standardized)
            if key in ("last", "tail", "night", "level"):
                interactions.append(standardized)

    for hour in sorted(set(x["hour"])):
        mask = [float(h == hour) for h in combined["hour"]]
        columns.append(mask)
        columns.extend([v * b for v, b in zip(col, mask)] for col in interactions)

    # Center dummy and interaction columns too, so no penalty falls on the intercept.
    fit, predict_at = [], []
    for col in columns:
        mean = fmean(col[:n])
        fit.append([v - mean for v in col[:n]])
        predict_at.append([v - mean for v in col[n:]])
    intercept = fmean(y)
    centered = [v - intercept for v in y]
    gram = [[sumprod(c, d) for d in fit[: i + 1]] for i, c in enumerate(fit)]
    rhs = [sumprod(col, centered) for col in fit]
    for strength in choices:
        beta = _solve(gram, rhs, strength * n)
        yield [intercept + sumprod(beta, row) for row in zip(*predict_at, strict=True)]


def _tree(columns, residual, indices, min_leaf, depth) -> _Tree:
    """Fit one regression tree to the current training residuals."""
    count = len(indices)
    total = sum(residual[i] for i in indices)
    best_gain, split = 0.0, None
    if depth and count >= 2 * min_leaf:
        for feature, bins in enumerate(columns):
            counts, totals = [0] * 32, [0.0] * 32
            for i in indices:
                bucket = bins[i]
                counts[bucket] += 1
                totals[bucket] += residual[i]
            left, subtotal = 0, 0.0
            for cut, frequency in enumerate(counts[:-1]):
                if not frequency:
                    continue
                left += frequency
                subtotal += totals[cut]
                right = count - left
                if min(left, right) < min_leaf:
                    continue
                gain = (count * subtotal - left * total) ** 2 / (left * right)
                if gain > best_gain:
                    best_gain, split = gain, (feature, cut)
    if split is None:
        return total / count
    feature, cut = split
    bins = columns[feature]
    lo, hi = [], []
    for i in indices:
        (lo if bins[i] <= cut else hi).append(i)
    return (
        feature, cut,
        _tree(columns, residual, lo, min_leaf, depth - 1),
        _tree(columns, residual, hi, min_leaf, depth - 1),
    )


def _boost(x, y, query, choices):
    n = len(y)
    columns = []
    for key, values in x.items():
        ordered = sorted(values)
        cuts = sorted({ordered[(n * k - 1) // 32] for k in range(1, 32)} - {ordered[-1]})
        if cuts:
            columns.append([bisect_left(cuts, v) for v in values + query[key]])
    train_ids = range(n)
    pred = [fmean(y)] * (n + len(query["hour"]))
    for step in range(1, max(choices) + 1):
        residual = [y[i] - pred[i] for i in train_ids]
        tree = _tree(columns, residual, train_ids, max(4, n // 250), 3)
        for i in range(len(pred)):
            node = tree
            while isinstance(node, tuple):
                feature, cut, lo, hi = node
                node = lo if columns[feature][i] <= cut else hi
            pred[i] += 0.1 * node
        if step in choices:
            yield pred[n:]


def predict(
    train: Sequence[_Row], test: Sequence[_Row], features: tuple[str, ...]
) -> dict[str, list[float]]:
    """Fit on chronological training days. Test labels are never read."""
    if {"delta", "actual"}.intersection(features) or len(set(features)) != len(features):
        raise ValueError("features must be unique and exclude outcomes")
    if not {"hour", "tail"}.issubset(features):
        raise ValueError("hour and tail are required")
    x = _columns(train, features)
    y = [_number(row, "delta") for row in train]
    if len(train) < 24 or len(train) % 12:
        raise ValueError("at least two chronological delivery days are required")
    for i, hour in enumerate(x["hour"]):
        if hour != 12 + i % 12:
            raise ValueError("expected hourly training rows from 12 to 23")
        if "day" in train[0]:
            day = str(train[i]["day"])
            if day != str(train[i - i % 12]["day"]) or (
                i and i % 12 == 0 and day <= str(train[i - 1]["day"])
            ):
                raise ValueError("training requires chronological ISO dates")
    cut = (4 * (len(train) // 12) // 5) * 12
    fit = {k: values[:cut] for k, values in x.items()}
    validation = {k: values[cut:] for k, values in x.items()}
    targets = y[cut:]
    query = _columns(test, features)
    output = {}
    for name, run, choices in (
        ("shrunk_tail", _persistence, (0, 0.25, 0.5, 0.75, 1)),
        ("ridge_hour", _ridge, (1.0, 0.1, 0.01, 0.001, 0.0001)),
        ("boosted_trees", _boost, (8, 16, 32, 64, 96)),
    ):
        errors = [
            sum(abs(a - b) for a, b in zip(pred, targets, strict=True))
            for pred in run(fit, y[:cut], validation, choices)
        ]
        best = choices[errors.index(min(errors))]
        output[name] = next(run(x, y, query, (best,)))
    return output
