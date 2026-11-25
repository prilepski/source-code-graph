"""A minimal MCP server over stdio: newline-delimited JSON-RPC 2.0 (Model Context Protocol), read-only.

Why not the official Python SDK: see the decision log in the design doc (a large dependency tree for a read-only stdio server, and a fast-moving
API). The subset implemented is everything a client needs for tools, resources and prompts: initialize, ping, tools/list, tools/call,
resources/list, resources/read, resources/templates/list, prompts/list, prompts/get. Anything else is answered with "method not found".

stdout carries protocol messages only; diagnostics go to stderr. The server never writes a file.
"""
from __future__ import annotations

import json
import sys
import traceback
from typing import Any, BinaryIO

from .. import __version__
from ..query import QueryEngine
from ..query.engine import ID_RULES
from ..query.errors import DatabaseError, QueryError
from ..query.redact import redact_text
from .tools import BY_NAME, TOOLS, validate_args

SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "legacy-graph"
INSTRUCTIONS = (
    "A read-only graph of a legacy Microsoft-stack code base: SQL objects, .NET code, iBATIS statements and project structure, linked by "
    "calls, reads, writes and mappings. Start with get_schema or graph_stats when unsure. Names are resolved to canonical ids; an ambiguous name "
    "returns candidates, so pass the id you mean. Every edge in a result has file, line, snippet (when stored), producer, evidence class and confidence: "
    "cite them. Results hide low-confidence edges (below 0.8), LLM-derived links and vendor code by default; `filters` states what was applied and "
    "`query_notes` explains empty or truncated results. An empty result means 'not found in the graph under these filters', not 'does not exist'.")

# JSON-RPC error codes
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603

RESOURCES = (
    {"uri": "graph://schema", "name": "schema", "title": "Graph schema", "mimeType": "application/json",
     "description": "Labels, relationship types, evidence classes, origins, id rules and SQL views (same as the get_schema tool)."},
    {"uri": "graph://id-rules", "name": "id-rules", "title": "Canonical id rules", "mimeType": "application/json",
     "description": "How canonical node ids are formed, with examples."},
)
PROMPTS = {
    "impact_analysis": {
        "description": "Assess the impact of changing a table, column, procedure, type or method, with cited evidence.",
        "arguments": [{"name": "node", "description": "Canonical id or name of what will change", "required": True}],
        "text": ("Assess the impact of changing {node}.\n1. resolve_name for {node}; if ambiguous, ask which candidate is meant.\n"
                 "2. impact_of on it (depth 3). Report the counts in by_solution and list the impacted nodes with depth.\n"
                 "3. For a table or column also run table_usage, to name the readers and writers and the chains up to the code that triggers them.\n"
                 "4. Cite every claim with file:line from the edges. State the filters applied (query_notes, filters). If a result is truncated or "
                 "an empty result could be caused by the confidence threshold, say so and offer to repeat with min_confidence 0.5.\n"
                 "5. Never present a missing edge as proof that nothing depends on it.")},
    "trace_request": {
        "description": "Trace how a piece of application code reaches the database (or the reverse), with cited evidence.",
        "arguments": [{"name": "from", "description": "Start node (id or name), for example a controller method", "required": True},
                      {"name": "to", "description": "End node (id or name), for example a table", "required": True}],
        "text": ("Trace how {from} reaches {to}.\n1. resolve_name for both; ask if ambiguous.\n2. trace_path from {from} to {to}; if there is none, retry with "
                 "direction 'any', a larger max_depth, rels ['*'] and a lower min_confidence, and say which retry found it.\n"
                 "3. For each step quote the edge's file:line and snippet, and its evidence class and confidence.\n"
                 "4. If nothing is found, use callees_of on {from} and callers_of on {to} to show where the chain stops, and read the unresolved "
                 "references with get_node.")},
}


