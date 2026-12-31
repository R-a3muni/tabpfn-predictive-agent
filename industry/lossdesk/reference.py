"""Resolve a pre-delivery question against an explicit forecast vintage and book.

This file is independently importable. Callers supply trusted snapshot metadata
and enforce their own market deadlines. No model or exchange is connected here.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from inspect import signature
from math import isfinite
from typing import Literal


@dataclass(frozen=True)
class Window:
    """Consecutive delivery slots of equal elapsed length, in chronological order."""

    asset: str
    start: datetime
    minutes: int
    count: int


@dataclass(frozen=True)
class Snapshot:
    """One known-at time and one source for all average MW values in this window."""

    window: Window
    stamp: datetime
    values: tuple[float, ...]
    source: str
    unit: str = "MW"


def _instant(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An offset-aware timestamp is required")
    try:
        utc = value.astimezone(UTC)
        if utc.astimezone(value.tzinfo) != value:
            raise ValueError("Nonexistent local time")
        return utc
    except OverflowError as exc:
        raise ValueError("Timestamp outside supported range") from exc


def _key(window: Window) -> tuple:
    if not isinstance(window, Window) or not isinstance(window.asset, str) or not window.asset.strip():
        raise ValueError("Identify the delivery asset")
    if any(type(n) is not int or n <= 0 for n in (window.minutes, window.count)):
        raise ValueError("Slot duration and count must be positive integers")
    start = _instant(window.start)
    try:
        start + timedelta(minutes=window.minutes * window.count)
    except OverflowError as exc:
        raise ValueError("Delivery window outside supported range") from exc
    return window.asset, start, window.minutes, window.count


def _available(stamp, cutoff, role):
    known = _instant(stamp)
    if known > cutoff:
        raise ValueError(f"{role} unavailable at review time")
    return known


def _basis(basis):
    if basis not in ("original", "updated"):
        raise ValueError("Which reference should be used, original or updated?")


@dataclass(frozen=True)
class Revision:
    """Caller attests access and supplies every version for the same key."""
    snapshot: Snapshot
    received: datetime
    evidence: Literal["verified", "unknown", "denied", "conflict"]


def select_revision(window: Window, at: datetime, versions: tuple[Revision, ...]) -> Revision | None:
    """Return the most recently issued visible version, independently of inbox order.

    None means a verified pending delivery. Missing or contested evidence must
    not be converted to an implicit request to run a model.
    """
    key, cutoff = _key(window), _instant(at)
    if not versions:
        raise ValueError("Missing version history")
    visible = {}
    for version in versions:
        if not isinstance(version, Revision) or version.evidence != "verified":
            raise ValueError("Unverified revision access or conflicting evidence")
        if not isinstance(version.snapshot, Snapshot) or _key(version.snapshot.window) != key:
            raise ValueError("Revision belongs to another delivery window")
        issued, received = _instant(version.snapshot.stamp), _instant(version.received)
        if received < issued:
            raise ValueError("Receipt before publication")
        if received > cutoff:
            continue
        _check(version.snapshot, key, cutoff, "updated")
        if issued in visible and visible[issued].snapshot.values != version.snapshot.values:
            raise ValueError("Conflicting visible versions at the same issue time")
        if issued not in visible or received < _instant(visible[issued].received):
            visible[issued] = version
    return visible[max(visible)] if visible else None


def information_route(*, at: datetime, published: datetime | None, received: datetime | None,
                      request: Literal["fact","estimate"], target_start: datetime,
                      eligible: bool, conflict: bool=False) -> str:
    """A date in an archive is not proof of receipt by a specific user.

    The release must belong to the requested quantity and version. For an
    unobserved, predictable future quantity, an explicitly requested estimate
    can use the earlier information set. Never estimate an administrative fact.
    """
    if request not in ("fact","estimate") or type(eligible) is not bool or type(conflict) is not bool:
        raise ValueError("Invalid request or evidence flag")
    now=_instant(at)
    if conflict or published is None or received is None:
        return "clarify"
    issued,seen=_instant(published),_instant(received)
    if seen<issued:
        return "clarify"
    if seen<=now:
        return "fact"
    if request=="estimate" and eligible and now<_instant(target_start):
        return "forecast"
    return "clarify"


def compare_range(*, at: datetime, reference_at: datetime, observation_at: datetime,
                  reference_key: tuple[str,str,str,str], observation_key: tuple[str,str,str,str],
                  low: float, high: float, observed: float, basis: str) -> dict:
    """Compare reported totals within one entity, period, metric definition and unit.

    Map the requested vintage to a published range in the domain adapter. This
    operation never converts a reported capacity or cumulative total to energy.
    """
    _basis(basis)
    cutoff=_instant(at)
    _available(reference_at,cutoff,"reference")
    _available(observation_at,cutoff,"observation")
    for key in (reference_key,observation_key):
        if (type(key) is not tuple or len(key)!=4
                or not all(type(s) is str and s.strip() for s in key)):
            raise ValueError("Need entity, period, scope and unit for both sides")
    if reference_key!=observation_key:
        raise ValueError("Incompatible entity, period, scope or unit")
    if any(type(x) not in (int,float) or not isfinite(x) for x in (low,high,observed)) or low>high:
        raise ValueError("Invalid reported range or observation")
    lo,hi,value=(Fraction(str(v)) for v in (low,high,observed))
    return dict(basis=basis,entity=reference_key[0],period=reference_key[1],
                scope=reference_key[2],unit=reference_key[3],reference_at=reference_at.isoformat(),
                observation_at=observation_at.isoformat(),at=at.isoformat(),low=low,high=high,
                observed=observed,difference_to_low=float(value-lo),difference_to_high=float(value-hi),
                status="below" if value<lo else "above" if value>hi else "inside",tabpfn_calls=0)


def _check(snapshot: Snapshot, key: tuple, cutoff: datetime, role: str) -> datetime:
    if not isinstance(snapshot, Snapshot):
        raise ValueError(f"Missing or invalid {role} snapshot")
    if _key(snapshot.window) != key:
        raise ValueError(f"Different asset or delivery window for {role}")
    if not isinstance(snapshot.source, str) or not snapshot.source.strip():
        raise ValueError(f"Missing {role} source")
    stamp = _available(snapshot.stamp, cutoff, role)
    if snapshot.unit != "MW" or not isinstance(snapshot.values, tuple) or len(snapshot.values) != key[3]:
        raise ValueError(f"Expected one MW value for each {role} slot")
    try:
        for value in snapshot.values:
            if type(value) not in (int, float) or not isfinite(value):
                raise ValueError(f"Invalid {role} MW")
    except OverflowError as exc:
        raise ValueError(f"Invalid {role} MW") from exc
    return stamp


def resolve(
    window: Window, at: datetime, original: Snapshot, book: Snapshot, *,
    basis: Literal["original", "updated"] | None = None,
    updated: Snapshot | None = None,
    estimate: Callable[[], Snapshot] | None = None,
    reverse: bool = False,
    max_age: timedelta | None = None,
) -> dict:
    """Select a known reference or call estimate once for a missing update.

    A missing basis requires clarification. Every used snapshot must be
    available at the cutoff. Positive gaps mean uncovered demand unless reversed.
    No trade tick is applied. Calls count local estimator invocations only.
    """
    _basis(basis)
    if basis == "original":
        updated, estimate = None, None
    if type(reverse) is not bool or (estimate is not None and not callable(estimate)):
        raise ValueError("Invalid direction or estimator")
    key, cutoff = _key(window), _instant(at)
    if cutoff >= key[1]:
        raise ValueError("Review must precede delivery")
    issued = _check(original, key, cutoff, "original")
    booked = _check(book, key, cutoff, "book")
    if max_age is not None:
        if not isinstance(max_age, timedelta) or max_age < timedelta(0):
            raise ValueError("Expected a nonnegative book age limit")
        if cutoff - booked > max_age:
            raise ValueError("Stale book")

    calls = 0
    if basis == "updated" and updated is None:
        if estimate is None:
            raise ValueError("Missing updated reference or estimator")
        if issued >= cutoff:
            raise ValueError("No later update can be available at the cutoff")
        try:
            signature(estimate).bind()
        except (TypeError, ValueError) as exc:
            raise ValueError("Expected an estimator with no required arguments") from exc
        updated = estimate()
        calls = 1
        if updated is None:
            raise ValueError("Estimator did not supply an update")
    if updated is not None:
        if _check(updated, key, cutoff, "updated") <= issued:
            raise ValueError("Update must be newer than the original reference")
    reference = updated if basis == "updated" and updated is not None else original

    # Interpret decimal inputs as quoted. Keep exact differences and elapsed
    # hours until the final JSON-compatible conversion, even at half ticks.
    sign = -1 if reverse else 1
    gaps = [sign * (Fraction(str(r)) - Fraction(str(b)))
            for r, b in zip(reference.values, book.values, strict=True)]
    hours = Fraction(window.minutes, 60)
    try:
        return {
            "gap_MW": [float(x) for x in gaps],
            "net_MWh": float(sum(gaps) * hours),
            "gross_MWh": float(sum(map(abs, gaps)) * hours),
            "calls": calls, "basis": basis,
            "book_at": book.stamp.isoformat(), "reference_at": reference.stamp.isoformat(),
            "direction": "book_minus_reference" if reverse else "reference_minus_book",
            "book_source": book.source, "reference_source": reference.source,
            "at": at.isoformat(), "asset": window.asset, "start": window.start.isoformat(),
            "minutes": window.minutes, "count": window.count,
        }
    except OverflowError as exc:
        raise ValueError("Position exceeds numeric range") from exc
