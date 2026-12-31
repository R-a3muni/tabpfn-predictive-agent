"""Run a recorded walkthrough, ask Gemini or pass a plan from another LLM."""
import argparse
import csv
import json
import sys
from . import desk, planner, sap, table, tools
from pathlib import Path


def receipt_demo():
    print("\nWHEN DID THE BUYER RECEIVE THE REVISION?  /  simulation, 22 Dec 2026")
    print("16:00-17:00. Booked 228 MW. Revised estimate 205 MW issued at 09:42. Cutoff 09:45.")
    request = dict(day="2026-12-22", at="09:45", hours=[16], booked_MW=228, book_as_of="09:45",
                   question="What is open against the updated estimate at 16:00?",
                   metric="position", basis="updated", basis_quote="updated estimate",
                   update_at="09:42", update_MW=205, revision_evidence="verified", revision_request="estimate")
    for received in ("09:43", "09:46", None):
        payload = dict(request, received_at=received) if received else request
        try:
            result = tools.call("review_grid", payload)
        except ValueError as exc:
            if received or "When did the revised forecast reach the buyer?" not in str(exc):
                raise
            print("Unknown | STOP |", exc)
            continue
        energy = result["net_MWh"] if "net_MWh" in result else result["net_open_MWh"]
        print(f"{received} | {result['source']} | {energy:+.1f} MWh | {result['tabpfn_calls']} new calls")


