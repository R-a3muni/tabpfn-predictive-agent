"""The host parses intent. Only the local calculator can permit a model request."""
from datetime import datetime, timedelta
import json
import math
import os
from . import desk, planner, reference


def parse_message(raw):
    """Use the same strict JSON rules for hook events and stdio requests."""
    def reject(_):
        raise ValueError("Invalid JSON number")

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            reject(value)
        return number

    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("Duplicate JSON member")
        return value

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject,
                      parse_float=finite)


def enum(*names):
    return {"type":"string","enum":list(names)}


def tool(name,description,props,required):
    return dict(name=name,description=description,
                inputSchema=dict(type="object",properties=props,additionalProperties=False,required=required),
                outputSchema=dict(type="object",properties={"result":{"type":"object"}},required=["result"]),
                annotations=dict(readOnlyHint=True,destructiveHint=False,openWorldHint=name=="review_grid"))


STRING={"type":"string","minLength":1,"maxLength":500}
DATE=enum(*desk.DAYS)
BASIS=enum("original","updated")
EVIDENCE=enum("verified","unknown","denied","conflict")
MW={"type":"number","minimum":0,"maximum":10000}
VERSION_FIELDS=dict(update_MW=MW,update_at=STRING,received_at=STRING,revision_evidence=EVIDENCE)
VERSIONS=dict(type="array",minItems=1,maxItems=100,items=dict(
    type="object",properties=VERSION_FIELDS,required=list(VERSION_FIELDS),additionalProperties=False))
CURVE=dict(type="array",items={"type":"number"},minItems=1,maxItems=100)
COLUMN=dict(type="string",pattern=r"^[A-Za-z][A-Za-z0-9_]{0,62}$",maxLength=63)
ROWS=dict(type="array",minItems=5,maxItems=1000,items=dict(
    type="object",minProperties=2,maxProperties=102,propertyNames=COLUMN,
    additionalProperties={"type":["number","null"]}))
METRICS=("base","known","last","tail","latest","booked","plan_gap","book_minus_plan","delta","position","tilt")
TOOLS=[
    tool("read_grid","Read a 09:45 public desk snapshot and the routing rules. No model.",
         {"day":DATE},["day"]),
    tool("review_grid","Read a fact or estimate a missing delta or tilt. Use only a simulated book.",
         dict(question=STRING,day=DATE,hours=dict(type="array",items=dict(type="integer",minimum=12,maximum=23),
              uniqueItems=True,maxItems=12),metric=enum(*METRICS),basis=BASIS,at=STRING,book_as_of=STRING,
              basis_quote=dict(type="string",minLength=1,maxLength=160,
                  description="For a gap copy a short exact reference phrase from the question. Otherwise ask."),
              **VERSION_FIELDS,versions=VERSIONS,
              revision_request=enum("fact","estimate"),
              booked_MW={"type":"number","minimum":0,"maximum":10000},live={"type":"boolean"}),
         ["day","question","metric","hours","at"]),
    tool("compare_profiles","Match known interval-average MW by absolute timestamp. Use public or simulated data only.",
         dict(asset=STRING,start=STRING,minutes=dict(type="integer",enum=[15,30,60]),
              basis=BASIS,at=STRING,unit=enum("average_MW"),book=CURVE,original=CURVE,
              book_at=STRING,original_at=STRING,updated=CURVE,updated_at=STRING,received_at=STRING,revision_evidence=EVIDENCE,
              max_age_minutes={"type":"integer","minimum":0,"maximum":1440}),
         ["asset","start","minutes","basis","at","unit","book","original",
          "book_at","original_at","max_age_minutes"]),
    tool("review_table","Validate public or synthetic numeric rows locally. Use null for unknown target "
         "values at the end. No paths, model calls or live predictions.",
         dict(rows=ROWS,target=COLUMN),["rows","target"])
]


