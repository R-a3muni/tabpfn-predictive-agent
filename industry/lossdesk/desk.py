"""No execution route. A forecast revises demand, a position also needs the book."""
import csv
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import math
import re
from pathlib import Path
from . import model, planner, sap, table, shape, reference

DESK=table.ROOT/"data"/"desk.csv"
DAYS=("2026-12-22","2026-06-14","2026-04-01")
PIN="aad3269a61a0c3f4e9f549aad1d70efc597d978c5e4e1a9aa8f1b5b2d9b840af"
YEAR_PIN="0ebce03fac1cd54ddf832c7dde7c8f8d107dc07aa3d33ff12329d0d52e618e00"


def read(day, path=DESK):
    text=Path(path).read_text(encoding="utf-8-sig")
    if table.digest(text.encode()) not in (PIN,YEAR_PIN):
        raise ValueError("Unrecognised snapshot. No upload. Use the reviewed desk table.")
    case=[r for r in csv.DictReader(text.splitlines()) if r["day"]==day]
    if len(case)!=12 or any(r["delta"] or int(r["hour"])!=i+12 for i,r in enumerate(case)):
        raise ValueError("Missing hour or exposed target")
    for row in case:
        row["tilt"]=""  # Secondary target derived only from historical training quarters.
    return case


def forecast(day,live):
    if live:
        if not (table.WORK/"training.json").exists():
            raise ValueError("Prepare the approved local archives with python -m lossdesk.table")
        return model.run(table.forecast_data(day),day,live=True)
    folder=table.PROOF if day in DAYS else table.PROOF/"daily"
    if not (folder/model.name(day)).is_file():
        raise ValueError("No isolated receipt for this day. Use --live to request a new prediction.")
    record=json.loads((folder/model.name(day)).read_text(encoding="utf-8"))
    ident=record["inputs"]
    keys=[dict(day=day,hour=h) for h in range(12,24)]
    if (ident["keys"]!=table.digest(model.encode(keys,["day","hour"])) or
            ident["task"]!="regression" or ident["target"]!="delta" or ident["queries"]!=12 or
            ident["columns"]!=list(table.FEATURES) or record["metadata"]["billing_model_version"]!="v4"
            or len(record["correction"])!=12 or not all(math.isfinite(v) for v in record["correction"])):
        raise ValueError("Mismatched prediction receipt")
    return record


def profile(case,corrections):
    day=case[0]["day"]
    if day in DAYS:
        # All four published quarters coincide in each of the 36 bundled hours.
        base=[float(r["base"]) for r in case for _ in range(4)]
    else:
        original=table.delivery(day)
        if any({**{k:str(v) for k,v in table.display(row).items()},"tilt":""}!=shown
               for row,shown in zip(original,case,strict=True)):
            raise ValueError("The desk view and source quarters differ")
        base=[mw for row in original for mw in row["base"]]
    revised=sap.revise(base,corrections)
    if min(revised)<0:
        raise ValueError("Negative predicted demand. Stop for review.")
    return revised


def rebase(day, path, at, as_of, booked=None, response=None):
    """Reconcile a previously estimated profile without repeating inference."""
    if not all(re.fullmatch(r"[0-9]{2}:[0-9]{2}",v) for v in (at,as_of)):
        raise ValueError("Use local HH:MM")
    current,updated=map(time.fromisoformat,(at,as_of))
    if not time(9,45)<=updated<=current<time(10) or current.minute-updated.minute>2:
        raise ValueError("Check auction clock and book freshness. Refresh the snapshot.")
    if (response is None)==(booked is None):
        raise ValueError("Supply exactly one simulated book")
    case=read(day,path)
    revised=profile(case,forecast(day,False)["correction"])
    if response is not None:
        packet=sap.review(day,revised,response,at=at)
    else:
        if not math.isfinite(booked) or not 0<=booked<=10000:
            raise ValueError("Invalid simulated book")
        packet=sap.exchange(day,revised,[booked]*48,at=at)
    return {**packet,"book_as_of":as_of,"tabpfn_calls":0,"hold":True}


