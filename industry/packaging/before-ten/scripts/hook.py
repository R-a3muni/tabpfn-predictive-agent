"""Block invalid grid reviews and offline table requests. Never grant permission."""
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from lossdesk.tools import parse_message, validate


def check():
    data=sys.stdin.buffer.read(1048577)
    if len(data)>1048576:
        raise ValueError("Oversize event")
    event=parse_message(data)
    if event.get("hook_event_name")!="PreToolUse":
        return
    for prefix in ("mcp__before-ten__", "mcp__plugin_before-ten_before-ten__"):
        for name in ("review_grid", "review_table"):
            if event.get("tool_name")==prefix+name:
                validate(name,event["tool_input"])
                return


if __name__=="__main__":
    try:
        check()
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,RuntimeError,ImportError,OSError):
        print(json.dumps(dict(hookSpecificOutput=dict(hookEventName="PreToolUse",permissionDecision="deny",
                  permissionDecisionReason="Check grid inputs or provide only numeric rows and a target for local table review."))))
