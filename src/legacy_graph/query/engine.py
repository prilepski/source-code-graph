"""The query engine: every tool's logic, written once for the MCP server (and later the viewer API).

Rules that hold for every method:
* Results are plain JSON-like dicts with `status` ("ok", "ambiguous" or "not_found"), `nodes`, `edges`, `truncated`, `next_cursor`,
  `query_notes` and `filters` (the trust filters that were applied). A bad request raises `QueryError`.
* A name that matches several nodes is never reduced to one: the caller gets the candidates (`status: "ambiguous"`).
* Every edge carries its evidence: file, line, snippet (when stored), producer, evidence class, confidence (and model and prompt
  version for LLM edges), so an answer can be cited.
* Nothing is written; every call opens the database read-only and closes it again. Strings are passed through `redact_obj`.
"""
from __future__ import annotations

import functools
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from .. import SCHEMA_VERSION, __version__
from ..schema_def import load_schema
from . import relsets, viewer as _viewer
from .db import (CHUNK, GraphStore, Session, clamp_limit, decode_cursor, edge_dict, encode_cursor, node_summary)
from .errors import QueryError, Unresolved
from .graph import HARD_MAX_DEPTH, HARD_MAX_NODES, CsrGraph
from .redact import redact_obj
from .sqlguard import DEFAULT_ROWS, DEFAULT_TIMEOUT_MS, run_select
from .trust import TrustFilter

SQL_HOP_CAP = 5000
DEFAULT_DEPTH = 3

ID_RULES = {
    "principles": ["Canonical IDs are built in code, never typed by hand: `<prefix>:<rest>`. Tools also accept a name and resolve it "
                   "(resolve_name); an ambiguous name returns candidates, never a silent pick.",
                   "Path-based IDs carry the repository: `file:<repo>/<repo-relative path>`; paths use forward slashes and keep their case.",
                   "Logical identities shared across repositories (SQL objects, assemblies, ProgIDs, services, iBATIS namespaces) have no "
                   "repository prefix, so cross-repository links resolve to the same node.",
                   "SQL names, assembly names and ProgIDs are case-folded; .NET type and method names keep their case."],
    "formats": {
        "Repository": "repo:<repo>", "Solution": "solution:<repo>/<path>", "Project": "project:<repo>/<path>", "File": "file:<repo>/<path>",
        "Assembly": "assembly:<name>", "Database": "sqldb:<db>", "Table": "sqltable:<db>.<schema>.<name>", "View": "sqlview:<db>.<schema>.<name>",
        "StoredProcedure": "sqlproc:<db>.<schema>.<name>", "Function": "sqlfunc:<db>.<schema>.<name>",
        "Trigger": "sqltrigger:<db>.<schema>.<name>", "Column": "sqlcol:<db>.<schema>.<table>.<column>",
        "DotnetType": "dotnet:<assembly>:<namespace.Type>", "DotnetMethod": "dotnet:<assembly>:<namespace.Type.Method>(<param types>)",
        "JsFunction/JsClass": "js:<repo>/<path>:<qualified name>", "IbatisStatement": "ibatis:<namespace>.<statementId>",
        "ComComponent": "com:<progid>", "ServiceOperation": "svc:<contract>:<operation>", "Vb6Class/Vb6Module": "vb6:<repo>/<project path>:<name>",
        "AspPage": "asp:<repo>/<path>"},
    "examples": ["sqltable:shop.dbo.orders", "sqlproc:shop.dbo.usp_saveorder", "dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)",
                 "ibatis:Orders.SaveOrder", "file:shop/db/Tables/Orders.sql"],
}

VIEWS_DOC = {
    "v_nodes": ["id", "key", "label", "name", "repo", "solution", "file", "line", "origin", "producer", "props"],
    "v_edges_named": ["src_key", "src_name", "rel", "dst_key", "dst_name", "evidence_class", "confidence", "file", "line", "snippet",
                      "producer", "model", "prompt_version"],
    "tables": ["nodes", "edges", "files", "unresolved", "errors", "meta", "nodes_fts (full-text on name and key)"],
}


def _tool(fn: Callable) -> Callable:
    """Open a read-only session with the trust filter, turn an unresolved name into a result, redact secrets."""
    @functools.wraps(fn)
    def wrapper(self: "QueryEngine", *args, trust: Mapping | TrustFilter | None = None, **kwargs):
        tf = trust if isinstance(trust, TrustFilter) else TrustFilter.from_args(trust)
        with self.store.session(tf) as s:
            try:
                res = fn(self, s, *args, **kwargs)
            except Unresolved as u:
                res = {"status": u.status, "query": u.text, "candidates": u.candidates, "nodes": [], "edges": [], "truncated": False,
                       "next_cursor": None, "filters": s.trust.applied,
                       "query_notes": u.notes + (["the full-text index could not be used on this SQLite build, so names were matched by a (slower) substring scan"]
                                                 if s.fts_failed else [])}
        return redact_obj(res)
    return wrapper


def _depth(value, default: int = DEFAULT_DEPTH, name: str = "depth") -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise QueryError(f"{name} must be a positive integer, got {value!r}")
    return min(value, HARD_MAX_DEPTH)


def _names(value, name: str) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not value or not all(isinstance(x, str) for x in value):
        raise QueryError(f"{name} must be a non-empty list of strings")
    return list(value)


class Reach:
    """Nodes reached by an expansion: id -> (depth, edge rowid that reached it)."""

    def __init__(self, seeds: list[int]):
        self.seeds = seeds
        self.found: list[int] = []
        self.depth: dict[int, int] = {}
        self.via: dict[int, int] = {}
        self.truncated = False
        self.open_ends = 0