def review_time(day,clock):
    if not re.fullmatch(r"[0-9]{2}:[0-9]{2}",clock):
        raise ValueError("Expected German clock HH:MM")
    d=datetime.fromisoformat(day)
    def sunday(month):
        end=d.replace(month=month,day=31)
        return end-timedelta(days=(end.weekday()+1)%7)
    offset=2 if sunday(3)<=d<sunday(10) else 1
    return datetime.combine(d.date(),time.fromisoformat(clock),timezone(timedelta(hours=offset)))


def reconcile(case,hours,booked,at,as_of,metric,load):
    """Only materialise a book for the requested hours. One model query at most."""
    day=case[0]["day"]
    now=review_time(day,at)
    stamp=review_time(day,as_of)
    cut=review_time(day,"09:45")
    if stamp<cut or not cut<=now<review_time(day,"10:00"):
        raise ValueError("Supply a current book in the review window")
    base=profile(case,[0.0]*12)
    evidence={}
    revised=None
    for h in hours:
        j=4*(h-12)
        window=reference.Window("DE / grid losses",now.replace(hour=h,minute=0),15,4)
        # Latest possible minute in the verified day-ahead snapshot, not an arrival log.
        original=reference.Snapshot(window,cut-timedelta(minutes=1),tuple(base[j:j+4]),
                                    "Grid operator day-ahead, known by 09:44")
        book=reference.Snapshot(window,stamp,(booked,)*4,"simulated flat coverage")
        def revision():
            nonlocal revised
            if revised is None:
                revised=profile(case,load()["correction"])
            return reference.Snapshot(window,cut,tuple(revised[j:j+4]),"TabPFN-4 at simulated cut")
        record=reference.resolve(window,now,original,book,
                                 basis="updated" if metric=="position" else "original",
                                 estimate=revision,reverse=metric=="book_minus_plan",
                                 max_age=timedelta(minutes=2))
        q=[float(Decimal(str(v)).quantize(sap.TICK,rounding=ROUND_HALF_UP)) for v in record["gap_MW"]]
        evidence[h]=(q,record)
    return evidence


# Use both languages independently of the host's locale. Keep a shared month
# attached to both days in "21. oder 22. Dezember" and "Dec 22–23".
_MONTHS={name:number for number,names in enumerate((
    "january januar jan", "february februar feb", "march märz maerz mar mär mrz",
    "april apr", "may mai", "june juni jun", "july juli jul", "august aug",
    "september sept sep", "october oktober oct okt", "november nov",
    "december dezember dec dez"),1) for name in names.split()}
_MONTH=r"("+"|".join(_MONTHS)+r")\b\.?"
_DAY=r"(?<![\w:.,])\d{1,2}(?:st|nd|rd|th)?\b(?![:.]\d|\s*MW(?:h)?\b)"
_DAYS=rf"({_DAY}(?:\.?\s*(?:[-–/]|and|or|to|und|oder|bis)\s*{_DAY})?)"
_NAMED_DATE=re.compile(
    rf"(?:{_DAYS}(?:\.\s*|\s+(?:of\s+)?|-){_MONTH}|\b{_MONTH}(?:\s+|-){_DAYS})"
    r"(?:(?:,\s*|\s+|-|(?<=\.))(\d{4})\b)?",re.I)


def check_day(question,day,at="09:45",book_as_of=None):
    # Distinguish an explicit review cutoff from the delivery interval or
    # the time label of a historical observation.
    for h,m in planner.BOOK_STAMP.findall(question):
        if f"{int(h):02d}:{m}"!=(book_as_of or at):
            raise ValueError("Check the booking time against the supplied book.")
    review=planner.BOOK_STAMP.sub(" ",question)
    for h,m in re.findall(r"\b(?:as[ -]of|stand|stichtag|cutoff)\s*[:=]?\s*(\d{1,2})[:.](\d{2})\b",review,re.I):
        if f"{int(h):02d}:{m}"!=at:
            raise ValueError("The question and the supplied review time disagree. Confirm the snapshot.")
    # In this replay "today" is the selected case. Tomorrow is not a second
    # delivery day in that snapshot. German "heute Morgen" refers to this morning.
    if re.search(r"\btomorrow\b|\bmorgen\b(?=\s+(?:um|ab|gegen|von|für|früh|mittag|abend|\d))|"
                 r"\bmorgig\w*\b|\bnächsten tag\b",question,re.I):
        raise ValueError("This snapshot covers the selected delivery day only. Confirm an explicit date.")
    dates=re.findall(r"\b\d{4}-\d{2}-\d{2}\b",question)
    for local in re.findall(r"\b\d{1,2}\.\d{1,2}\.\d{4}\b",question):
        dates.append(datetime.strptime(local,"%d.%m.%Y").date().isoformat())
    for before,month_after,month_before,after,year in _NAMED_DATE.findall(question):
        month=_MONTHS[(month_after or month_before).lower()]
        # A missing year refers to the selected snapshot, never the system clock.
        for number in re.findall(r"\d+",before or after):
            dates.append(f"{year or day[:4]}-{month:02d}-{int(number):02d}")
    if any(d!=day for d in dates):
        raise ValueError("Question and selected delivery day differ. Check --day.")


