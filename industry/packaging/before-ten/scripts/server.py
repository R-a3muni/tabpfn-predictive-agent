"""MCP stdio for local grid tools. JSON-RPC is the only output on stdout."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lossdesk.tools import TOOLS, call, parse_message


MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18")
VERSIONS = [MODERN, *LEGACY]
PREFIX = "io.modelcontextprotocol/"
INFO = {"name": "before-ten", "version": "2.0.0"}
CAPABILITIES = {"tools": {"listChanged": False}}
MAX_LINE = 1024 * 1024
NAMES = {tool["name"] for tool in TOOLS}


def error(request_id, code, message, data=None):
    detail = dict(code=code, message=message)
    if data is not None:
        detail["data"] = data
    return dict(jsonrpc="2.0", id=request_id, error=detail)


def identity(value):
    return type(value) is dict and all(
        type(value.get(k)) is str and value[k].strip() for k in ("name", "version"))


def execute(name, args):
    try:
        data = {"result": call(name, args)}
        text = json.dumps(data, allow_nan=False)
        return dict(content=[dict(type="text", text=text)], structuredContent=data, isError=False)
    except (ValueError, RuntimeError, TypeError, KeyError, OSError, ArithmeticError, ImportError):
        # An interpreter or transport error may contain a private path or a supplied value.
        hint = {
            "review_table": "Check the numeric columns and target. Only trailing target cells may be null. No file or live options are accepted.",
            "compare_profiles": "Check the interval lengths, booked MW, units and receipt times.",
            "read_grid": "Select a date with a verified local snapshot.",
            "review_grid": "Check the quoted reference, delivery hours, booking time and MW. Use replay unless live prediction is explicitly enabled.",
        }
        return dict(content=[dict(type="text", text=hint[name])], isError=True)


class Server:
    def __init__(self):
        # Only the two handshake-based revisions use connection state.
        self.legacy = "new"

    def reply(self, request):
        if (type(request) is not dict or request.get("jsonrpc") != "2.0"
                or type(request.get("method")) is not str
                or "result" in request or "error" in request):
            return error(None, -32600, "Invalid request")
        method = request["method"]
        params = request.get("params", {})
        if "id" not in request:
            if (method == "notifications/initialized" and self.legacy == "pending"
                    and type(params) is dict and type(params.get("_meta", {})) is dict
                    and PREFIX + "protocolVersion" not in params.get("_meta", {})):
                self.legacy = "ready"
            return None

        key = request["id"]
        if type(key) not in (int, str):
            return error(None, -32600, "Invalid request ID")
        if type(params) is not dict or type(params.get("_meta", {})) is not dict:
            return error(key, -32602, "Expected object parameters")
        meta = params.get("_meta", {})
        modern = method == "server/discover" or any(
            PREFIX + k in meta for k in ("protocolVersion", "clientCapabilities", "clientInfo"))
        if modern:
            version = meta.get(PREFIX + "protocolVersion")
            client = PREFIX + "clientInfo"
            if (type(version) is not str or not version
                    or type(meta.get(PREFIX + "clientCapabilities")) is not dict
                    or (client in meta and not identity(meta[client]))):
                return error(key, -32602, "Check per-request protocol metadata")
            if version != MODERN:
                return error(key, -32022, "Unsupported protocol version",
                             dict(requested=version, supported=VERSIONS))
        elif method == "initialize":
            requested = params.get("protocolVersion")
            if (self.legacy != "new" or type(requested) is not str or not requested
                    or type(params.get("capabilities")) is not dict or not identity(params.get("clientInfo"))):
                return error(key, -32602, "Invalid or repeated initialization")
            self.legacy = "pending"
            version = requested if requested in LEGACY else LEGACY[0]
            return dict(jsonrpc="2.0", id=key, result=dict(
                protocolVersion=version, capabilities=CAPABILITIES, serverInfo=INFO))
        elif method == "ping":
            return dict(jsonrpc="2.0", id=key, result={})
        elif self.legacy != "ready":
            return error(key, -32602, "Supply request metadata or finish initialization")

        if method == "server/discover":
            result = dict(supportedVersions=VERSIONS, capabilities=CAPABILITIES)
        elif method == "tools/list":
            if "cursor" in params:
                return error(key, -32602, "No cursor was issued")
            result = dict(tools=TOOLS)
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            if type(name) is not str or name not in NAMES:
                return error(key, -32602, "Unknown tool")
            if type(args) is not dict:
                return error(key, -32602, "Expected object arguments")
            result = execute(name, args)
        else:
            return error(key, -32601, "Method not found")
        if modern:
            result.update(resultType="complete", _meta={PREFIX + "serverInfo": INFO})
        return dict(jsonrpc="2.0", id=key, result=result)


def serve(source):
    server = Server()
    while line := source.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):
                line = source.readline(MAX_LINE + 1)
            response = error(None, -32600, "Message exceeds the 1 MiB stdio limit")
        else:
            try:
                response = server.reply(parse_message(line))
            except (ValueError, RecursionError):
                response = error(None, -32700, "Parse error")
        if response is not None:
            print(json.dumps(response, allow_nan=False), flush=True)


if __name__ == "__main__":
    serve(sys.stdin.buffer)
