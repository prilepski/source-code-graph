"""The viewer's JSON API: GET endpoints over `QueryEngine`, nothing else.

Every endpoint is one of the MCP tools (the same catalogue, the same argument validation, the same engine call, so a result cannot drift between the agent and the
page), one of two viewer tools (`hierarchy`, `lineage`; also engine calls), or one of three read-only documents (`meta`, `coverage`, `health`). `read_sql` is not
exposed: the page has no use for it, and a free-form query string has no place in a URL. Arguments come from the query string: scalars as text, lists as repeated
keys or comma-separated values. Trust parameters (`min_confidence`, `evidence_classes`, `include_vendor`, `include_likely`, `origins`) behave exactly as in the MCP
tools, with the same defaults when absent.

Strings from the graph are untrusted; the engine redacts secrets in them and the page renders them as text only.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from .. import SCHEMA_VERSION, __version__
from ..mcp.tools import BY_NAME as MCP_TOOLS
from ..mcp.tools import DEPTH, LABEL, CURSOR, NODE, RELS, Tool, _rest, _trust, validate_args
from ..query import DatabaseError, GraphStore, QueryEngine
from ..query.errors import QueryError
from ..query.redact import redact_obj, redact_text

MAX_PARAMS = 32
MAX_VALUE_LENGTH = 2000
MAX_REPORT_BYTES = 8_000_000
EXCLUDED_MCP_TOOLS = ("read_sql",)


def _t(fn: str):
    def call(engine: QueryEngine, args: dict) -> dict:
        return getattr(engine, fn)(trust=_trust(args), **_rest(args))
    call.__name__ = fn
    return call


VIEWER_TOOLS: dict[str, Tool] = {
    "hierarchy": Tool(
        "hierarchy", "Tree level", "One level of the tree repository, solution, project, file, symbol (and database, object, column). Omit `parent` for the roots.",
        {"parent": {"type": "string", "description": "Canonical id (or name) of the node to list the children of."},
         "limit": {"type": "integer", "minimum": 1, "maximum": 500}, "cursor": CURSOR}, (), _t("hierarchy"), origin_only=True),
    "lineage": Tool(
        "lineage", "Lineage subgraph", "Everything connected to a node over code and data flow, transitively to `depth`, as nodes (with depth and side) and edges "
        "(with evidence), including the edges between the nodes shown. direction `in`: what reaches the node (callers, readers, writers); `out`: what it reaches.",
        {"node": NODE, "direction": {"type": "string", "enum": ["in", "out", "both"]}, "depth": DEPTH, "rels": RELS, "label": LABEL,
         "include_members": {"type": "boolean"}, "limit": {"type": "integer", "minimum": 1, "maximum": 400}}, ("node",), _t("lineage"), trust=True),
}


def tool_endpoints() -> dict[str, Tool]:
    out = {n: t for n, t in MCP_TOOLS.items() if n not in EXCLUDED_MCP_TOOLS}
    out.update(VIEWER_TOOLS)
    return out


ENDPOINTS = tool_endpoints()
DOCUMENTS = ("health", "meta", "coverage")


# ------------------------------------------------------------------------------------------------------ arguments from a query string
def _scalar(name: str, values: list[str], spec: dict) -> Any:
    kind = spec.get("type")
    if len(values) != 1:
        raise QueryError(f"parameter {name!r} was given {len(values)} times; give it once")
    v = values[0]
    if kind == "integer":
        try:
            return int(v)
        except ValueError:
            raise QueryError(f"parameter {name!r} must be an integer") from None
    if kind == "number":
        try:
            return float(v)
        except ValueError:
            raise QueryError(f"parameter {name!r} must be a number") from None
    if kind == "boolean":
        if v.lower() in ("true", "1"):
            return True
        if v.lower() in ("false", "0"):
            return False
        raise QueryError(f"parameter {name!r} must be true or false")
    return v


def coerce_arguments(tool: Tool, query: str) -> dict:
    """Turn a raw query string into the arguments the tool's schema describes, then validate them like the MCP server does."""
    try:
        raw = parse_qs(query, keep_blank_values=True, max_num_fields=MAX_PARAMS)
    except ValueError:
        raise QueryError(f"too many parameters (at most {MAX_PARAMS})") from None
    props = tool.input_schema()["properties"]
    args: dict[str, Any] = {}
    for name, values in raw.items():
        if any(len(v) > MAX_VALUE_LENGTH for v in values):
            raise QueryError(f"parameter {name!r} is too long")
        spec = props.get(name)
        if spec is None:
            args[name] = values[0]                      # unknown: validate_args names it in the error
        elif spec.get("type") == "array":
            items = [p for v in values for p in v.split(",") if p != ""]
            args[name] = items
        elif values == [""] and spec.get("type") != "string":
            continue                                     # an empty value means "not given"
        else:
            args[name] = _scalar(name, values, spec)
    return validate_args(tool, args)