class QueryEngine:
    def __init__(self, store: GraphStore | str):
        self.store = store if isinstance(store, GraphStore) else GraphStore(store)
        self._graph: CsrGraph | None = None

    # ====================================================================================================== helpers
    def _csr(self, s: Session) -> CsrGraph:
        if self._graph is None or self._graph.content_hash != s.content_hash:
            self._graph = CsrGraph(s.con, s.content_hash)
        return self._graph

    def graph_loaded(self) -> bool:
        return self._graph is not None

    def _pack(self, s: Session, node_ids: Sequence[int], edge_ids: Iterable[int], detail: bool = False,
              annotate: Mapping[int, dict] | None = None) -> tuple[list[dict], list[dict]]:
        edge_rows = s.edges_by_ids(edge_ids)
        ordered: list[int] = []
        seen_e: set[int] = set()
        for e in edge_ids:
            if e in edge_rows and e not in seen_e:
                seen_e.add(e)
                ordered.append(e)
        want = list(dict.fromkeys(node_ids))
        extra = sorted({x for e in ordered for x in (edge_rows[e]["src"], edge_rows[e]["dst"])} - set(want))
        rows = s.nodes_by_ids(want + extra)
        keys = {i: r["key"] for i, r in rows.items()}
        nodes = []
        for i in want + sorted(extra, key=lambda x: rows[x]["key"] if x in rows else ""):
            if i not in rows:
                continue
            d = node_summary(rows[i], detail)
            if annotate and i in annotate:
                d.update(annotate[i])
            nodes.append(d)
        return nodes, [edge_dict(edge_rows[e], keys) for e in ordered]

    def _envelope(self, s: Session, nodes: list[dict], edges: list[dict], *, truncated: bool = False, next_cursor: str | None = None,
                  notes: list[str] | None = None, **extra) -> dict:
        notes = list(notes or [])
        if s.fts_failed:
            notes.append("the full-text index could not be used on this SQLite build, so names were matched by a (slower) substring scan")
        return {"status": "ok", "nodes": nodes, "edges": edges, "truncated": truncated, "next_cursor": next_cursor,
                "query_notes": notes, "filters": s.trust.applied, **extra}

    def _rels(self, s: Session, rels, default: tuple[str, ...]) -> tuple[list[str], list[int]]:
        """The relationship set to follow: the caller's list, or `default` (plus LIKELY_ variants when allowed)."""
        given = _names(rels, "rels")
        names = given if given is not None else list(relsets.with_likely(default, s.trust.spec.include_likely))
        if given is None:
            ids = s.rel_ids(names, strict=False) or []
            names = [n for n in names if n in s.lk.rels]
        else:
            ids = s.rel_ids(names) or []
        return sorted(set(names)), ids

    def _seed_notes(self, row, s: Session) -> list[str]:
        notes = []
        if row["origin"] not in [o for o, i in s.lk.origins.items() if i in s.trust.origin_ids]:
            notes.append(f"the start node {row['key']} has origin '{row['origin']}', which the filters exclude from results; "
                         f"it is used as the start because you named it. Its neighbours are filtered.")
        return notes

    # ====================================================================================================== expansion
    def _expand(self, s: Session, seeds: list[int], direction: str, rel_ids: list[int], depth: int,
                max_nodes: int = HARD_MAX_NODES) -> Reach:
        reach = Reach(seeds)
        if depth == 1 and len(seeds) == 1:                       # SQL path: a single hop never needs the in-memory graph
            seed = seeds[0]
            rows = s.one_hop(seed, direction, rel_ids, SQL_HOP_CAP)
            best: dict[int, tuple[float, int]] = {}
            for r in rows:
                other = r["dst"] if direction == "out" else r["src"]
                if other == seed:
                    continue
                cand = (-r["confidence"], r["edge_id"])
                if other not in best or cand < best[other]:
                    best[other] = cand
            reach.truncated = len(rows) >= SQL_HOP_CAP
            for node in sorted(best):
                reach.found.append(node)
                reach.depth[node] = 1
                reach.via[node] = best[node][1]
            return reach
        g = self._csr(s)
        mask = g.edge_mask(s.trust, tuple(rel_ids))
        res = g.bfs(seeds, direction, mask, g.allowed_nodes(s.trust, seeds), depth, max_nodes)
        reach.found = [n for n in res.order if n not in set(seeds)]
        for n in reach.found:
            reach.depth[n] = res.depth[n]
            reach.via[n] = int(g.rowid[res.parent_edge[n]])
        reach.truncated, reach.open_ends = res.truncated, res.frontier_open
        return reach

    def _sorted_found(self, s: Session, reach: Reach) -> tuple[list[int], dict[int, Any]]:
        rows = s.nodes_by_ids(reach.found)
        order = sorted(reach.found, key=lambda i: (reach.depth[i], rows[i]["label"], rows[i]["name"].casefold(), rows[i]["key"]))
        return order, rows

    def _reach_page(self, s: Session, reach: Reach, limit: int, offset: int, cursor_token: str, *, with_scope: bool = False,
                    include_seeds: bool = True, seed_ann: Mapping[int, dict] | None = None,
                    extra_edges: Sequence[int] = ()) -> tuple[list[dict], list[dict], str | None]:
        order, rows = self._sorted_found(s, reach)
        page = order[offset:offset + limit]
        ann: dict[int, dict] = {i: {"depth": reach.depth[i], "via_edge": reach.via[i]} for i in page}
        if with_scope:
            scopes = s.scopes_for({i: rows[i] for i in page})
            for i in page:
                ann[i]["solution"], ann[i]["project"] = scopes[i]
        for sd in (reach.seeds if include_seeds else []):
            ann.setdefault(sd, {"depth": 0, "via_edge": None})
            ann[sd].update((seed_ann or {}).get(sd, {}))
        node_ids = (list(reach.seeds) if include_seeds else []) + page
        nodes, edges = self._pack(s, node_ids, [reach.via[i] for i in page] + list(extra_edges), annotate=ann)
        nxt = encode_cursor(offset + limit, s.content_hash, cursor_token) if offset + limit < len(order) else None
        return nodes, edges, nxt

    # ====================================================================================================== orientation
    @_tool
    def get_schema(self, s: Session) -> dict:
        sch = load_schema()
        counts = dict(s.con.execute("SELECT l.name, COUNT(*) FROM nodes n JOIN labels l ON l.id = n.label_id GROUP BY l.name").fetchall())
        rel_counts = dict(s.con.execute("SELECT t.name, COUNT(*) FROM edges e JOIN rel_types t ON t.id = e.rel_id GROUP BY t.name").fetchall())
        props: dict[str, list[str]] = {}
        for label, lid in sorted(s.lk.labels.items()):
            keys: set[str] = set()
            for (p,) in s.con.execute("SELECT props FROM nodes WHERE label_id = ? LIMIT 300", (lid,)):
                keys.update(json.loads(p).keys() if p else [])
            if keys:
                props[label] = sorted(keys)
        labels = [{"label": n, "id_prefix": spec["prefix"], "description": spec.get("description", ""), "nodes": counts.get(n, 0)}
                  for n, spec in sorted(sch.labels.items())]
        rels = [{"rel": n, "from": sorted(r.from_labels), "to": sorted(r.to_labels), "llm_only": r.llm_only, "edges": rel_counts.get(n, 0)}
                for n, r in sorted(sch.rels.items())]
        return {"status": "ok", "schema_version": SCHEMA_VERSION, "tool_version": __version__, "labels": labels, "relationships": rels,
                "evidence_classes": list(sch.evidence_classes), "origins": list(sch.origins),
                "property_keys_by_label": props, "property_keys_note": "sampled from up to 300 nodes per label",
                "id_rules": ID_RULES, "sql": VIEWS_DOC,
                "trust_defaults": {"min_confidence": 0.8, "evidence_classes": "all except llm", "include_vendor": False, "include_likely": False},
                "default_relationships": {"callers_of/callees_of": list(relsets.CALL_RELS), "dependencies_of/dependents_of": list(relsets.DEPENDENCY_RELS),
                                          "impact_of/trace_path": list(relsets.FLOW_RELS), "table_usage": list(relsets.ACCESS_RELS),
                                          "table_usage chains": list(relsets.ASCENT_RELS), "where_used_ibatis": list(relsets.IBATIS_TARGET_RELS)}}

    @_tool
    def graph_stats(self, s: Session) -> dict:
        def group(sql: str) -> dict:
            return {r[0]: r[1] for r in s.con.execute(sql).fetchall()}
        nodes = group("SELECT l.name, COUNT(*) FROM nodes n JOIN labels l ON l.id = n.label_id GROUP BY l.name ORDER BY l.name")
        edges_total = s.con.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        buckets = s.con.execute("SELECT SUM(confidence >= 0.8), SUM(confidence >= 0.5 AND confidence < 0.8), SUM(confidence < 0.5) FROM edges").fetchone()
        errors_by_producer = group("SELECT COALESCE(p.name, '?'), COUNT(*) FROM errors e LEFT JOIN producers p ON p.id = e.producer_id GROUP BY 1 ORDER BY 1")
        unresolved = [{"kind": r[0], "producer": r[1], "count": r[2]} for r in s.con.execute(
            "SELECT COALESCE(u.kind, '?'), COALESCE(p.name, '?'), COUNT(*) FROM unresolved u LEFT JOIN producers p ON p.id = u.producer_id "
            "GROUP BY 1, 2 ORDER BY 1, 2")]
        return {"status": "ok", "database": {"content_hash": s.meta.get("content_hash"), "schema_version": int(s.meta.get("schema_version", 0)),
                                             "tool_version": s.meta.get("tool_version"), "nodes": int(s.meta.get("nodes", 0)), "edges": int(s.meta.get("edges", 0)),
                                             "repos": json.loads(s.meta.get("repos", "[]"))},
                "nodes": {"total": sum(nodes.values()), "by_label": nodes,
                          "by_origin": group("SELECT o.name, COUNT(*) FROM nodes n JOIN origins o ON o.id = n.origin_id GROUP BY o.name ORDER BY o.name"),
                          "by_producer": group("SELECT p.name, COUNT(*) FROM nodes n JOIN producers p ON p.id = n.producer_id GROUP BY p.name ORDER BY p.name")},
                "edges": {"total": edges_total,
                          "by_relationship": group("SELECT t.name, COUNT(*) FROM edges e JOIN rel_types t ON t.id = e.rel_id GROUP BY t.name ORDER BY t.name"),
                          "by_evidence_class": group("SELECT c.name, COUNT(*) FROM edges e JOIN evidence_classes c ON c.id = e.evidence_class_id GROUP BY c.name ORDER BY c.name"),
                          "by_producer": group("SELECT p.name, COUNT(*) FROM edges e JOIN producers p ON p.id = e.producer_id GROUP BY p.name ORDER BY p.name"),
                          "by_confidence": {"0.8_and_above": buckets[0] or 0, "0.5_to_0.8": buckets[1] or 0, "below_0.5": buckets[2] or 0}},
                "coverage": {"files": group("SELECT COALESCE(o.name, 'unclassified'), COUNT(*) FROM files f LEFT JOIN origins o ON o.id = f.origin_id GROUP BY 1 ORDER BY 1"),
                             "parse_failures_by_producer": errors_by_producer, "unresolved_references": unresolved},
                "query_notes": ["Counts are for the whole database; trust filters apply to traversals, not to these totals."]}

    @_tool
    def list_scopes(self, s: Session, kind: str = "all", limit: int | None = None) -> dict:
        kinds = ("repos", "solutions", "projects", "databases")
        if kind != "all" and kind not in kinds:
            raise QueryError(f"kind must be 'all' or one of {list(kinds)}")
        cap = clamp_limit(limit, 200, 1000)
        want = kinds if kind == "all" else (kind,)
        out: dict[str, Any] = {"status": "ok", "truncated": False, "query_notes": []}
        if "repos" in want:
            rows = s.con.execute("SELECT r.name, (SELECT COUNT(*) FROM nodes n WHERE n.repo_id = r.id), (SELECT COUNT(*) FROM files f WHERE f.repo_id = r.id) "
                                 "FROM repos r ORDER BY r.name LIMIT ?", (cap + 1,)).fetchall()
            out["repos"] = [{"name": r[0], "nodes": r[1], "files": r[2]} for r in rows[:cap]]
            out["truncated"] |= len(rows) > cap
        if "solutions" in want:
            rows = s.con.execute("SELECT sl.name, (SELECT COUNT(*) FROM nodes n WHERE n.solution_id = sl.id), "
                                 "(SELECT COUNT(*) FROM nodes n JOIN labels l ON l.id = n.label_id WHERE n.solution_id = sl.id AND l.name = 'Project') "
                                 "FROM solutions sl ORDER BY sl.name LIMIT ?", (cap + 1,)).fetchall()
            out["solutions"] = [{"name": r[0], "nodes": r[1], "projects": r[2]} for r in rows[:cap]]
            out["truncated"] |= len(rows) > cap
        if "projects" in want:
            member = s.lk.rels.get("MEMBER_OF_PROJECT", -1)
            members = dict(s.con.execute("SELECT dst, COUNT(*) FROM edges WHERE rel_id = ? GROUP BY dst", (member,)).fetchall())
            rows = s.con.execute("SELECT n.id, n.key, n.name, s.name AS solution, f.path AS file FROM nodes n JOIN labels l ON l.id = n.label_id "
                                 "LEFT JOIN solutions s ON s.id = n.solution_id LEFT JOIN files f ON f.id = n.file_id "
                                 "WHERE l.name = 'Project' ORDER BY n.key LIMIT ?", (cap + 1,)).fetchall()
            out["projects"] = [{"id": r["key"], "name": r["name"], "solution": r["solution"], "file": r["file"], "members": members.get(r["id"], 0)} for r in rows[:cap]]
            out["truncated"] |= len(rows) > cap
        if "databases" in want:
            rows = s.con.execute("SELECT n.key, n.name FROM nodes n JOIN labels l ON l.id = n.label_id WHERE l.name = 'Database' ORDER BY n.key LIMIT ?", (cap + 1,)).fetchall()
            dbs = []
            for r in rows[:cap]:
                db = r["key"].split(":", 1)[1]
                esc = db.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                objs = dict(s.con.execute("SELECT l.name, COUNT(*) FROM nodes n JOIN labels l ON l.id = n.label_id WHERE n.key LIKE ? ESCAPE '\\' GROUP BY l.name ORDER BY l.name",
                                          (f"sql%:{esc}.%",)).fetchall())
                dbs.append({"id": r["key"], "name": r["name"], "objects": objs})
            out["databases"] = dbs
            out["truncated"] |= len(rows) > cap
        out["filters"] = s.trust.applied
        out["next_cursor"] = None
        return out

    # ====================================================================================================== discovery
    @_tool
    def search_nodes(self, s: Session, query: str, label: str | None = None, repo: str | None = None, solution: str | None = None,
                     limit: int | None = None, cursor: str | None = None, detail: bool = False) -> dict:
        if not isinstance(query, str) or not query.strip():
            raise QueryError("query must be a non-empty string")
        cap = clamp_limit(limit)
        offset, mode = decode_cursor(cursor, s.content_hash)
        mode = mode or "fts"
        ids, used = s.search(query.strip(), label, repo, solution, None, cap + 1, offset, mode)
        notes = []
        if not ids and offset == 0 and mode == "fts":
            ids, used = s.search(query.strip(), label, repo, solution, None, cap + 1, 0, "like")
            if ids:
                notes.append("no full-text match; these are case-insensitive substring matches on the name")
        more = len(ids) > cap
        ids = ids[:cap]
        rows = s.nodes_by_ids(ids)
        nodes = [node_summary(rows[i], detail) for i in ids]
        if not nodes:
            notes.append("no nodes match; try fewer words or part of the name, or include_vendor=true if it may be third-party code")
        return self._envelope(s, nodes, [], truncated=more, next_cursor=encode_cursor(offset + cap, s.content_hash, used) if more else None,
                              notes=notes, match_mode=used)

    @_tool
    def get_node(self, s: Session, node: str, label: str | None = None) -> dict:
        row = s.resolve_one(node, label)
        det = node_summary(row, True)
        scopes = s.scopes_for({row["id"]: row})
        det["solution"], det["project"] = scopes[row["id"]]
        unresolved = [{"ref_text": r["ref_text"], "kind": r["kind"], "file": r["file"], "line": r["line"], "producer": r["producer"]}
                      for r in s.con.execute("SELECT u.ref_text, u.kind, f.path AS file, u.line, p.name AS producer FROM unresolved u "
                                             "LEFT JOIN files f ON f.id = u.file_id LEFT JOIN producers p ON p.id = u.producer_id "
                                             "WHERE u.src = ? ORDER BY u.id LIMIT 20", (row["id"],))]
        file_errors = []
        if row["label"] == "File":
            file_errors = [{"message": r["message"], "line": r["line"], "producer": r["producer"]} for r in s.con.execute(
                "SELECT e.message, e.line, p.name AS producer FROM errors e JOIN files f ON f.id = e.file_id LEFT JOIN producers p ON p.id = e.producer_id "
                "WHERE f.path = ? ORDER BY e.id LIMIT 20", (row["file"],))]
        notes = self._seed_notes(row, s) + ["`neighbours` counts edges per relationship under the current filters; `hidden_by_filters` counts the rest. "
                                            "Use neighbors for the edges themselves."]
        return self._envelope(s, [det], [], notes=notes, neighbours=s.neighbour_summary(row["id"]), unresolved_references=unresolved,
                              parse_errors=file_errors)

    @_tool
    def resolve_name(self, s: Session, name: str, label: str | None = None) -> dict:
        status, cands, method = s.resolve(name, label)
        nodes = [node_summary(c) for c in cands]
        notes = {"exact": [], "ambiguous": [f"{len(nodes)} nodes match equally well; pass the canonical id of the one you mean"],
                 "none": [f"nothing matches {name!r}; try search_nodes"]}[status]
        out = self._envelope(s, nodes, [], notes=notes, match_method=method)
        out["status"] = {"exact": "ok", "ambiguous": "ambiguous", "none": "not_found"}[status]
        out["resolution"] = status
        out["query"] = name
        out["candidates"] = nodes
        if status == "exact":
            out["node"] = nodes[0]
        return out

    # ====================================================================================================== traversal
    def _traverse(self, s: Session, tool: str, node: str, direction: str, default_rels: tuple[str, ...], rels, depth, limit, cursor,
                  label: str | None, with_scope: bool = False) -> dict:
        seed = s.resolve_one(node, label)
        cap, d = clamp_limit(limit), _depth(depth, 1 if tool in ("callers_of", "callees_of", "dependencies_of", "dependents_of") else DEFAULT_DEPTH)
        offset, _ = decode_cursor(cursor, s.content_hash)
        names, ids = self._rels(s, rels, default_rels)
        reach = self._expand(s, [seed["id"]], direction, ids, d)
        nodes, edges, nxt = self._reach_page(s, reach, cap, offset, "", with_scope=with_scope)
        notes = self._seed_notes(seed, s)
        if reach.truncated:
            notes.append("the expansion stopped at its hard limit; narrow it with a smaller depth or a rels list")
        if reach.open_ends:
            notes.append(f"{reach.open_ends} node(s) at depth {d} have further edges that were not followed; raise depth to continue")
        if not reach.found:
            notes.append("no edges under these relationship types and filters; edges hidden by the trust filters are counted by get_node")
        return self._envelope(s, nodes, edges, truncated=reach.truncated or nxt is not None, next_cursor=nxt, notes=notes,
                              start=node_summary(seed), direction=direction, depth=d, rels_used=names, total_found=len(reach.found))

    @_tool
    def callers_of(self, s: Session, node: str, depth: int | None = None, rels: list[str] | None = None, label: str | None = None,
                   limit: int | None = None, cursor: str | None = None) -> dict:
        return self._traverse(s, "callers_of", node, "in", relsets.CALL_RELS, rels, depth, limit, cursor, label)

    @_tool
    def callees_of(self, s: Session, node: str, depth: int | None = None, rels: list[str] | None = None, label: str | None = None,
                   limit: int | None = None, cursor: str | None = None) -> dict:
        return self._traverse(s, "callees_of", node, "out", relsets.CALL_RELS, rels, depth, limit, cursor, label)

    @_tool
    def dependencies_of(self, s: Session, node: str, depth: int | None = None, rels: list[str] | None = None, label: str | None = None,
                        limit: int | None = None, cursor: str | None = None) -> dict:
        return self._traverse(s, "dependencies_of", node, "out", relsets.DEPENDENCY_RELS, rels, depth, limit, cursor, label)

    @_tool
    def dependents_of(self, s: Session, node: str, depth: int | None = None, rels: list[str] | None = None, label: str | None = None,
                      limit: int | None = None, cursor: str | None = None) -> dict:
        return self._traverse(s, "dependents_of", node, "in", relsets.DEPENDENCY_RELS, rels, depth, limit, cursor, label)

    @_tool
    def neighbors(self, s: Session, node: str, direction: str = "both", rels: list[str] | None = None, label: str | None = None,
                  limit: int | None = None, cursor: str | None = None) -> dict:
        if direction not in ("in", "out", "both"):
            raise QueryError("direction must be 'in', 'out' or 'both'")
        seed = s.resolve_one(node, label)
        cap = clamp_limit(limit)
        offset, _ = decode_cursor(cursor, s.content_hash)
        names = _names(rels, "rels")
        ids = s.rel_ids(names) if names else None
        rows = []
        for dr in (("out", "in") if direction == "both" else (direction,)):
            rows += [(dr, r) for r in s.one_hop(seed["id"], dr, ids, SQL_HOP_CAP)]
        page = rows[offset:offset + cap]
        edge_ids = [r["edge_id"] for _, r in page]
        others = [r["dst"] if dr == "out" else r["src"] for dr, r in page]
        ann = {}
        for dr, r in page:
            ann.setdefault(r["dst"] if dr == "out" else r["src"], {"direction": dr})
        nodes, edges = self._pack(s, [seed["id"]] + others, edge_ids, annotate=ann)
        for e in edges:
            e["direction"] = "out" if e["src"] == seed["key"] else "in"
        nxt = encode_cursor(offset + cap, s.content_hash) if offset + cap < len(rows) else None
        notes = self._seed_notes(seed, s)
        if len(rows) >= SQL_HOP_CAP:
            notes.append(f"a node has at least {SQL_HOP_CAP} edges in one direction; the list is capped")
        if not rows:
            notes.append("no edges under these filters")
        return self._envelope(s, nodes, edges, truncated=nxt is not None or len(rows) >= SQL_HOP_CAP, next_cursor=nxt, notes=notes,
                              start=node_summary(seed), total_edges=len(rows))

    @_tool
    def trace_path(self, s: Session, source: str, target: str, direction: str = "out", max_depth: int | None = None, max_paths: int = 3,
                   rels: list[str] | None = None) -> dict:
        if direction not in ("out", "in", "any"):
            raise QueryError("direction must be 'out' (follow edges from source), 'in' (against them) or 'any'")
        if isinstance(max_paths, bool) or not isinstance(max_paths, int) or not 1 <= max_paths <= 20:
            raise QueryError("max_paths must be an integer from 1 to 20")
        a, b = s.resolve_one(source), s.resolve_one(target)
        d = _depth(max_depth, 8, "max_depth")
        if rels is not None and rels == ["*"]:
            allowed = [(n, i) for n, i in sorted(s.lk.rels.items()) if s.trust.spec.rel_allowed(n)]
            names, ids = [n for n, _ in allowed], [i for _, i in allowed]
        else:
            names, ids = self._rels(s, rels, relsets.FLOW_RELS)
        notes = self._seed_notes(a, s) + self._seed_notes(b, s)
        if a["id"] == b["id"]:
            nodes, edges = self._pack(s, [a["id"]], [])
            return self._envelope(s, nodes, edges, notes=notes + ["source and target are the same node"], paths=[{"length": 0, "nodes": [a["key"]], "edges": []}],
                                  rels_used=names, direction=direction)
        g = self._csr(s)
        mask = g.edge_mask(s.trust, tuple(ids))
        node_ok = g.allowed_nodes(s.trust, [a["id"], b["id"]])
        paths, length, cut = g.shortest_paths(a["id"], b["id"], direction, mask, node_ok, d, max_paths)
        out_paths, all_edges, all_nodes = [], [], [a["id"], b["id"]]
        for p in paths:
            rowids = [int(g.rowid[e]) for e in p]
            cur, seq = a["id"], [a["id"]]
            for e in p:
                s_, t_ = int(g.src[e]), int(g.dst[e])
                nxt = t_ if s_ == cur else s_
                seq.append(nxt)
                cur = nxt
            all_edges += rowids
            all_nodes += seq
            out_paths.append({"length": len(p), "_nodes": seq, "edges": rowids})
        nodes, edges = self._pack(s, all_nodes, all_edges)
        rows = s.nodes_by_ids(all_nodes)
        for p in out_paths:
            p["nodes"] = [rows[i]["key"] for i in p.pop("_nodes")]
        if not paths:
            notes.append(f"no path within {d} steps under these filters and relationship types. This does not prove there is none: "
                         f"try direction 'any', a larger max_depth, rels ['*'], or a lower min_confidence")
        if cut:
            notes.append(f"more shortest paths exist than max_paths={max_paths}; raise it to see more")
        return self._envelope(s, nodes, edges, truncated=cut, notes=notes, paths=out_paths, shortest_length=length, rels_used=names,
                              direction=direction, source=node_summary(a), target=node_summary(b))

    # ====================================================================================================== domain analysis
    @_tool
    def impact_of(self, s: Session, node: str, depth: int | None = None, rels: list[str] | None = None, label: str | None = None,
                  include_members: bool = True, limit: int | None = None, cursor: str | None = None) -> dict:
        """Blast radius of changing a node: everything that reaches it (backwards) over code and data flow, grouped by solution and kind."""
        seed = s.resolve_one(node, label)
        cap, d = clamp_limit(limit), _depth(depth)
        offset, _ = decode_cursor(cursor, s.content_hash)
        names, ids = self._rels(s, rels, relsets.FLOW_RELS)
        seeds, member_edges = [seed["id"]], []
        notes = self._seed_notes(seed, s)
        if include_members and seed["label"] in relsets.MEMBER_LABELS:
            mids = s.rel_ids(relsets.MEMBER_RELS, strict=False) or []
            for r in s.one_hop(seed["id"], "out", mids, SQL_HOP_CAP):
                if r["dst"] not in seeds:
                    seeds.append(r["dst"])
                    member_edges.append(r["edge_id"])
            if len(seeds) > 1:
                notes.append(f"{len(seeds) - 1} member(s) of {seed['key']} (methods or columns) are included as starting points: a change to the "
                             f"container can affect whoever uses a member. See `members`. Pass include_members=false for the container alone.")
        if seed["label"] == "Column":
            parent = s.one_hop(seed["id"], "in", s.rel_ids(["HAS_COLUMN"], strict=False) or [], 2)
            if parent:
                pk = s.nodes_by_ids([parent[0]["src"]])[parent[0]["src"]]["key"]
                notes.append(f"Column impact follows edges that name the column. Readers and writers are often recorded at table level: also run impact_of on {pk}.")
        reach = self._expand(s, seeds, "in", ids, d)
        order, rows = self._sorted_found(s, reach)
        scopes = s.scopes_for(rows)
        groups: dict[tuple[str, str], int] = {}
        for i in order:
            groups[(scopes[i][0] or "(no solution)", rows[i]["label"])] = groups.get((scopes[i][0] or "(no solution)", rows[i]["label"]), 0) + 1
        by_solution: dict[str, dict] = {}
        for (sol, lab), n in sorted(groups.items()):
            by_solution.setdefault(sol, {"solution": sol, "count": 0, "by_kind": {}})
            by_solution[sol]["count"] += n
            by_solution[sol]["by_kind"][lab] = n
        roles = {seed["id"]: {"role": "start"}} | {i: {"role": "member"} for i in seeds[1:]}
        nodes, edges, nxt = self._reach_page(s, reach, cap, offset, "", with_scope=True, seed_ann=roles, extra_edges=member_edges)
        if reach.truncated:
            notes.append("the expansion stopped at its hard limit; the counts are a lower bound")
        if reach.open_ends:
            notes.append(f"{reach.open_ends} node(s) at depth {d} have further edges that were not followed; raise depth to continue")
        if not reach.found:
            notes.append("nothing reaches this node under these filters and relationship types")
        return self._envelope(s, nodes, edges, truncated=reach.truncated or nxt is not None, next_cursor=nxt, notes=notes,
                              start=node_summary(seed), members=[n["id"] for n in nodes if n.get("role") == "member"],
                              depth=d, rels_used=names, total_impacted=len(order), by_solution=list(by_solution.values()))

    @_tool
    def table_usage(self, s: Session, node: str, include_columns: bool = True, chain_depth: int | None = None, max_chains: int = 3,
                    limit: int | None = None, cursor: str | None = None) -> dict:
        """Readers and writers of a table, view or column, each with call chains up to the code that triggers it."""
        seed = s.resolve_one(node, labels=("Table", "View", "Column"))
        if isinstance(max_chains, bool) or not isinstance(max_chains, int) or not 1 <= max_chains <= 10:
            raise QueryError("max_chains must be an integer from 1 to 10")
        cap, d = clamp_limit(limit, 50, 200), _depth(chain_depth, 5, "chain_depth")
        offset, _ = decode_cursor(cursor, s.content_hash)
        notes = self._seed_notes(seed, s)
        targets = [seed["id"]]
        if include_columns and seed["label"] in ("Table", "View"):
            targets += [r["dst"] for r in s.one_hop(seed["id"], "out", s.rel_ids(["HAS_COLUMN"], strict=False) or [], SQL_HOP_CAP)]
        access_ids = s.rel_ids(relsets.ACCESS_RELS + ("MAPS_TO",), strict=False) or []
        per_accessor: dict[int, list[tuple[int, int]]] = {}          # accessor -> [(edge rowid, target id)]
        for t in targets:
            for r in s.one_hop(t, "in", access_ids, SQL_HOP_CAP):
                per_accessor.setdefault(r["src"], []).append((r["edge_id"], t))
        erows = s.edges_by_ids([e for v in per_accessor.values() for e, _ in v])
        accessors = sorted(per_accessor)
        arows = s.nodes_by_ids(accessors)
        accessors.sort(key=lambda i: (arows[i]["label"], arows[i]["name"].casefold(), arows[i]["key"]))
        total = len(accessors)
        accessors = accessors[offset:offset + cap]
        g = None
        ascent_ids = [i for n in relsets.with_likely(relsets.ASCENT_RELS, s.trust.spec.include_likely)
                      if (i := s.lk.rels.get(n)) is not None]
        if accessors and ascent_ids:
            g = self._csr(s)
            mask = g.edge_mask(s.trust, tuple(sorted(ascent_ids)))
            reads = s.lk.rels.get("READS")
            if reads is not None and "View" in s.lk.labels:
                mask = mask & ((g.rel != reads) | (g.node_label[g.dst] == s.lk.labels["View"]))
        entries, all_nodes, all_edges, open_total, chain_note = [], [seed["id"], *targets], [], 0, False
        for a in accessors:
            acc = []
            for e, t in sorted(per_accessor[a]):
                r = erows[e]
                acc.append({"edge_id": e, "rel": r["rel"], "target": t})
            chains = []
            if g is not None:
                node_ok = g.allowed_nodes(s.trust, [a])
                res = g.bfs([a], "in", mask, node_ok, d)
                leaves = g.leaf_flags(res.order, "in", mask, node_ok)
                roots = sorted((n for n in res.order if leaves[n]), key=lambda n: (res.depth[n], n))
                open_total += res.frontier_open
                for root in roots[:max_chains]:
                    path, cur = [], root
                    while cur != a:
                        e = res.parent_edge[cur]
                        path.append(int(g.rowid[e]))
                        cur = int(g.dst[e]) if int(g.src[e]) == cur else int(g.src[e])
                    chains.append({"root": root, "length": res.depth[root], "edge_ids": path})
                    all_nodes.append(root)
                    all_edges += path
                if len(roots) > max_chains:
                    chain_note = True
            entries.append({"accessor": a, "access": acc, "chains": chains, "chains_total": len(chains)})
            all_nodes.append(a)
            all_edges += [x["edge_id"] for x in acc]
        nodes, edges = self._pack(s, all_nodes, all_edges, annotate={seed["id"]: {"role": "target"}})
        keyof = {n["id"]: n for n in nodes}
        rows = s.nodes_by_ids(all_nodes)
        ekeys = {rows[i]["id"]: rows[i]["key"] for i in rows}
        out_entries = []
        for en in entries:
            ar = rows[en["accessor"]]
            out_entries.append({"accessor": ar["key"], "label": ar["label"], "access": sorted({x["rel"] for x in en["access"]}),
                                "via": [{"edge_id": x["edge_id"], "rel": x["rel"], "target": ekeys.get(x["target"], "")} for x in en["access"]],
                                "chains": [{"root": ekeys[c["root"]], "root_label": rows[c["root"]]["label"], "length": c["length"], "edge_ids": c["edge_ids"]}
                                           for c in en["chains"]]})
        if len(targets) > 1:
            notes.append(f"includes accesses to {len(targets) - 1} column(s) of {seed['key']}")
        notes.append("A chain goes from a root (a node with no known caller under these filters) down to the accessor. A root may be a real "
                     "entry point or may be called from code the graph does not see; the graph never states which.")
        if chain_note:
            notes.append(f"some accessors have more than {max_chains} roots; raise max_chains to see them")
        if open_total:
            notes.append(f"{open_total} chain end(s) at depth {d} have further callers; raise chain_depth to continue")
        notes.append("Readers of a view appear as chain steps above the view's own reads, not as direct accessors of the table.")
        readers = sorted(e["accessor"] for e in out_entries if "READS" in e["access"])
        writers = sorted(e["accessor"] for e in out_entries if "WRITES" in e["access"])
        nxt = encode_cursor(offset + cap, s.content_hash) if offset + cap < total else None
        if total == 0:
            notes.append("no readers or writers under these filters (edges below min_confidence are hidden; see get_node for counts)")
        return self._envelope(s, nodes, edges, truncated=nxt is not None, next_cursor=nxt, notes=notes, start=node_summary(seed, False),
                              usage=out_entries, summary={"accessors_total": total, "readers": len(readers), "writers": len(writers)},
                              rels_used=list(relsets.ACCESS_RELS) + ["MAPS_TO"], chain_rels_used=list(relsets.ASCENT_RELS))

    @_tool
    def where_used_ibatis(self, s: Session, node: str, caller_depth: int | None = None, limit: int | None = None,
                          cursor: str | None = None) -> dict:
        """An iBATIS statement: the SQL objects it maps to and touches, and the application code that calls it."""
        seed = s.resolve_one(node, labels=("IbatisStatement",))
        cap, d = clamp_limit(limit), _depth(caller_depth)
        offset, _ = decode_cursor(cursor, s.content_hash)
        notes = self._seed_notes(seed, s)
        tids = s.rel_ids(relsets.IBATIS_TARGET_RELS, strict=False) or []
        trows = s.one_hop(seed["id"], "out", tids, SQL_HOP_CAP)
        names_, cids = self._rels(s, None, ("CALLS",))
        reach = self._expand(s, [seed["id"]], "in", cids, d)
        nodes, edges, nxt = self._reach_page(s, reach, cap, offset, "", with_scope=True)
        tn, te = self._pack(s, [r["dst"] for r in trows], [r["edge_id"] for r in trows])
        have = {n["id"] for n in nodes}
        nodes += [n for n in tn if n["id"] not in have]
        have_e = {e["edge_id"] for e in edges}
        edges += [e for e in te if e["edge_id"] not in have_e]
        tdict = {n["id"]: n for n in tn}
        sql_objects = [{"rel": e["rel"], "node": e["dst"], "label": tdict[e["dst"]]["label"], "edge_id": e["edge_id"]} for e in te if e["src"] == seed["key"]]
        unresolved = [{"ref_text": r["ref_text"], "kind": r["kind"], "file": r["file"], "line": r["line"], "producer": r["producer"]}
                      for r in s.con.execute("SELECT u.ref_text, u.kind, f.path AS file, u.line, p.name AS producer FROM unresolved u "
                                             "LEFT JOIN files f ON f.id = u.file_id LEFT JOIN producers p ON p.id = u.producer_id "
                                             "WHERE u.src = ? ORDER BY u.id LIMIT 20", (seed["id"],))]
        if not sql_objects:
            notes.append("this statement has no edge to a SQL object under these filters (MAPS_TO, READS, WRITES, EXECUTES)")
        if not reach.found:
            notes.append("no caller of this statement is known under these filters; the graph may not link the code that uses it (see unresolved_references)")
        if reach.open_ends:
            notes.append(f"{reach.open_ends} caller(s) at depth {d} have further callers; raise caller_depth to continue")
        return self._envelope(s, nodes, edges, truncated=reach.truncated or nxt is not None, next_cursor=nxt, notes=notes,
                              statement=node_summary(seed, True), sql_objects=sql_objects, callers_depth=d, caller_rels_used=names_,
                              total_callers=len(reach.found), unresolved_references=unresolved)

    # ====================================================================================================== provenance
    @_tool
    def explain_edge(self, s: Session, edge_id: int | None = None, src: str | None = None, rel: str | None = None,
                     dst: str | None = None, limit: int | None = None) -> dict:
        """Evidence, producer, confidence and model/prompt version for an edge, given its edge_id or its (src, rel, dst)."""
        cap = clamp_limit(limit, 20, 100)
        if edge_id is not None:
            if isinstance(edge_id, bool) or not isinstance(edge_id, int):
                raise QueryError("edge_id must be an integer")
            ids = [edge_id]
        else:
            if not (src and dst):
                raise QueryError("give edge_id, or src and dst (and optionally rel)")
            a, b = s.resolve_one(src), s.resolve_one(dst)
            sql = "SELECT rowid FROM edges WHERE src = ? AND dst = ?" + (" AND rel_id = ?" if rel else "") + " ORDER BY rel_id, confidence DESC, rowid LIMIT ?"
            args = [a["id"], b["id"]] + ([s.rel_ids([rel])[0]] if rel else []) + [cap + 1]
            ids = [r[0] for r in s.con.execute(sql, args)]
        rows = s.edges_by_ids(ids[:cap])
        if not rows:
            return self._envelope(s, [], [], notes=["no such edge"], status_detail="no edge", explanations=[]) | {"status": "not_found"}
        nodes, edges = self._pack(s, [], list(rows))
        tr = s.trust
        ev_ok = {i: n for n, i in s.lk.evidence.items() if i in tr.ev_ids}
        explanations = []
        for e in edges:
            reasons = []
            if e["confidence"] < tr.min_confidence:
                reasons.append(f"confidence {e['confidence']} is below min_confidence {tr.min_confidence}")
            if e["evidence_class"] not in ev_ok.values():
                reasons.append(f"evidence class '{e['evidence_class']}' is not in the allowed classes")
            if not tr.spec.rel_allowed(e["rel"]):
                reasons.append(f"{e['rel']} is a LIKELY_* relationship (include_likely is false)")
            text = (f"{e['src']} -{e['rel']}-> {e['dst']}: {e['evidence_class']} evidence from {e['producer']}, confidence {e['confidence']}"
                    + (f", at {e['file']}:{e['line']}" if e["file"] and e["line"] else f", in {e['file']}" if e["file"] else ", no source location stored")
                    + (f"; model {e.get('model')}, prompt {e.get('prompt_version')}" if e.get("model") else ""))
            explanations.append({"edge_id": e["edge_id"], "text": text, "passes_current_filters": not reasons, "filtered_because": reasons})
        notes = [f"more edges match than limit={cap}; raise limit"] if len(ids) > cap else []
        return self._envelope(s, nodes, edges, truncated=len(ids) > cap, notes=notes, explanations=explanations)

    # ====================================================================================================== viewer-only queries (query/viewer.py)
    @_tool
    def viewer_meta(self, s: Session) -> dict:
        return _viewer.meta(self, s)

    @_tool
    def hierarchy(self, s: Session, parent: str | None = None, limit: int | None = None, cursor: str | None = None) -> dict:
        """One level of the tree repository -> solution -> project -> file -> symbol (databases: object -> column)."""
        return _viewer.hierarchy(self, s, parent, limit, cursor)

    @_tool
    def lineage(self, s: Session, node: str, direction: str = "in", depth: int | None = None, rels: list[str] | None = None, label: str | None = None,
                include_members: bool = True, limit: int | None = None) -> dict:
        """Upstream and downstream of a node as a subgraph: nodes with their depth, and every edge between them, with evidence."""
        return _viewer.lineage(self, s, node, direction, depth, rels, label, include_members, limit)

    @_tool
    def coverage_details(self, s: Session, limit: int | None = None) -> dict:
        return _viewer.coverage_details(self, s, limit)

    def read_sql(self, sql: str, params: list | None = None, limit: int | None = None, timeout_ms: int | None = None) -> dict:
        """Guarded escape hatch: one SELECT, read-only connection, authorizer, row limit, time limit."""
        with self.store.raw_connection() as con:
            res = run_select(con, sql, params, limit if limit is not None else DEFAULT_ROWS, timeout_ms or DEFAULT_TIMEOUT_MS)
        res.update({"status": "ok", "query_notes": ["Prefer the views v_nodes and v_edges_named (see get_schema). Results are redacted for secrets."],
                    "next_cursor": None, "nodes": [], "edges": []})
        return redact_obj(res)
