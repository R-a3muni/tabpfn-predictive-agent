"""A second, experimental target. Move MW across quarters at fixed hourly MWh."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import math
from . import model, table, sap, transport

WEIGHTS=(-3,-1,1,3)
COLUMNS=(*table.FEATURES,"next_ramp")
DIRECTORY=table.PROOF/"shape"


def coefficient(row):
    return round(sum(w*(a-b) for w,a,b in zip(WEIGHTS,row["actual"],row["base"],strict=True))/20,5)


def redistribute(tilt):
    t=Decimal(str(tilt)).quantize(sap.TICK,rounding=ROUND_HALF_UP)
    return [float(w*t) for w in WEIGHTS]


def features(rows):
    return [{**{k:r[k] for k in table.FEATURES},
             "next_ramp":(r if r["hour"]==23 else rows[i+1])["ramp"]} for i,r in enumerate(rows)]


def inputs(data,window):
    train,test=model.split(data,window)
    model.check(train,test,table.FEATURES)
    pins=json.loads((table.PROOF/"inputs.json").read_text(encoding="utf-8"))
    if table.digest(model.encode(train,table.FEATURES))!=pins["xFalse"]:
        raise ValueError("Unreviewed training features")
    model.check_queries(pins, test, window)
    x=model.encode(features(train),COLUMNS)
    y=model.encode([dict(tilt=coefficient(r)) for r in train],["tilt"])
    q=model.encode(features(test),COLUMNS)
    ident=dict(model="v4_default",task="regression",target="tilt",columns=list(COLUMNS),
               training=len(train),queries=len(test),x=table.digest(x),y=table.digest(y),query=table.digest(q),
               keys=table.digest(model.encode(test,["day","hour"])))
    return ident,(x,y,q)


def run(data,window,live=False):
    ident,blobs=inputs(data,window)
    pins=json.loads((DIRECTORY/"train.json").read_text(encoding="utf-8"))
    if {k:ident[k] for k in ("x","y")}!=pins:
        raise ValueError("Unreviewed training labels")
    if live:
        values,meta,quote=transport.regress(*blobs,ident["training"],len(COLUMNS),ident["queries"])
        receipt=dict(inputs=ident,metadata=meta,quoted_tokens=quote,
                     completed=datetime.now(timezone.utc).isoformat(),tilt=values)
    else:
        receipt=json.loads((DIRECTORY/(window+".json")).read_text(encoding="utf-8"))
    if (receipt["inputs"]!=ident or receipt["metadata"]["billing_model_version"]!="v4"
        or len(receipt["tilt"])!=ident["queries"] or not all(math.isfinite(v) for v in receipt["tilt"])):
        raise ValueError("Invalid shape receipt")
    return receipt


def profile(day,live=False):
    if live:
        record=run(table.forecast_data(day),day,live=True)
    else:
        path=DIRECTORY/(day+".json")
        if not path.is_file():
            raise ValueError("No recorded shape for this day. Request --live with public inputs.")
        record=json.loads(path.read_text(encoding="utf-8"))
        keys=[dict(day=day,hour=h) for h in range(12,24)]
        ident=record["inputs"]
        if (ident["keys"]!=table.digest(model.encode(keys,["day","hour"])) or
                ident["target"]!="tilt" or ident["columns"]!=list(COLUMNS) or
                record["metadata"]["billing_model_version"]!="v4" or len(record["tilt"])!=12
                or not all(math.isfinite(v) for v in record["tilt"])):
            raise ValueError("Shape receipt mismatch")
    return record,[redistribute(v) for v in record["tilt"]]


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--collect",action="store_true",help="four live fits for the published study")
    args=cli.parse_args()
    if args.collect:
        rows=table.rows()
        for period in ("2025","2026","2026-12-22","2026-06-14"):
            out=table.WORK/("tilt-"+period+".json")
            if out.exists():
                raise ValueError("Choose a fresh workspace for a new collection.")
            receipt=run(rows,period,live=True)
            with out.open("x",encoding="utf-8") as stream:
                json.dump(receipt,stream,allow_nan=False)
            print(out.name,receipt["metadata"],flush=True)
    else:
        for day in ("2026-12-22","2026-06-14"):
            print(day,profile(day)[1])