def check_observation_time(question,metric,row,at):
    """A clock on a factual request can label the observation or the review."""
    if metric not in ("last","tail","latest","known"):
        return
    for match in re.finditer(r"(?<![\d.])(\d{1,2})[:.](\d{2})(?!\d|\.\d)",question):
        h,m=match.groups()
        clock=f"{int(h):02d}:{m}"
        # A labelled observation may be older than the review. The only such
        # slot stored in the desk summary is the last measured quarter.
        prefix=question[:match.start()].strip()
        interval=re.search(r"(?:(?:quarter|interval)\b[^.?!:;\d]{0,36}\b(?:starting|starts|begins) at|"
                           r"(?:messintervall|viertelstunde) (?:ab|beginnt um))$",prefix,re.I)
        if clock==at and not interval:
            continue
        if (metric in ("last","latest") and clock==row["last_start"]
                and (interval or re.search(r"(?:error at|fehler um)$",prefix,re.I))):
            continue
        raise ValueError("Identify the review time separately from the measured quarter. This table is fixed at 09:45.")


def describe_gap(rows,key):
    """Keep the sign and the time unit in the text sent to the host."""
    lines=[]
    for row in rows:
        value=row[key]
        if isinstance(value,list):
            item=", ".join(f"{v:+.1f}" for v in value)+" MW in quarter order"
        else:
            item=f"{value:+.1f} MW"
        energy=row["net_MWh"] if "net_MWh" in row else row["open_MWh"]
        item+=f" ({energy:+g} MWh)"
        if "direction_uncertain" in row:
            radius=row["error_radius_MW"]
            item+=f", historical 90% radius {radius:.1f} MW"
            if not isinstance(value,list):
                item+=f", range {value-radius:+.1f} to {value+radius:+.1f} MW"
            if row["direction_uncertain"]:
                item+=" (includes zero)"
        lines.append(f"{row['hour']}:00 {item}")
    return " | ".join(lines)


