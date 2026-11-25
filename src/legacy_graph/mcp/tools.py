"""The tool catalogue: name, description, JSON-Schema input and the engine call behind each tool. Thin: all logic is in `query/`.

Every tool is read-only. Names are snake_case and verb-first. Descriptions say when to use the tool, because an agent chooses by them.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..query import QueryEngine
from ..query.errors import QueryError

TRUST_PROPS: dict[str, dict] = {
    "min_confidence": {"type": "number", "minimum": 0, "maximum": 1,
                       "description": "Ignore edges below this confidence. Default 0.8. Lower it (for example 0.5) to see dynamic-SQL and heuristic edges."},
    "evidence_classes": {"type": "array", "items": {"type": "string"},
                         "description": "Only follow these kinds of evidence (parser, codegraph, regex, config, structural, llm). Default: all except llm."},
    "include_vendor": {"type": "boolean", "description": "Include nodes whose origin is vendor (third-party code). Default false."},
    "include_likely": {"type": "boolean", "description": "Include LIKELY_* relationships (LLM-derived or low-confidence inferences). Default false."},
    "origins": {"type": "array", "items": {"type": "string"},
                "description": "Allowed node origins (first-party, generated, demo, vendor); overrides include_vendor."},
}
ORIGIN_PROPS = {k: TRUST_PROPS[k] for k in ("include_vendor", "origins")}
TRUST_KEYS = tuple(TRUST_PROPS)

NODE = {"type": "string", "description": "A canonical node id (for example sqltable:shop.dbo.orders) or a name such as dbo.Orders, usp_SaveOrder, "
                                         "Acme.Lib.Calc.Add, an iBATIS statement id. An ambiguous name returns candidates instead of a guess."}
LABEL = {"type": "string", "description": "Optional node label to narrow name resolution (Table, StoredProcedure, DotnetMethod, ...)."}
RELS = {"type": "array", "items": {"type": "string"}, "description": "Relationship types to follow; overrides the tool's default set (see get_schema)."}
DEPTH = {"type": "integer", "minimum": 1, "maximum": 12}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 500, "description": "Page size (default 100, maximum 500)."}
CURSOR = {"type": "string", "description": "next_cursor from the previous page of the same query."}


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    properties: dict[str, dict]
    required: tuple[str, ...]
    call: Callable[[QueryEngine, dict], dict]
    trust: bool = False
    origin_only: bool = False
    extra: dict = field(default_factory=dict)

    def input_schema(self) -> dict:
        props = dict(self.properties)
        if self.trust:
            props.update(TRUST_PROPS)
        elif self.origin_only:
            props.update(ORIGIN_PROPS)
        schema = {"type": "object", "properties": props, "additionalProperties": False}
        if self.required:
            schema["required"] = list(self.required)
        return schema

    def describe(self) -> dict:
        return {"name": self.name, "title": self.title, "description": self.description, "inputSchema": self.input_schema(),
                "annotations": {"title": self.title, "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}}


def _trust(args: dict) -> dict:
    return {k: args[k] for k in TRUST_KEYS if k in args}


def _rest(args: dict, *drop: str) -> dict:
    return {k: v for k, v in args.items() if k not in TRUST_KEYS and k not in drop}


def _t(name: str, fn: str, **kw) -> Callable[[QueryEngine, dict], dict]:
    def call(engine: QueryEngine, args: dict) -> dict:
        return getattr(engine, fn)(trust=_trust(args), **_rest(args))
    call.__name__ = name
    return call


def _traversal(name: str, title: str, what: str, rels_doc: str, direction_doc: str) -> Tool:
    return Tool(name, title,
                f"{what} Default depth 1 (direct only); raise depth for transitive results (maximum 12). Follows {rels_doc} unless `rels` is given. "
                f"{direction_doc} Every edge returned carries file, line, snippet, producer, evidence class and confidence, so cite it. "
                f"Results are filtered by confidence, evidence class and origin; `filters` and `query_notes` say what was applied.",
                {"node": NODE, "depth": DEPTH, "rels": RELS, "label": LABEL, "limit": LIMIT, "cursor": CURSOR}, ("node",), _t(name, name), trust=True)


TOOLS: tuple[Tool, ...] = (
    # ---- orientation
    Tool("get_schema", "Graph schema", "Node labels with id prefixes, relationship types with allowed endpoints, evidence classes, origins, canonical-id rules, "
         "the default relationship sets each tool follows, and the SQL views for read_sql. Call this first when unsure what exists.",
         {}, (), lambda e, a: e.get_schema()),
    Tool("graph_stats", "Graph statistics", "Counts of nodes and edges by label, relationship, evidence class, producer and confidence band, plus coverage: "
         "files by origin, parse failures and unresolved references per producer. Use it to judge how complete the graph is before trusting a negative answer.",
         {}, (), lambda e, a: e.graph_stats()),
    Tool("list_scopes", "List repositories, solutions, projects, databases", "The scopes in the graph with sizes: repositories, solutions, projects (with member counts) and "
         "SQL databases (with object counts by kind).",
         {"kind": {"type": "string", "enum": ["all", "repos", "solutions", "projects", "databases"]}, "limit": {"type": "integer", "minimum": 1, "maximum": 1000}},
         (), lambda e, a: e.list_scopes(**a)),
    # ---- discovery
    Tool("search_nodes", "Search nodes by name", "Full-text search on node names and ids (the last word matches as a prefix; if nothing matches, a "
         "substring match on the name is used and says so). Filter by label, repo or solution. Origin filters: vendor code is excluded unless include_vendor. "
         "Use it to find the canonical id of something; use resolve_name when you have an exact name.",
         {"query": {"type": "string"}, "label": LABEL, "repo": {"type": "string"}, "solution": {"type": "string"}, "limit": LIMIT, "cursor": CURSOR,
          "detail": {"type": "boolean", "description": "Include node properties."}}, ("query",),
         lambda e, a: e.search_nodes(trust=_trust(a), **_rest(a)), origin_only=True),
    Tool("get_node", "Node details", "Everything stored about one node (properties, file, line, origin, producer, solution and project), a per-relationship "
         "count of its edges (and how many the filters hide), its unresolved references (things the adapter saw but could not link) and, for files, parse errors.",
         {"node": NODE, "label": LABEL}, ("node",), _t("get_node", "get_node"), trust=True),
    Tool("resolve_name", "Resolve a name to canonical ids", "Turn a name or alias (dbo.Orders, [Orders], usp_SaveOrder, Acme.Lib.Calc.Add, a ProgID, an iBATIS id, a path "
         "suffix) into canonical node ids. status is ok (one match), ambiguous (candidates listed, none preferred) or not_found.",
         {"name": {"type": "string"}, "label": LABEL}, ("name",), lambda e, a: e.resolve_name(**a)),
    # ---- traversal
    _traversal("callers_of", "Callers", "Who calls, executes or instantiates a node (methods, procedures, iBATIS statements, types).",
               "CALLS, EXECUTES, INSTANTIATES", "Results are callers; depth 2 adds callers of callers."),
    _traversal("callees_of", "Callees", "What a node calls, executes or instantiates.", "CALLS, EXECUTES, INSTANTIATES",
               "Results are callees."),
    _traversal("dependencies_of", "Dependencies", "What a project, assembly, database or service depends on.",
               "REFERENCES_PROJECT, REFERENCES_ASSEMBLY, TARGETS_FRAMEWORK, DEPENDS_ON, CONSUMES, IMPORTS", "Results are what the node depends on."),
    _traversal("dependents_of", "Dependents", "What depends on a project, assembly, database or service.",
               "REFERENCES_PROJECT, REFERENCES_ASSEMBLY, TARGETS_FRAMEWORK, DEPENDS_ON, CONSUMES, IMPORTS", "Results are what depends on the node."),
    Tool("neighbors", "One-hop neighbours", "Generic one-hop expansion: every edge entering and/or leaving a node, with evidence, optionally limited to some relationship types. "
         "Use it when the task-shaped tools do not fit.",
         {"node": NODE, "direction": {"type": "string", "enum": ["in", "out", "both"]}, "rels": RELS, "label": LABEL, "limit": LIMIT, "cursor": CURSOR},
         ("node",), _t("neighbors", "neighbors"), trust=True),
    Tool("trace_path", "Trace a path between two nodes", "Shortest path(s) between two nodes, for example from a .NET method to a table or from an iBATIS statement to a "
         "procedure. Returns every shortest path up to max_paths, each edge with its evidence. Follows code and data flow (CALLS, EXECUTES, INSTANTIATES, READS, WRITES, "
         "MAPS_TO, DEPENDS_ON, FOREIGN_KEY_TO, USES_TYPE, INHERITS, IMPLEMENTS, CONSUMES, CONFIGURED_BY) unless rels is given (['*'] = every relationship). "
         "No path found is not proof that none exists: the note lists what to try.",
         {"source": NODE, "target": NODE, "direction": {"type": "string", "enum": ["out", "in", "any"], "description": "out: follow edges from source (default); in: against them; any: ignore direction."},
          "max_depth": DEPTH, "max_paths": {"type": "integer", "minimum": 1, "maximum": 20}, "rels": RELS},
         ("source", "target"), _t("trace_path", "trace_path"), trust=True),
    # ---- domain analysis
    Tool("impact_of", "Impact of changing a node", "Blast radius of changing a table, column, view, procedure, type, method or setting: everything that reaches it "
         "backwards over code and data flow (READS, WRITES, CALLS, EXECUTES, MAPS_TO, DEPENDS_ON, FOREIGN_KEY_TO, USES_TYPE, ...), to `depth` (default 3). "
         "Grouped by solution and kind in `by_solution`; each impacted node says how it was reached (`via_edge`, with evidence in `edges`) and at what depth. "
         "For a table, type or class its columns or methods are included as starting points (include_members). Counts are a lower bound if `truncated`.",
         {"node": NODE, "depth": DEPTH, "rels": RELS, "label": LABEL, "include_members": {"type": "boolean"}, "limit": LIMIT, "cursor": CURSOR},
         ("node",), _t("impact_of", "impact_of"), trust=True),
    Tool("table_usage", "Readers and writers of a table", "Who reads and writes a table, view or column (READS, WRITES, and iBATIS MAPS_TO), each with the evidence line, "
         "and for each accessor the call chains up to the code that triggers it (procedure, iBATIS statement, .NET method). A chain ends at a root: a node with no known "
         "caller, which may or may not be a real entry point. A table's columns are included (include_columns).",
         {"node": NODE, "include_columns": {"type": "boolean"}, "chain_depth": DEPTH, "max_chains": {"type": "integer", "minimum": 1, "maximum": 10}, "limit": LIMIT,
          "cursor": CURSOR}, ("node",), _t("table_usage", "table_usage"), trust=True),
    Tool("where_used_ibatis", "Where an iBATIS statement is used", "For an iBATIS statement: the SQL objects it maps to or touches (MAPS_TO, READS, WRITES, EXECUTES) and "
         "the application callers, transitively to caller_depth (default 3), with evidence. Also lists references the adapter could not resolve.",
         {"node": NODE, "caller_depth": DEPTH, "limit": LIMIT, "cursor": CURSOR}, ("node",), _t("where_used_ibatis", "where_used_ibatis"), trust=True),
    # ---- provenance and escape hatch
    Tool("explain_edge", "Explain an edge", "Evidence for an edge: file, line, snippet, producer, evidence class, confidence, model and prompt version for LLM edges, and whether "
         "it passes the current trust filters. Give the edge_id from another result, or src and dst (names or ids) and optionally rel.",
         {"edge_id": {"type": "integer"}, "src": NODE, "rel": {"type": "string"}, "dst": NODE, "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
         (), _t("explain_edge", "explain_edge"), trust=True),
    Tool("read_sql", "Read-only SQL", "Escape hatch: one SELECT against the graph database (read-only connection, authorizer, row and time limits). Prefer the views "
         "v_nodes and v_edges_named documented by get_schema. Use `?` placeholders with params.",
         {"sql": {"type": "string"}, "params": {"type": "array", "items": {"type": ["string", "number", "boolean", "null"]}},
          "limit": {"type": "integer", "minimum": 1, "maximum": 2000}, "timeout_ms": {"type": "integer", "minimum": 100, "maximum": 30000}},
         ("sql",), lambda e, a: e.read_sql(**a)),
)
BY_NAME = {t.name: t for t in TOOLS}


_TYPES: dict[str, Any] = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict, "null": type(None)}


def _type_ok(value: Any, spec: dict) -> bool:
    t = spec.get("type")
    kinds = t if isinstance(t, list) else [t] if t else []
    if not kinds:
        return True
    for k in kinds:
        if k in ("integer", "number") and isinstance(value, bool):
            continue
        if isinstance(value, _TYPES[k]):
            return True
    return False


def validate_args(tool: Tool, args: Any) -> dict:
    """Check arguments against the tool's schema: required, known, basic types, enums, ranges. Raises QueryError."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise QueryError("arguments must be an object")
    schema = tool.input_schema()
    props = schema["properties"]
    unknown = sorted(set(args) - set(props))
    if unknown:
        raise QueryError(f"unknown argument(s) {unknown} for {tool.name}; accepted: {sorted(props)}")
    missing = [r for r in schema.get("required", []) if r not in args]
    if missing:
        raise QueryError(f"missing required argument(s) {missing} for {tool.name}")
    for k, v in args.items():
        spec = props[k]
        if not _type_ok(v, spec):
            raise QueryError(f"argument {k!r} of {tool.name} must be of type {spec.get('type')}, got {type(v).__name__}")
        if "enum" in spec and v not in spec["enum"]:
            raise QueryError(f"argument {k!r} must be one of {spec['enum']}")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if "minimum" in spec and v < spec["minimum"] or "maximum" in spec and v > spec["maximum"]:
                raise QueryError(f"argument {k!r} must be between {spec.get('minimum')} and {spec.get('maximum')}")
        if isinstance(v, list) and "items" in spec and not all(_type_ok(x, spec["items"]) for x in v):
            raise QueryError(f"every item of {k!r} must be of type {spec['items'].get('type')}")
    return dict(args)
