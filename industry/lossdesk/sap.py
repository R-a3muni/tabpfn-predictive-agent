"""Local SAP IS-U-EDM profile exchange for one German IDA3 review. No transport."""

import argparse
import json
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext

SLOTS = 48
TICK = Decimal("0.1")
# Synthetic EDM profile numbers. Keep the procurement snapshot separate from both drafts.
BOOKED = "000000000000000101"
DEMAND = "000000000000000102"
POSITION = "000000000000000103"


def _day(day: str) -> date:
    if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ValueError("Expected delivery day YYYY-MM-DD")
    delivery = date.fromisoformat(day)
    if delivery == date.max:
        raise ValueError("Cannot represent the next midnight")
    return delivery


def _curve(values: list[float], size=SLOTS) -> list[Decimal]:
    if not isinstance(values, list) or len(values) != size:
        raise ValueError(f"Expected {size} MW values")
    result = []
    for v in values:
        if type(v) not in (int, float):
            raise ValueError("Expected numeric MW")
        amount = Decimal(str(v))
        if not amount.is_finite() or len(format(amount, "f")) > 31:
            raise ValueError("MW must fit the 31-character profile value field")
        result.append(amount)
    return result


def revise(base: list[float], hourly_delta: list[float]) -> list[float]:
    """Apply each hourly correction in MW to its four original quarter-hours."""
    shifts = _curve(hourly_delta, 12)
    return [float(v + shifts[i // 4]) for i, v in enumerate(_curve(base))]


def propose(day: str, forecast: list[float], booked: list[float]) -> list[float]:
    """Signed uncovered MW, given revised total demand and current net procurement."""
    _day(day)
    proposals = []
    with localcontext() as context:
        context.prec = 64
        for target, covered in zip(_curve(forecast), _curve(booked), strict=True):
            gap = (target - covered).quantize(TICK, rounding=ROUND_HALF_UP)
            if Decimal(str(float(gap))) != gap:
                raise ValueError("Rounded MW would lose precision")
            proposals.append(float(gap) if gap else 0.0)
    return proposals


def exposure(gaps):
    """Prevent unlike delivery intervals from disappearing into a daily net."""
    values=_curve(gaps)
    short=sum(max(0,v) for v in values)/Decimal(4)
    long=sum(max(0,-v) for v in values)/Decimal(4)
    return dict(short_MWh=float(short),surplus_MWh=float(long),
                net_MWh=float(short-long),gross_MWh=float(short+long),
                hidden_by_netting_MWh=float(2*min(short,long)))


def _window(day, profile):
    if not isinstance(profile, str) or not re.fullmatch(r"[0-9]{18}", profile):
        raise ValueError("Expected an 18-digit EDM profile number")
    start = datetime.combine(_day(day), time(12))
    return start, start + timedelta(hours=12)


def _bounds(start, end):
    return dict(DATEFROM=start.date().isoformat().replace("-", ""), TIMEFROM=start.strftime("%H%M%S"),
                DATETO=end.date().isoformat().replace("-", ""), TIMETO=end.strftime("%H%M%S"))


def get_request(day: str, profile: str) -> dict:
    """BAPI_ISUPROFILE_GET arguments. Explicitly suppress status changes."""
    return dict(PROFILE=profile, **_bounds(*_window(day, profile)), TIMEZONE="CET", STATUSUPDATE=" ")


def _intervals(day, profile, status):
    if status not in ("01", "02"):
        raise ValueError("Expected mapped status 01 (valid) or 02 (estimate)")
    start, stop = _window(day, profile)
    delivery = start.date()

    def last_sunday(month):
        last = date(delivery.year, month, 31)
        return last - timedelta(days=(last.weekday() + 1) % 7)

    # Both German clock changes occur before noon. Even on those days all 48
    # intervals use the same local offset, including the midnight endpoint.
    offset = "+02" if last_sunday(3) <= delivery < last_sunday(10) else "+01"
    while start < stop:
        end = start + timedelta(minutes=15)
        yield dict(PROFILE=profile, **_bounds(start, end), FROMOFFSET=offset, TOOFFSET=offset,
                   STATUS=status, UNIT="MW")
        start = end


def import_request(day: str, profile: str, values: list[float], *, status="02") -> dict:
    """Build BAPI_ISUPROFILE_IMPORT table arguments without invoking the BAPI."""
    rows = []
    for slot, amount in zip(_intervals(day, profile, status), _curve(values), strict=True):
        rows.append({**slot, "VALUE": format(amount, "f")})
    return {"XNOCOMMIT": "X", "PROFILEVALUES": rows}


def read_profile(day: str, profile: str, result: dict, *, status="01") -> list[float]:
    """Parse a BAPI_ISUPROFILE_GET result normalized to unpadded character fields."""
    if not isinstance(result, dict) or not isinstance(result.get("RETURN"), list):
        raise ValueError("Missing BAPI return table")
    for message in result["RETURN"]:
        if not isinstance(message, dict) or message.get("TYPE") not in ("S", "I"):
            raise ValueError("SAP reported a warning, error or unknown status")
    rows = result.get("PROFILEVALUES")
    if not isinstance(rows, list) or len(rows) != SLOTS:
        raise ValueError("Incomplete BAPI profile")
    values = []
    for index, (row, slot) in enumerate(zip(rows, _intervals(day, profile, status), strict=True)):
        if not isinstance(row, dict) or any(row.get(k) != v for k, v in slot.items()):
            raise ValueError(f"Unexpected profile, interval, unit or status at slot {index + 1}")
        raw = row.get("VALUE")
        if not isinstance(raw, str) or len(raw) > 31 or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", raw):
            raise ValueError(f"Invalid decimal MW at slot {index + 1}")
        value = float(raw)
        if Decimal(str(value)) != Decimal(raw):
            raise ValueError(f"MW precision loss at slot {index + 1}")
        values.append(value)
    return values


def review(day: str, forecast: list[float], result: dict, *, at: str) -> dict:
    """Rebase on an externally supplied GET response at a simulated local HH:MM."""
    if not isinstance(at, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", at):
        raise ValueError("Expected local review time HH:MM")
    if time.fromisoformat(at) >= time(10):
        raise ValueError("IDA3 review closed at 10:00 German local time")
    booked = read_profile(day, BOOKED, result)
    proposal = propose(day, forecast, booked)
    return {
        "mode": "simulation", "day": day, "review_local": at,
        "BAPI_ISUPROFILE_GET": get_request(day, BOOKED),
        "booked_mw": booked, "proposal": proposal, "exposure": exposure(proposal),
        "BAPI_ISUPROFILE_IMPORT": {
            "demand": import_request(day, DEMAND, forecast),
            "position": import_request(day, POSITION, proposal),
        },
    }


def exchange(day: str, forecast: list[float], booked: list[float], *, at="09:45") -> dict:
    """Simulate a current procurement response and round-trip both draft profiles."""
    current = import_request(day, BOOKED, booked, status="01")
    result = {"RETURN": [], "PROFILEVALUES": current["PROFILEVALUES"]}
    packet = review(day, forecast, result, at=at)
    for role, profile, expected in (("demand", DEMAND, forecast),
                                    ("position", POSITION, packet["proposal"])):
        draft = packet["BAPI_ISUPROFILE_IMPORT"][role]
        returned = {"RETURN": [], "PROFILEVALUES": draft["PROFILEVALUES"]}
        if read_profile(day, profile, returned, status="02") != expected:
            raise ValueError("Profile round-trip mismatch")
    return packet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", default="2026-07-01", help="Simulated German delivery date")
    parser.add_argument("--json", action="store_true", help="Show the full local BAPI arguments")
    args = parser.parse_args()
    target = revise([200.0] * SLOTS, [12.0] + [0.0] * 11)
    booked = [208.0] * 4 + [200.0] * 44
    packet = exchange(args.day, target, booked)
    if args.json:
        print(json.dumps(packet, indent=2, allow_nan=False))
        return
    filled = exchange(args.day, target, target, at="09:50")
    gap = packet["proposal"][0]
    print(f"SIMULATION | {args.day} | German local time | 48 quarter-hours | no orders")
    print("BAPI_ISUPROFILE_GET | booked profile | status updates off")
    print("09:45 review for 12:00-12:15 | 200 MW base + 12 MW correction = 212 MW")
    print(f"208 MW already covered | position {gap:+.1f} MW ({gap / 4:+.2f} MWh)")
    print(f"09:50 simulated full coverage | revised position {filled['proposal'][0]:+.1f} MW")
    print("BAPI_ISUPROFILE_IMPORT | demand and position drafts verified locally")


if __name__ == "__main__":
    main()
