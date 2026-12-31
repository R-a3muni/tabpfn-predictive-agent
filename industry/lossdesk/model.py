"""One regression tool for the public power loss reconstruction."""
import argparse
import csv
import io
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from . import table, transport
from .table import PROOF, WORK, FEATURES, BASIC, TARGET, digest


def encode(rows, names):
    f = io.StringIO()
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(names)
    writer.writerows([r[k] for k in names] for r in rows)
    return f.getvalue().encode("ascii")


def split(data, window):
    train = [r for r in data if r["day"] < "2025"]
    test = [r for r in data if r["day"].startswith(window)]
    return train, [{k:v for k,v in r.items() if k not in ("actual",TARGET)} for r in test]


def check(train, test, names):
    if names not in (FEATURES,BASIC) or not 1<=len(names)<=100:
        raise ValueError("Unreviewed columns")
    if not (24<=len(train)<=100_000 and 12<=len(test)<=5000):
        raise ValueError("Invalid row count for this tool")
    if len({r[TARGET] for r in train})<100:
        raise ValueError("Need continuous, observed correction labels")
    for is_train, rows in ((True,train),(False,test)):
        if len(rows)%12:
            raise ValueError("Incomplete day")
        previous=""
        for index,r in enumerate(rows):
            day=r["day"]
            if ((day < "2025") != is_train or r["hour"]!=12+index%12
                    or (index%12==0 and day<=previous) or (index%12 and day!=previous)):
                raise ValueError("Invalid chronological split or duplicate hour")
            previous=day
            if (r["latest"]>="09:45" or r["last_start"]>"09:15" or r["known"]<32
                    or (not is_train and (TARGET in r or "actual" in r))):
                raise ValueError("Unknown observation time or exposed outcome")
            for key in (*names,TARGET) if is_train else names:
                if type(r[key]) not in (int,float) or not math.isfinite(r[key]):
                    raise ValueError("Need finite numeric inputs")


def inputs(data, window, omit=False):
    names=BASIC if omit else FEATURES
    train, test=split(data,window)
    check(train,test,names)
    x,y,q=encode(train,names),encode(train,[TARGET]),encode(test,names)
    ident=dict(model="v4_default",task="regression",target=TARGET,columns=list(names),
               training=len(train),queries=len(test),x=digest(x),y=digest(y),query=digest(q),
               keys=digest(encode(test,["day","hour"])))
    return ident,(x,y,q)


def name(window,omit=False):
    return window+("-profile" if omit else "-full")+".json"


def check_queries(pins, test, window):
    observed = {"query": digest(encode(test, FEATURES)),
                "keys": digest(encode(test, ("day", "hour")))}
    if pins["windows"].get(window) != observed:
        raise ValueError("Query differs from reviewed public inputs")


def run(data,window,omit=False,*,live=False,folder=PROOF):
    ident,blobs=inputs(data,window,omit)
    if live:
        expected=json.loads((PROOF/"inputs.json").read_text(encoding="utf-8"))
        if expected["x"+str(omit)]!=ident["x"] or expected["y"]!=ident["y"]:
            raise ValueError("Training vintage differs from reviewed data")
        check_queries(expected, split(data, window)[1], window)
        started=time.monotonic()
        result,meta,quote=transport.regress(*blobs,ident["training"],len(ident["columns"]),ident["queries"])
        receipt=dict(inputs=ident,metadata=meta,quoted_tokens=quote,seconds=round(time.monotonic()-started,3),
                     completed=datetime.now(timezone.utc).isoformat(),correction=result)
    else:
        receipt=json.loads((folder/name(window,omit)).read_text(encoding="utf-8"))
        if receipt["inputs"]!=ident or receipt["metadata"].get("billing_model_version")!="v4":
            raise ValueError("Archived model or table mismatch")
    output=receipt["correction"]
    if len(output)!=ident["queries"] or not all(math.isfinite(v) for v in output):
        raise ValueError("Invalid regression reply")
    return receipt


def collect(folder):
    data=table.rows()
    folder.mkdir(exist_ok=False,parents=True)
    for window in ("2025","2026"):
        for omit in (False,True):
            receipt=run(data,window,omit,live=True)
            out=folder/name(window,omit)
            out.write_text(json.dumps(receipt,allow_nan=False)+"\n",encoding="utf-8")
            print(out.name,receipt["metadata"],receipt["seconds"],receipt["quoted_tokens"],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--collect",type=Path,required=True)
    collect(parser.parse_args().collect)