class Server:
    def __init__(self, engine: QueryEngine):
        self.engine = engine
        self.protocol = SUPPORTED_PROTOCOLS[0]

    # ------------------------------------------------------------------------------------------------------ dispatch
    def handle(self, msg: Any) -> dict | None:
        """One JSON-RPC message in, one response out (None for a notification)."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return self._error(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "not a JSON-RPC 2.0 request")
        method, params, has_id = msg["method"], msg.get("params"), "id" in msg
        rid = msg.get("id")
        if params is not None and not isinstance(params, dict):
            return self._error(rid, INVALID_PARAMS, "params must be an object") if has_id else None
        params = params or {}
        if not has_id:                                          # notification: never answered
            return None
        try:
            fn = {"initialize": self._initialize, "ping": lambda p: {}, "tools/list": self._tools_list, "tools/call": self._tools_call,
                  "resources/list": lambda p: {"resources": list(RESOURCES)}, "resources/read": self._resources_read,
                  "resources/templates/list": lambda p: {"resourceTemplates": []}, "prompts/list": self._prompts_list,
                  "prompts/get": self._prompts_get}.get(method)
            if fn is None:
                return self._error(rid, METHOD_NOT_FOUND, f"method not found: {method}")
            return {"jsonrpc": "2.0", "id": rid, "result": fn(params)}
        except _ParamError as e:
            return self._error(rid, INVALID_PARAMS, str(e))
        except Exception:                                       # pragma: no cover - defensive: never kill the server, never leak details
            print("internal error handling " + method + ":\n" + traceback.format_exc(), file=sys.stderr)
            return self._error(rid, INTERNAL_ERROR, "internal error")

    @staticmethod
    def _error(rid, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}

    # ------------------------------------------------------------------------------------------------------ methods
    def _initialize(self, p: dict) -> dict:
        asked = p.get("protocolVersion")
        self.protocol = asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return {"protocolVersion": self.protocol,
                "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False, "subscribe": False}, "prompts": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "title": "Legacy code graph", "version": __version__}, "instructions": INSTRUCTIONS}

    def _tools_list(self, p: dict) -> dict:
        return {"tools": [t.describe() for t in TOOLS]}

    def _tools_call(self, p: dict) -> dict:
        name = p.get("name")
        tool = BY_NAME.get(name) if isinstance(name, str) else None
        if tool is None:
            raise _ParamError(f"unknown tool {name!r}")
        try:
            args = validate_args(tool, p.get("arguments"))
            result = tool.call(self.engine, args)
            return self._tool_result(result, False)
        except QueryError as e:
            return self._tool_result({"status": "error", "message": redact_text(str(e))}, True)
        except DatabaseError as e:
            return self._tool_result({"status": "error", "message": redact_text(str(e))}, True)
        except Exception as e:
            print(f"tool {name} failed:\n{traceback.format_exc()}", file=sys.stderr)
            return self._tool_result({"status": "error", "message": f"internal error ({type(e).__name__}); see the server's stderr"}, True)

    @staticmethod
    def _tool_result(obj: dict, is_error: bool) -> dict:
        return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False, separators=(",", ":"))}], "structuredContent": obj, "isError": is_error}

    def _resources_read(self, p: dict) -> dict:
        uri = p.get("uri")
        if uri == "graph://schema":
            body = self.engine.get_schema()
        elif uri == "graph://id-rules":
            body = ID_RULES
        else:
            raise _ParamError(f"unknown resource {uri!r}")
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(body, ensure_ascii=False, indent=1)}]}

    def _prompts_list(self, p: dict) -> dict:
        return {"prompts": [{"name": n, "description": v["description"], "arguments": v["arguments"]} for n, v in PROMPTS.items()]}

    def _prompts_get(self, p: dict) -> dict:
        spec = PROMPTS.get(p.get("name"))
        if spec is None:
            raise _ParamError(f"unknown prompt {p.get('name')!r}")
        args = p.get("arguments") or {}
        missing = [a["name"] for a in spec["arguments"] if a.get("required") and not args.get(a["name"])]
        if missing:
            raise _ParamError(f"missing argument(s) {missing}")
        text = spec["text"]
        for a in spec["arguments"]:
            text = text.replace("{" + a["name"] + "}", str(args.get(a["name"], "")))
        return {"description": spec["description"], "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}

    # ------------------------------------------------------------------------------------------------------ transport
    def serve(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        """Read one JSON message per line until end of input. Blank lines are ignored."""
        for raw in iter(stdin.readline, b""):
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._send(stdout, self._error(None, PARSE_ERROR, "parse error"))
                continue
            for m in (msg if isinstance(msg, list) else [msg]):        # batches are accepted although the current spec dropped them
                out = self.handle(m)
                if out is not None:
                    self._send(stdout, out)

    @staticmethod
    def _send(stdout: BinaryIO, msg: dict) -> None:
        stdout.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
        stdout.flush()


class _ParamError(Exception):
    pass


def serve_stdio(engine: QueryEngine) -> None:
    Server(engine).serve(sys.stdin.buffer, sys.stdout.buffer)