# ------------------------------------------------------------------------------------------------------ the application
class ViewerApp:
    """Everything the HTTP layer needs: the engine, the output directory, the viewer directory."""

    def __init__(self, out_dir: Path | str, immutable: bool = False):
        self.out_dir = Path(out_dir).resolve()
        self.engine = QueryEngine(GraphStore.from_output_dir(self.out_dir, immutable=immutable))     # raises DatabaseError: wrong file, wrong schema version
        self.viewer_root = (self.out_dir / "viewer").resolve()

    # ---- dispatch: (HTTP status, JSON-able body)
    def handle(self, name: str, query: str) -> tuple[int, dict]:
        try:
            if name in DOCUMENTS:
                if query:
                    raise QueryError(f"{name} takes no parameters")
                return 200, getattr(self, "_" + name)()
            tool = ENDPOINTS.get(name)
            if tool is None:
                return 404, {"status": "error", "message": f"no such endpoint {name!r}; see /api/meta"}
            return 200, tool.call(self.engine, coerce_arguments(tool, query))
        except QueryError as e:
            return 400, {"status": "error", "message": redact_text(str(e))}
        except DatabaseError as e:
            return 503, {"status": "error", "kind": "database", "message": redact_text(str(e))}

    # ---- documents
    def _health(self) -> dict:
        info = self.engine.viewer_meta()
        return {"status": "ok", "tool_version": __version__, "schema_version": SCHEMA_VERSION, "content_hash": info["database"]["content_hash"]}

    def _meta(self) -> dict:
        res = self.engine.viewer_meta()
        res["endpoints"] = {n: {"description": t.description, "arguments": t.input_schema()["properties"]} for n, t in sorted(ENDPOINTS.items())}
        res["documents"] = list(DOCUMENTS)
        return res

    def _read_report(self, rel: str) -> tuple[Any, str | None]:
        p = self.out_dir / rel
        try:
            if not p.is_file():
                return None, f"{rel} does not exist (it is written by `legacy-graph build`)"
            if p.stat().st_size > MAX_REPORT_BYTES:
                return None, f"{rel} is larger than {MAX_REPORT_BYTES:,} bytes and is not loaded"
            return json.loads(p.read_text(encoding="utf-8")), None
        except (OSError, ValueError) as e:
            return None, f"{rel} could not be read: {type(e).__name__}"

    def _coverage(self) -> dict:
        stats = self.engine.graph_stats()
        details = self.engine.coverage_details()
        report, report_note = self._read_report("reports/coverage.json")
        manifest, manifest_note = self._read_report("manifest.json")
        notes = [n for n in (report_note, manifest_note) if n]
        same = None
        if isinstance(manifest, dict):
            same = (manifest.get("db") or {}).get("content_hash") == stats["database"]["content_hash"]
            if same is False:
                notes.append("manifest.json and the report describe a different build than the database now being read (it was rebuilt or replaced)")
        return redact_obj({"status": "ok", "stats": stats, "details": details, "report": report, "manifest": manifest, "report_matches_database": same,
                           "query_notes": notes, "truncated": bool(details.get("truncated")), "next_cursor": None})