def demo():
    if not desk.DESK.is_file():
        raise ValueError("Build the private table with python -B prepare.py work/2026.csv first.")
    cases=json.loads((table.PROOF/"plans.json").read_text(encoding="utf-8"))
    print("BEFORE TEN  /  22 DEC 2026  /  09:45 LOCAL  /  OFFLINE REPLAY")
    for item in cases[:2]:
        reply=desk.answer(item["question"],host=item["plan"])
        print("\n"+item["question"])
        print(reply["plan"]["route"].upper(), "|",reply["source"],"|",reply["answer"])
    print("\nONE BOOK  /  228 MW for 16:00-17:00  /  supplied host plans  /  offline")
    for question,route,metric,quote in (
        ("Open against the published plan at 16:00?","fact","plan_gap","published plan"),
        ("Open against the updated estimate at 16:00?","forecast","position","updated estimate"),
        ("How much is open at 16:00?","clarify","none",None)):
        plan=dict(route=route,metric=metric,task="regression" if route=="forecast" else "none",
                  hours=[16] if quote else [])
        if quote:
            plan["basis_quote"]=quote
        reply=desk.answer(question,host=plan,booked=228,as_of="09:45")
        print(question)
        print(reply["plan"]["route"].upper(),"|",reply["source"],"|",reply["answer"])
        print("New TabPFN requests:",reply["tabpfn_calls"])
    p=dict(route="forecast",metric="position",task="regression",hours=[16],basis_quote="revised demand")
    print("\nSAP EDM SIMULATION  /  change the book, keep the same forecast")
    case = desk.read(desk.DAYS[0])
    curve = desk.profile(case,desk.forecast(desk.DAYS[0],False)["correction"])
    for v in (float(case[4]["base"]),228,curve[16],300):
        row=desk.answer("How much remains open at 16:00 against revised demand?",host=p,booked=v)["hours"][0]
        print(f"{v:5.1f} MW covered   {row['open_MW']:+6.1f} MW open   "
              f"{row['quarter_MWh']:+7.3f} MWh in first quarter   "
              + ("band includes zero" if row["direction_uncertain"] else "review"))
    book=curve.copy()
    shift = min(10, curve[16])
    book[16:20]=[round(curve[16]+i*shift,1) for i in (-1,1,-1,1)]
    changed=sap.exchange(desk.DAYS[0],curve,book)
    print(f"Same {curve[16]:.1f} MWh in a different order:",changed["proposal"][16:20],"MW")
    print(f"Net {changed['exposure']['net_MWh']} MWh, gross {changed['exposure']['gross_MWh']} MWh.")
    print("No orders. No SAP connection.")
    example={"question":"Keep the 16:00 hourly MWh fixed. What shift across the four quarters do you predict?",
             "plan":dict(route="forecast", metric="tilt", task="regression", hours=[16])}
    experiment=desk.answer(example["question"],host=example["plan"])
    print("\nEXPERIMENT  /  recorded TabPFN-4, same MWh")
    print(example["question"])
    print("Different target: tilt. Shifts in MW:",experiment["hours"][0]["shift_MW"])
    receipt_demo()
    print("\nSECOND DAY  /  14 JUN 2026")
    p=dict(route="forecast",task="regression",metric="delta",hours=[14,19])
    june=desk.answer("Compare 14:00 and 19:00",desk.DAYS[1],host=p)
    print(" | ".join(f"{h['hour']}:00  {h['delta_MW']:+.1f} MW" for h in june["hours"]))
    changes=[h["delta_MW"] for h in june["hours"]]
    print(f"If both hours were covered at day-ahead: {sum(changes):+.1f} MWh net, "
          f"{sum(map(abs,changes)):.1f} MWh of gross exposure across the two hours.")
    print("01 APR 2026  /  retrospective cancellation scenario")
    print(desk.answer("Estimate the miss",desk.DAYS[2],host=p,cancelled=True)["answer"])
    print("\nREVEAL  /  later observations, kept outside the planner")
    with (table.ROOT/"data"/"reveal.csv").open(encoding="utf-8-sig") as file:
        lookup={(r["day"],int(r["hour"])):float(r["observed_delta"]) for r in csv.DictReader(file)}
    for d,h in ((desk.DAYS[0],16),(desk.DAYS[1],14),(desk.DAYS[1],19)):
        print(f"{d}  {h}:00  {lookup[d,h]:+.1f} MW observed miss")
    print("Original annual study | The paired 95% interval included zero.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_subparsers(dest="mode",required=True)
    for name in ("schema","demo","ask","tool","rebase"):
        cmd=modes.add_parser(name)
        if name in ("ask","tool","rebase"):
            cmd.add_argument("--table",default=desk.DESK)
            cmd.add_argument("--day",default=desk.DAYS[0],help="YYYY-MM-DD in the selected table")
            cmd.add_argument("--booked",type=float,help="simulate flat absolute coverage in MW")
            cmd.add_argument("--at",default="09:45")
        if name=="rebase":
            cmd.add_argument("--as-of",required=True,help="book snapshot time, local HH:MM")
            cmd.add_argument("--response",type=Path,help="local simulated GET result as JSON")
        if name in ("ask","tool"):
            cmd.add_argument("--as-of",help="simulated book time, German local HH:MM, assumed only in the 09:45 offline example")
            cmd.add_argument("question")
            cmd.add_argument("--cancelled",action="store_true")
            cmd.add_argument("--live",action="store_true",help="use real TabPFN for a prediction")
            if name=="tool":
                cmd.add_argument("--plan",required=True,help="JSON plan selected by your LLM")
    args=parser.parse_args()
    if args.mode=="schema":
        print(planner.RULES)
        print("Dates:",*desk.DAYS,"\nColumns:",*desk.read(desk.DAYS[0])[0])
    elif args.mode=="demo":
        demo()
    elif args.mode=="rebase":
        result=json.loads(args.response.read_text(encoding="utf-8-sig")) if args.response else None
        packet=desk.rebase(args.day,args.table,args.at,args.as_of,args.booked,result)
        print(json.dumps(packet,allow_nan=False,indent=2))
    else:
        host=json.loads(args.plan) if args.mode=="tool" else None
        if args.mode=="tool" and not isinstance(host,dict):
            raise ValueError("A host plan must be an object")
        reply=desk.answer(args.question,args.day,path=args.table,host=host,booked=args.booked,
                          at=args.at,as_of=args.as_of,live=args.live,cancelled=args.cancelled)
        print(json.dumps(reply,allow_nan=False,indent=2))


if __name__=="__main__":
    try:
        main()
    except (ValueError,RuntimeError,TimeoutError) as exc:
        sys.exit(f"Review stopped. {exc}")
    except (OSError,KeyError,IndexError,TypeError):
        sys.exit("Review stopped. Check local files, planner output and service availability.")
