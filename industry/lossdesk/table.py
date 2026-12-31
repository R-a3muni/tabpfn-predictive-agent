"""Build the 09:45 information set. All timestamps are German wall time."""
import argparse
import csv
import hashlib
import io
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, date, time, timedelta
from pathlib import Path
from statistics import fmean, pstdev

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work"
PROOF = ROOT / "proof"
YEARS = (2023, 2024, 2025, 2026)
BASIC = ("hour","month","weekday","forecast_band","level","swing","profile","ramp","peak","span")
FEATURES = BASIC + ("night","dawn","early","tail","last","trend","scatter","jump","relative","since")
TARGET = "delta"
DISPLAY = ("day","hour","latest","last_start","known","last","tail","base",TARGET)
TIMESTAMP = "%d.%m.%Y %H:%M"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stamp(value):
    return datetime.strptime(value,TIMESTAMP) if value else None


def number(value):
    v = float(value.replace(",","."))
    if not math.isfinite(v) or v < 0:
        raise ValueError("Invalid MW")
    return v


def parse(payload):
    by_day = defaultdict(list)
    stream = io.StringIO(payload.decode("utf-8-sig"), newline="")
    reader = csv.reader(stream, delimiter=";")
    if next(reader) != ["Datum","Uhrzeit","Vortagesprognose aktualisiert","Istwert aktualisiert",
                        "Vortagesprognose [MW]","Istwert [MW]"]:
        raise ValueError("Grid loss export columns changed")
    for record in reader:
        if record:
            day, slot, ft, at, f, a = record
            by_day[datetime.strptime(day,"%d.%m.%Y").date()].append((slot,stamp(ft),stamp(at),f,a))
    return by_day


def snapshot(day, records):
    """Rebuild the frozen training cut. A minute label of 09:45 is too late.

    Unlike an explicit reviewed book, source minute labels give no evidence of
    availability at the very start of that minute. Do not change the cut on replay.
    """
    if len(records)!=96:
        raise ValueError("day length")
    lock = datetime.combine(day, time(9,45))
    known, history, stamps = [], {}, []
    for i,(slot,ft,at,f,a) in enumerate(records):
        start = datetime.combine(day,time.min)+timedelta(minutes=15*i)
        if slot != f"{start:%H:%M} - {start+timedelta(minutes=15):%H:%M}":
            raise ValueError("slot order")
        if not ft or ft >= lock or not f:
            raise ValueError("forecast not known")
        known.append(number(f))
        if at and at < lock and start+timedelta(minutes=15) <= at and a:
            history[i] = number(a) - known[i]
            stamps.append(at)
    if not history or max(history)<35 or len(history)<32:
        raise ValueError("morning coverage")
    last = max(history)
    if not all(i in history for i in range(last-3,last+1)):
        raise ValueError("tail gap")
    tail = fmean(history[i] for i in range(last-3,last+1))
    base = fmean(known[last-3:last+1])
    night, dawn, early = (fmean(v for k,v in history.items() if lo<=k<hi)
                          for lo,hi in ((0,12),(12,24),(24,32)))
    info = dict(day=day.isoformat(), latest=max(stamps).strftime("%H:%M"),
                last_start=records[last][0][:5], known=len(history))
    result = []
    for h in range(12,24):
        j = h*4
        p = fmean(known[j:j+4])
        values = (h,day.month,day.weekday(),round(p/25),p-base,p-fmean(known[:12]),
                  p-fmean(known[48:]),p-fmean(known[j-4:j]),max(known[48:])-p,
                  max(known[48:])-min(known[48:]),night,dawn,early,tail,history[last],
                  tail-early,pstdev(history.values()),history[last]-tail,tail/max(1,base),
                  (lock-max(stamps)).total_seconds()/60)
        result.append({**info,**dict(zip(FEATURES,(round(v,4) for v in values),strict=True)),
                       "base":known[j:j+4]})
    return result


def examples(day, records):
    rows = snapshot(day, records)
    for row in rows:
        j = int(row["hour"])*4
        row["actual"] = [number(v[4]) for v in records[j:j+4]]
        row[TARGET] = round(fmean(a-b for a,b in zip(row["actual"],row["base"])),4)
    return rows


def display(row):
    """Keep the original shape in the model table. This view gives hourly means."""
    return {k:(fmean(row[k]) if k=="base" else "" if k==TARGET else row[k]) for k in DISPLAY}


def forecast_data(day):
    """Keep labelled test years outside the prediction call, even on a historical day."""
    training=json.loads((WORK/"training.json").read_text(encoding="utf-8"))
    if not training or any(r["day"]>="2025" for r in training):
        raise ValueError("Invalid training vintage")
    return training+delivery(day)


def delivery(day):
    d=date.fromisoformat(day)
    if d.year!=2026:
        raise ValueError("Select a delivery date in 2026")
    records=parse(reviewed_archive(d.year)).get(d,[])
    return snapshot(d,records)


def reviewed_archive(year):
    """Read an authorised local export only after checking its recorded identity."""
    if year not in YEARS:
        raise ValueError("Unknown year")
    path = WORK / f"{year}.csv"
    if not path.is_file():
        raise ValueError(f"Missing work/{year}.csv. Use the offline demo or supply the reviewed archive.")
    if path.stat().st_size > 5_000_000:
        raise ValueError("Unexpected export size")
    data = path.read_bytes()
    pins = json.loads((PROOF / "audit.json").read_text(encoding="utf-8-sig"))
    if digest(data) != pins[str(year)]["sha256"]:
        raise ValueError(f"Unverified grid loss archive for {year}")
    return data


def prepare():
    stats, table = {}, []
    for year in YEARS:
        data=reviewed_archive(year)
        groups=parse(data)
        skipped=Counter()
        for day,records in sorted(groups.items()):
            if day.year != year:
                raise ValueError("Unexpected year")
            try:
                table.extend(examples(day,records))
            except ValueError as exc:
                skipped[str(exc)]+=1
        stats[year]=dict(sha256=digest(data),days=len(groups),skipped=dict(skipped))
    print(json.dumps(stats,indent=2))
    (WORK/"audit.json").write_text(json.dumps(stats,indent=2),encoding="utf-8")
    (WORK/"hours.json").write_text(json.dumps(table,allow_nan=False),encoding="utf-8")
    training=[r for r in table if r["day"]<"2025"]
    (WORK/"training.json").write_text(json.dumps(training,allow_nan=False),encoding="utf-8")
    with (WORK/"delivery.csv").open("w",encoding="utf-8",newline="") as out:
        writer=csv.DictWriter(out,fieldnames=DISPLAY,lineterminator="\n")
        writer.writeheader()
        writer.writerows(display(r) for r in table if r["day"].startswith("2026"))


def rows():
    return json.loads((WORK/"hours.json").read_text(encoding="utf-8"))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description="Rebuild from the approved local annual CSVs in work/.")
    parser.parse_args()
    try:
        prepare()
    except ValueError as exc:
        parser.error(str(exc))