def project(name,args):
    """Keep the original calculation independent of any optional revisions."""
    if type(args) is not dict:
        raise ValueError("Expected tool arguments")
    if name=="compare_profiles" and args.get("basis")=="original":
        return {k:v for k,v in args.items() if k not in ("updated","updated_at","received_at","revision_evidence")}
    if name!="review_grid":
        return args
    if args.get("basis")=="original" and args.get("metric") in ("plan_gap","book_minus_plan"):
        return {k:v for k,v in args.items() if k not in VERSION_FIELDS and k not in ("versions","revision_request")}
    if "versions" not in args:
        return args
    day,hours,versions=args.get("day"),args.get("hours"),args["versions"]
    if (day not in desk.DAYS or type(hours) is not list or len(hours)!=1 or type(hours[0]) is not int
            or hours[0] not in range(12,24) or type(versions) is not list or not 1<=len(versions)<=100
            or VERSION_FIELDS.keys() & args.keys() or "at" not in args or args.get("metric")!="position"):
        raise ValueError("Choose one delivery hour and one revision format")
    now=desk.review_time(day,args["at"])
    w=reference.Window("DE / grid losses",now.replace(hour=hours[0],minute=0),15,4)
    history=[]
    for row in versions:
        if type(row) is not dict or row.keys()!=VERSION_FIELDS.keys():
            raise ValueError("Incomplete version metadata")
        val=row["update_MW"]
        if type(val) not in (int,float) or not 0<=val<=10000:
            raise ValueError("Invalid simulated revision")
        snapshot=reference.Snapshot(w,desk.review_time(day,row["update_at"]),(val,)*4,"simulated update_MW")
        history.append(reference.Revision(snapshot,desk.review_time(day,row["received_at"]),row["revision_evidence"]))
    chosen=reference.select_revision(w,now,tuple(history))
    # When all versions are pending, only pass timing evidence to the router.
    selected=versions[history.index(chosen)] if chosen else {k:v for k,v in versions[0].items() if k!="update_MW"}
    return {k:v for k,v in args.items() if k!="versions"} | selected


def _revision_rows(args):
    # Keep the text check separate from selecting the latest visible revision.
    if args.get("metric")=="position" and "revision_request" in args:
        return args.get("versions",(args,))
    return ()


def validate(name,args):
    return _validate(name,project(name,args),args)


def _validate(name,args,original):
    spec=next((v["inputSchema"] for v in TOOLS if v["name"]==name),None)
    if not spec or type(args) is not dict or set(args)-spec["properties"].keys() or set(spec["required"])-args.keys():
        raise ValueError("Check tool name and fields")
    for k,v in args.items():
        field=spec["properties"][k]
        if "enum" in field and v not in field["enum"]:
            raise ValueError("Check "+k)
        if field["type"]=="string" and (type(v) is not str or not v.strip()
                or len(v)>field.get("maxLength",500)):
            raise ValueError("Invalid text")
        if field["type"]=="boolean" and type(v) is not bool:
            raise ValueError("Expected boolean")
        if field["type"]=="number" and (type(v) not in (int,float) or not 0<=v<=10000):
            raise ValueError("Invalid simulated coverage")
        if field["type"]=="integer" and (type(v) is not int or not 0<=v<=1440):
            raise ValueError("Invalid time interval")
        if field["type"]=="array" and (type(v) is not list or not
                field.get("minItems",0)<=len(v)<=field.get("maxItems",100)):
            raise ValueError("Invalid interval array")
        if field is CURVE and any(type(x) not in (int,float) or not math.isfinite(x) for x in v):
            raise ValueError("Expected finite average MW")
    if name=="review_table":
        from . import portable
        # Keep the numeric, ordering and leakage checks identical to the CLI.
        checked=portable.review(args["rows"],args["target"])
        result={key:checked[key] for key in
                ("training","queries","columns","target","digest","ordered","tabpfn_calls")}
        if result["tabpfn_calls"]!=0:
            raise RuntimeError("Only offline review is available")
        result["next_step"]="Check the same table locally with python -B -m lossdesk.portable check path.csv --target COLUMN. Prediction requires separate local approval."
        return result
    if name!="review_grid":
        return
    metric=args["metric"]
    desk.check_day(args["question"],args["day"],args["at"],args.get("book_as_of"))
    live=args.get("live",False)
    forecast=metric in ("position","delta","tilt")
    if live and (not forecast or os.environ.get("BEFORE_TEN_LIVE")!="1"):
        raise ValueError("Live prediction disabled or unnecessary")
    plan=dict(route="forecast" if forecast else "fact",metric=metric,
              task="regression" if forecast else "none",hours=args["hours"])
    if "basis_quote" in args:
        plan["basis_quote"]=args["basis_quote"]
    plan=planner.check(plan,args["question"],booked_mw=args.get("booked_MW"),
                       revision_fact=args.get("revision_request")=="fact",revision_rows=_revision_rows(original))
    if plan["metric"]!=metric:
        raise ValueError("Clarify the reference and quote its wording from the question")
    day=args["day"]
    now=desk.review_time(day,args["at"])
    if not desk.review_time(day,"09:45")<=now<desk.review_time(day,"10:00"):
        raise ValueError("Outside simulated review time")
    if metric in ("last","tail","latest","known"):
        desk.check_observation_time(args["question"],metric,desk.read(day)[0],args["at"])
    if metric in ("position","plan_gap","book_minus_plan","booked"):
        if not {"booked_MW","book_as_of"}<=args.keys() or not args["hours"]:
            raise ValueError("Need explicit coverage, book time and delivery hours")
        stamp=desk.review_time(day,args["book_as_of"])
        if stamp<desk.review_time(day,"09:45") or not 0<=(now-stamp).total_seconds()<=120:
            raise ValueError("Stale or future book")
    elif "booked_MW" in args or "book_as_of" in args:
        raise ValueError("Remove irrelevant coverage")
    expected={"plan_gap":"original","book_minus_plan":"original","position":"updated"}.get(metric)
    if expected!=args.get("basis"):
        raise ValueError("Missing or incompatible comparison basis")
    if (VERSION_FIELDS.keys() | {"revision_request"}) & args.keys():
        if metric!="position" or len(args["hours"])!=1 or "revision_request" not in args:
            raise ValueError("A supplied flat revision must identify one matching delivery hour")
        status=revision_route(args)
        if status=="clarify":
            if "received_at" not in args:
                raise ValueError("Verify revision times. When did the revised forecast reach the buyer?")
            if "update_at" not in args or args["received_at"] < args["update_at"]:
                raise ValueError("Verify revision times. Confirm when the revision was issued and received.")
            if args.get("revision_evidence") != "verified":
                raise ValueError("Confirm the source and receipt of this revision before using it.")
            raise ValueError("The revision was unavailable at the cutoff. No estimate was requested.")
        if status=="fact" and "update_MW" not in args:
            raise ValueError("How many MW did the verified revision specify?")
        if status=="fact" and live:
            raise ValueError("The revision is available. Use the known value without a live prediction.")
    return plan