def answer(question,day=DAYS[0],*,path=DESK,host=None,booked=None,at="09:45",as_of=None,live=False,cancelled=False,
           revision_rows=()):
    if not 1<=len(question.strip())<=500:
        raise ValueError("Supply a public question of 1 to 500 characters")
    check_day(question,day,at,as_of)
    if review_time(day,at)<review_time(day,"09:45"):
        return dict(day=day,cut="09:45",at=at,source="local",tabpfn_calls=0,hold=True,
                    plan=dict(route="clarify",metric="none",task="none",hours=[]),
                    answer="The 09:45 snapshot is unavailable at that time. Can you provide an earlier snapshot?")
    case=read(day,path)
    plan=planner.check(host if host is not None else planner.plan(question,day,list(case[0]),booked is not None),
                       question,booked_mw=booked,revision_rows=revision_rows)
    metric=plan["metric"]
    check_observation_time(question,metric,case[0],at)
    route=plan["route"]
    if route=="forecast" and booked is not None and metric=="delta":
        # A supplied book may indicate that the user really wants a position.
        # Never pass off the model's correction as the remaining requirement.
        return dict(day=day,cut="09:45",at=at,source="local",tabpfn_calls=0,hold=True,
                    plan=dict(route="clarify",metric="none",task="none",hours=[]),
                    answer="Do you want the forecast error alone or a gap against your coverage? "
                           "For a gap, should I use the published plan or the updated estimate?")
    hours=plan["hours"] or list(range(12,24))
    trace=dict(day=day,cut="09:45",plan=plan,tabpfn_calls=0,source="local",planner="host" if host is not None else "Gemini 4 Hydrogen")
    if route=="clarify":
        prompt="Should I use the published plan, updated demand or a balance against coverage?"
        if booked is not None:
            prompt="Should I subtract your coverage from the published plan or the updated estimate?"
        if re.search(r"viertel|quarter|15.min",question,re.I):
            prompt="Should total hourly MWh stay fixed while the four quarters change?"
        return {**trace,"answer":prompt,"hold":True}
    if route=="unsupported":
        return {**trace,"answer":"The table cannot establish actual trades, prices, causes or guaranteed outcomes. "
                "There are no probability labels or independent quarter forecasts. No order is possible."}
    if booked is not None and (type(booked) not in (int,float) or not math.isfinite(booked) or not 0<=booked<=10000):
        raise ValueError("Invalid hypothetical flat coverage in MW")
    if metric in (*planner.GAPS,"booked"):
        if booked is None:
            return {**trace,"answer":"What MW are already covered in each delivery quarter, "
                           "and what is the as-of time of that book?","hold":True}
        if as_of is None and (live or at!="09:45"):
            return {**trace,"answer":"What is the as-of time of the supplied booking?","hold":True}
    if as_of is not None and booked is None:
        raise ValueError("A timestamp cannot establish covered MW")
    if route=="forecast" and (cancelled or not time(9,45)<=time.fromisoformat(at)<time(10)):
        return {**trace,"answer":"IDA3 unavailable or outside review time. Reconcile the current book with the operator.","hold":True}
    receipt=None
    def load():
        nonlocal receipt
        if receipt is None:
            receipt=forecast(day,live)
        return receipt
    if metric in ("booked","plan_gap","book_minus_plan","position") and booked is not None:
        # A flat demo value without a stamp is a scenario at 09:45 only.
        evidence=reconcile(case,hours,booked,at,as_of or "09:45",metric,load)
        trace["book_as_of"]=as_of or "09:45"
        trace["book_time_assumed"]=as_of is None
        trace["coverage_hours"]=hours
        if metric!="booked":
            # resolve() counts callbacks, even when they only read a cached
            # profile. Only tabpfn_calls counts fresh requests across all hours.
            trace["references"]=[{k:v for k,v in evidence[h][1].items() if k!="calls"} for h in hours]
    if route=="fact":
        r=case[0]
        if metric=="booked":
            return {**trace,"why":"The current simulated book was supplied separately from the demand forecast.",
                    "covered_MWh":booked*len(hours),"covered_MW":booked,
                    "answer":f"{booked:.1f} MW already covered in every supplied quarter. No historical fill verified."}
        if metric in ("plan_gap","book_minus_plan"):
            reverse=metric=="book_minus_plan"
            rows=[]
            for h in hours:
                i=h-12
                q=evidence[h][0]
                row=dict(hour=h,base_MW=float(case[i]["base"]),booked_MW=booked,net_MWh=round(sum(q)/4,3))
                row["surplus_MW" if reverse else "open_MW"]=q[0] if len(set(q))==1 else q
                rows.append(row)
            msg=("Covered MW minus published plan. Positive means excess coverage." if reverse else
                 "Published plan minus covered MW. A negative gap means excess coverage.")
            msg+=" "+describe_gap(rows,"surplus_MW" if reverse else "open_MW")
            return {**trace,"answer":msg,"net_MWh":sum(v["net_MWh"] for v in rows),
                    "why":"Both quantities are given. No updated forecast was requested.",
                    "book":"simulated SAP EDM","hours":rows,"hold":True}
        if metric=="base":
            msg=" | ".join(f"{h}:00 day-ahead {float(case[h-12]['base']):.1f} MW" for h in hours)
            trace["published_MWh"]=sum(float(case[h-12]["base"]) for h in hours)
        else:
            msg={"last":f"{float(r['last']):+.2f} MW at {r['last_start']}, updated {r['latest']}.",
                 "tail":f"{float(r['tail']):+.2f} MW mean error over the last four known quarters.",
                 "latest":f"{r['latest']} local time for the quarter starting {r['last_start']}.",
                 "known":f"{r['known']} quarters had a measurement available."}[metric]
        return {**trace,"why":f"Column {metric} was available before 09:45. No target to estimate.","answer":msg}
    if metric=="tilt":
        if booked is not None:
            raise ValueError("Keep the fixed-energy experiment separate from the current book.")
        receipt,moves=shape.profile(day,live)
        shifts=" | ".join(f"{h}:00 "+", ".join(f"{v:+.1f}" for v in moves[h-12])+" MW" for h in hours)
        return {**trace,"source":"live TabPFN-4" if live else "recorded TabPFN-4",
                "tabpfn_calls":int(live),"receipt":{k:v for k,v in receipt.items() if k!="tilt"},
                "why":"Energy is fixed. Estimate the continuous slope of the four errors instead of their mean.",
                "answer":shifts+". Experimental MW shifts in quarter order, summing to zero. No individual quarter intervals. "
                         "230 of 4,152 test hours got worse. Turnover can exceed the benefit. No SAP draft.",
                "hours":[dict(hour=h,shift_MW=moves[h-12],net_change_MWh=0,
                              gross_change_MWh=round(sum(map(abs,moves[h-12]))/4,3)) for h in hours],
                "hold":True}
    receipt=load()
    trace.update(source="live TabPFN-4" if live else "recorded TabPFN-4",tabpfn_calls=int(live),
                 receipt={k:v for k,v in receipt.items() if k!="correction"})
    bands=json.loads((table.PROOF/"scores.json").read_text(encoding="utf-8"))["bands"]
    values=receipt["correction"]
    if metric!="position":
        profile(case,values)
    output=[]
    for h in hours:
        i=h-12
        shift=values[i]
        base=float(case[i]["base"])
        band=bands[str(h)]
        row=dict(hour=h,base_MW=base,delta_MW=round(shift,1),revised_MW=round(base+shift,1),
                 error_radius_MW=round(band,1))
        if re.search(r"mwh|megawatt.hour",question,re.I):
            row["hour_energy_MWh"]=row["revised_MW"]
        if metric=="position":
            gaps=evidence[h][0]
            row.update(booked_MW=booked,open_MW=gaps[0] if len(set(gaps))==1 else gaps,
                       open_MWh=round(sum(gaps)/4,3),
                       quarter_MWh=round(gaps[0]/4,3) if len(set(gaps))==1 else [round(m/4,3) for m in gaps],
                       # Use the same precision as the range shown to the buyer.
                       direction_uncertain=abs(round(sum(gaps)/4, 1)) <= row["error_radius_MW"])
        output.append(row)
    if metric=="position":
        trace["net_open_MWh"]=round(sum(r["open_MWh"] for r in output),3)
        trace["gross_open_MWh"]=round(sum(abs(v) for h in hours for v in evidence[h][0])/4,3)
    if re.search(r"mwh|megawatt.hour|megawattstund",question,re.I):
        trace["revised_MWh"]=round(sum(r["revised_MW"] for r in output),1)
        trace["correction_MWh"]=round(sum(r["delta_MW"] for r in output),1)
    if metric=="position":
        message="Estimated demand minus coverage. "+describe_gap(output,"open_MW")
    else:
        message=" | ".join(f"{r['hour']}:00 estimated error {r['delta_MW']:+.1f} MW, "
                           f"revised losses {r['revised_MW']:.1f} MW, historical 90% radius "
                           f"{r['error_radius_MW']:.1f} MW" for r in output)
        if "revised_MWh" in trace:
            message+=f". Total estimated losses {trace['revised_MWh']:.1f} MWh"
    trace.update(answer=message+". Review against fresh bookings. No trading or SAP write.",
                 why="The delta column is blank. Historical errors are signed continuous MW, so use regression. "
                     "Morning errors improved the pooled test over the forecast-only feature set. "
                     "That comparison cannot identify the cause of today's miss.",
                 hours=output,book="simulated SAP EDM" if metric=="position" else "unused",hold=True)
    return trace