def revision_route(args):
    day=args["day"]
    def stamp(k):
        return desk.review_time(day,args[k]) if k in args else None
    return reference.information_route(at=stamp("at"),published=stamp("update_at"),
        received=stamp("received_at"),target_start=stamp("at").replace(hour=args["hours"][0],minute=0),
        request=args["revision_request"],eligible=day in desk.DAYS,
        conflict=args.get("revision_evidence")!="verified")


def call(name,args):
    original=args
    args=project(name,args)
    plan=_validate(name,args,original)
    if name=="review_table":
        return plan
    if name=="read_grid":
        return dict(rows=desk.read(args["day"]),routing=planner.RULES,tabpfn_calls=0)
    if name=="review_grid":
        if "update_MW" in args and revision_route(args)=="fact":
            hour=args["hours"][0]
            day=args["day"]
            now=desk.review_time(day,args["at"])
            w=reference.Window("DE / grid losses",now.replace(hour=hour,minute=0),15,4)
            published=float(desk.read(day)[hour-12]["base"])
            original=reference.Snapshot(w,desk.review_time(day,"15:30")-timedelta(days=1),
                                        (published,)*4,"Grid operator day-ahead plan, bundled cases")
            def snapshot(key,clock):
                return reference.Snapshot(w,desk.review_time(day,args[clock]),(args[key],)*4,"simulated "+key)
            result=reference.resolve(w,now,original,snapshot("booked_MW","book_as_of"),basis="updated",
                updated=snapshot("update_MW","update_at"),max_age=timedelta(minutes=2))
            return dict(result,received_at=desk.review_time(day,args["received_at"]).isoformat(),
                        source="known simulated update",route="fact",tabpfn_calls=0,hold=True)
        return desk.answer(args["question"],args["day"],host=plan,at=args["at"],
                           as_of=args.get("book_as_of"),booked=args.get("booked_MW"),live=args.get("live",False),
                           revision_rows=_revision_rows(original))
    if name=="compare_profiles":
        if not (("updated" in args)==("updated_at" in args)==("received_at" in args)):
            raise ValueError("Provide the complete dated revision")
        def instant(k):
            return datetime.fromisoformat(args[k])
        w=reference.Window(args["asset"],instant("start"),args["minutes"],len(args["book"]))
        if "updated" in args and reference.information_route(
                at=instant("at"),published=instant("updated_at"),received=instant("received_at"),
                request="fact",target_start=w.start,eligible=False,
                conflict=args.get("revision_evidence")!="verified")!="fact":
            raise ValueError("Revision not verifiably available to the recipient")
        def snapshot(k):
            return reference.Snapshot(w,instant(k+"_at"),tuple(args[k]),"caller-supplied "+k)
        result=reference.resolve(w,instant("at"),snapshot("original"),snapshot("book"),
                                 basis=args["basis"],updated=snapshot("updated") if "updated" in args else None,
                                 max_age=timedelta(minutes=args["max_age_minutes"]))
        return dict(result,received_at=args.get("received_at"),tabpfn_calls=0)
    raise ValueError("Unknown tool")
