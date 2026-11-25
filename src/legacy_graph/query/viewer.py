"""Queries only the viewer needs, on top of the same session, trust filters and envelope as the MCP tools (design doc 9.5, 9.6).

* `hierarchy`: the tree repository -> solution -> project -> file -> symbol (and database -> object -> column), one level per call, capped and paged.
* `lineage`: transitive upstream/downstream of a node as a subgraph: the nodes reached, the edges that reached them, and the edges between the nodes shown
  (so a method calling two statements shows both calls). Same relationship sets, depth caps and trust filters as `impact_of` and `trace_path`.
* `meta`: what the page needs to start (versions, content hash, label/relationship/evidence/origin names, the trust defaults).
* `coverage_details`: parse failures and unresolved references with examples, and the per-adapter and per-technology breakdown (`breakdown.py`),
  next to the totals of `graph_stats`.

Functions take the engine (for its traversal helpers) and an open `Session`; `QueryEngine` wraps them with the same decorator as every other tool,
so redaction and the unresolved-name handling are identical.
"""
from __future__ import annotations

import json
from typing import Any

from .. import SCHEMA_VERSION, __version__
from . import relsets
from .db import MAX_LIMIT, Session, clamp_limit, decode_cursor, encode_cursor, node_summary
from .breakdown import coverage_breakdown
from .errors import QueryError
from .trust import DEFAULT_MIN_CONFIDENCE

STRUCTURAL = ("Repository", "Solution", "Project", "Database", "File", "Table", "View")      # always shown with an expander
SQL_OBJECTS = ("Table", "View", "StoredProcedure", "Function", "Trigger")
LINEAGE_MAX_NODES = 400                      # keeps the edge lookup below SQLite's bound-variable limit of old builds
LINEAGE_MAX_SEEDS = 50
LINEAGE_DIRECTIONS = ("in", "out", "both")


def _q(n: int) -> str:
    return ",".join("?" * n)


# ============================================================================================================ meta
def meta(engine, s: Session) -> dict:
    notes: list[str] = []
    return engine._envelope(
        s, [], [], notes=notes, schema_version=SCHEMA_VERSION, tool_version=__version__,
        database={"content_hash": s.content_hash, "nodes": int(s.meta.get("nodes", 0)), "edges": int(s.meta.get("edges", 0)),
                  "tool_version": s.meta.get("tool_version"), "built_with_schema_version": int(s.meta.get("schema_version", 0)),
                  "repos": json.loads(s.meta.get("repos", "[]"))},
        labels=sorted(s.lk.labels), relationships=sorted(s.lk.rels), evidence_classes=sorted(s.lk.evidence), origins=sorted(s.lk.origins),
        trust_defaults={"min_confidence": DEFAULT_MIN_CONFIDENCE, "evidence_classes": [x for x in sorted(s.lk.evidence) if x != "llm"],
                        "include_vendor": False, "include_likely": False},
        default_flow_relationships=list(relsets.FLOW_RELS))


# ============================================================================================================ hierarchy
def hierarchy(engine, s: Session, parent: str | None, limit, cursor) -> dict:
    cap = clamp_limit(limit, 200, MAX_LIMIT)
    offset, _ = decode_cursor(cursor, s.content_hash)
    lk = s.lk

    def rid(name: str) -> int:
        return lk.rels.get(name, -1)

    def lid(name: str) -> int:
        return lk.labels.get(name, -1)

    ok = s.trust.node_sql("n")
    contains, has_col, pos, mop = rid("CONTAINS"), rid("HAS_COLUMN"), rid("PART_OF_SOLUTION"), rid("MEMBER_OF_PROJECT")
    structural = ",".join(str(lid(x)) for x in STRUCTURAL)
    hc = f"(n.label_id IN ({structural}) OR EXISTS (SELECT 1 FROM edges x WHERE x.src = n.id AND x.rel_id IN ({contains}, {has_col})))"
    tail = " LIMIT ? OFFSET ?"
    notes: list[str] = []
    p = None
    if parent is None:
        sql = (f"SELECT id, hc FROM (SELECT n.id AS id, {hc} AS hc, 0 AS g, n.name AS nm, n.key AS k FROM nodes n WHERE n.label_id = ? AND {ok} "
               f"UNION ALL SELECT n.id, {hc}, 1, n.name, n.key FROM nodes n WHERE n.label_id = ? AND n.repo_id IS NULL AND {ok} "
               f"AND NOT EXISTS (SELECT 1 FROM edges x WHERE x.src = n.id AND x.rel_id = ?)) ORDER BY g, nm COLLATE NOCASE, k" + tail)
        args: list[Any] = [lid("Repository"), lid("Database"), pos]
    else:
        p = s.resolve_one(parent)
        label = p["label"]
        if label == "Repository":
            rrow = s.con.execute("SELECT id FROM repos WHERE name = ?", (p["repo"] or p["name"],)).fetchone()
            repo_id = rrow[0] if rrow else -1
            sql = (f"SELECT id, hc FROM (SELECT n.id AS id, {hc} AS hc, 0 AS g, n.name AS nm, n.key AS k FROM nodes n WHERE n.label_id = ? AND n.repo_id = ? AND {ok} "
                   f"UNION ALL SELECT n.id, {hc}, 1, n.name, n.key FROM nodes n WHERE n.label_id IN (?, ?) AND n.repo_id = ? AND {ok} "
                   f"AND NOT EXISTS (SELECT 1 FROM edges x WHERE x.src = n.id AND x.rel_id = ?) "
                   f"UNION ALL SELECT n.id, {hc}, 2, n.name, n.key FROM nodes n WHERE n.label_id = ? AND n.repo_id = ? AND {ok} "
                   f"AND NOT EXISTS (SELECT 1 FROM edges x WHERE x.src = n.id AND x.rel_id = ?)) ORDER BY g, nm COLLATE NOCASE, k" + tail)
            args = [lid("Solution"), repo_id, lid("Project"), lid("Database"), repo_id, pos, lid("File"), repo_id, mop]
            notes.append("below a repository: solutions, then projects and databases that are in no solution, then files that are in no project")
        elif label == "Solution":
            sql = (f"SELECT n.id, {hc} FROM nodes n JOIN edges e ON e.src = n.id WHERE e.dst = ? AND e.rel_id = ? AND {ok} "
                   f"GROUP BY n.id ORDER BY n.name COLLATE NOCASE, n.key" + tail)
            args = [p["id"], pos]
        elif label == "Project":
            sql = (f"SELECT n.id, {hc} FROM nodes n JOIN edges e ON e.src = n.id WHERE e.dst = ? AND e.rel_id = ? AND n.label_id = ? AND {ok} "
                   f"GROUP BY n.id ORDER BY n.key" + tail)
            args = [p["id"], mop, lid("File")]
        elif label == "Database":
            db = p["key"].split(":", 1)[1] if ":" in p["key"] else p["key"]
            esc = db.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            kinds = ",".join(str(lid(x)) for x in SQL_OBJECTS)
            sql = (f"SELECT n.id, {hc} FROM nodes n WHERE n.label_id IN ({kinds}) AND n.key LIKE ? ESCAPE '\\' AND {ok} "
                   f"ORDER BY n.label_id, n.name COLLATE NOCASE, n.key" + tail)
            args = [f"sql%:{esc}.%"]
        elif label in ("Table", "View"):
            sql = (f"SELECT n.id, {hc} FROM nodes n JOIN edges e ON e.dst = n.id WHERE e.src = ? AND e.rel_id = ? AND {ok} "
                   f"GROUP BY n.id ORDER BY n.name COLLATE NOCASE, n.key" + tail)
            args = [p["id"], has_col]
        elif label == "File":
            frow = s.con.execute("SELECT id FROM files WHERE path = ?", (p["file"],)).fetchone()
            sql = (f"SELECT n.id, {hc} FROM nodes n WHERE n.file_id = ? AND n.id != ? AND n.label_id != ? AND {ok} "
                   f"AND NOT EXISTS (SELECT 1 FROM edges c JOIN nodes q ON q.id = c.src WHERE c.dst = n.id AND c.rel_id = ? AND q.label_id != ?) "
                   f"ORDER BY COALESCE(n.line, 0), n.name COLLATE NOCASE, n.key" + tail)
            args = [frow[0] if frow else -1, p["id"], lid("File"), contains, lid("File")]
            notes.append("symbols defined in the file; members of a type are below the type")
        else:
            sql = (f"SELECT n.id, {hc} FROM nodes n JOIN edges e ON e.dst = n.id WHERE e.src = ? AND e.rel_id = ? AND n.label_id != ? AND {ok} "
                   f"GROUP BY n.id ORDER BY COALESCE(n.line, 0), n.name COLLATE NOCASE, n.key" + tail)
            args = [p["id"], contains, lid("File")]
    rows = s.con.execute(sql, args + [cap + 1, offset]).fetchall()
    more = len(rows) > cap
    rows = rows[:cap]
    by_id = s.nodes_by_ids(r[0] for r in rows)
    nodes = []
    for r in rows:
        d = node_summary(by_id[r[0]])
        d["has_children"] = bool(r[1])
        nodes.append(d)
    if not nodes and parent is not None:
        notes.append("nothing below this node under the current filters")
    return engine._envelope(s, nodes, [], truncated=more, next_cursor=encode_cursor(offset + cap, s.content_hash) if more else None, notes=notes,
                            parent=node_summary(p) if p is not None else None)


# ============================================================================================================ lineage
def edges_among(s: Session, node_ids: list[int], rel_ids: list[int], cap: int) -> list[int]:
    """Edge rowids between the given nodes (trust-filtered, followed relationship types only), at most `cap`."""
    if not node_ids or not rel_ids or len(node_ids) > 600:
        return []
    rels = ",".join(str(int(r)) for r in rel_ids)
    out: list[int] = []
    for i in range(0, len(node_ids), 250):
        part = node_ids[i:i + 250]
        sql = (f"SELECT e.rowid FROM edges e WHERE e.src IN ({_q(len(part))}) AND e.dst IN ({_q(len(node_ids))}) AND e.rel_id IN ({rels}) "
               f"AND {s.trust.edge_sql('e')} ORDER BY e.rowid LIMIT ?")
        out += [r[0] for r in s.con.execute(sql, [*part, *node_ids, cap - len(out)])]
        if len(out) >= cap:
            break
    return out


def lineage(engine, s: Session, node: str, direction: str, depth, rels, label, include_members: bool, limit) -> dict:
    from .engine import SQL_HOP_CAP, _depth                     # engine imports this module lazily: no cycle at import time
    if direction not in LINEAGE_DIRECTIONS:
        raise QueryError("direction must be 'in' (what reaches the node: callers, readers, writers), 'out' (what the node reaches) or 'both'")
    seed = s.resolve_one(node, label)
    cap, d = clamp_limit(limit, 200, LINEAGE_MAX_NODES), _depth(depth)
    names, ids = engine._rels(s, rels, relsets.FLOW_RELS)
    seeds, member_edges = [seed["id"]], []
    notes = engine._seed_notes(seed, s)
    if include_members and seed["label"] in relsets.MEMBER_LABELS:
        mids = s.rel_ids(relsets.MEMBER_RELS, strict=False) or []
        for r in s.one_hop(seed["id"], "out", mids, SQL_HOP_CAP):
            if r["dst"] not in seeds and len(seeds) <= LINEAGE_MAX_SEEDS:
                seeds.append(r["dst"])
                member_edges.append(r["edge_id"])
        if len(seeds) > 1:
            notes.append(f"{len(seeds) - 1} member(s) of {seed['key']} (columns, methods) are starting points too; pass include_members=false for the node alone")
    if seed["label"] == "Column":
        parent = s.one_hop(seed["id"], "in", s.rel_ids(["HAS_COLUMN"], strict=False) or [], 2)
        if parent:
            pk = s.nodes_by_ids([parent[0]["src"]])[parent[0]["src"]]["key"]
            notes.append(f"Column lineage follows edges that name the column. Readers and writers are often recorded at table level: also trace {pk}.")
    reaches = {dr: engine._expand(s, seeds, dr, ids, d) for dr in (("in", "out") if direction == "both" else (direction,))}
    found: dict[int, dict] = {}
    for dr, reach in reaches.items():
        for n in reach.found:
            cur = found.get(n)
            if cur is None:
                found[n] = {"depth": reach.depth[n], "side": dr, "via": reach.via[n]}
            elif cur["side"] != dr:
                cur["side"] = "both"                              # reached from both directions (a cycle through the start)
    rows = s.nodes_by_ids(found)
    order = sorted(found, key=lambda i: (found[i]["depth"], rows[i]["label"], rows[i]["name"].casefold(), rows[i]["key"]))
    room = max(cap - len(seeds), 0)
    shown = order[:room]
    truncated = len(order) > room or any(r.truncated for r in reaches.values())
    ann: dict[int, dict] = {i: {"depth": found[i]["depth"], "side": found[i]["side"]} for i in shown}
    ann[seed["id"]] = {"depth": 0, "side": "start", "role": "start"}
    for m in seeds[1:]:
        ann[m] = {"depth": 0, "side": "start", "role": "member"}
    node_ids = list(seeds) + shown
    via = [found[i]["via"] for i in shown] + member_edges
    among = edges_among(s, node_ids, ids, 5 * cap)
    nodes, edges = engine._pack(s, node_ids, via + among, annotate=ann)
    open_ends = sum(r.open_ends for r in reaches.values())
    if any(r.truncated for r in reaches.values()):
        notes.append("the expansion stopped at its hard limit; narrow it with a smaller depth or a rels list")
    if len(order) > room:
        notes.append(f"{len(order)} nodes were reached; the {room} nearest are shown (a node cap of {cap}); lower the depth or raise limit")
    if open_ends:
        notes.append(f"{open_ends} node(s) at depth {d} have further edges that were not followed; raise depth to continue")
    if not found:
        notes.append("nothing is connected to this node by the followed relationship types under these filters; edges hidden by the filters are counted by get_node")
    return engine._envelope(s, nodes, edges, truncated=truncated, next_cursor=None, notes=notes, start=node_summary(seed), direction=direction, depth=d,
                            rels_used=names, total_found=len(order), node_cap=cap)


# ============================================================================================================ coverage
def coverage_details(engine, s: Session, limit) -> dict:
    cap = clamp_limit(limit, 50, 200)
    errs = s.con.execute("SELECT f.path, e.line, e.message, p.name FROM errors e LEFT JOIN files f ON f.id = e.file_id "
                         "LEFT JOIN producers p ON p.id = e.producer_id ORDER BY e.id LIMIT ?", (cap + 1,)).fetchall()
    kinds = [r[0] for r in s.con.execute("SELECT COALESCE(kind, '?') FROM unresolved GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT 100")]
    samples = []
    for k in kinds:
        rows = s.con.execute("SELECT u.ref_text, f.path, u.line, p.name FROM unresolved u LEFT JOIN files f ON f.id = u.file_id "
                             "LEFT JOIN producers p ON p.id = u.producer_id WHERE COALESCE(u.kind, '?') = ? ORDER BY u.id LIMIT 5", (k,)).fetchall()
        samples.append({"kind": k, "examples": [{"ref_text": r[0], "file": r[1], "line": r[2], "producer": r[3]} for r in rows]})
    return engine._envelope(
        s, [], [], truncated=len(errs) > cap, notes=["the first parse failures in load order; the totals are in graph_stats"],
        breakdown=coverage_breakdown(s.con), parse_errors=[{"file": r[0], "line": r[1], "message": r[2], "producer": r[3]} for r in errs[:cap]], unresolved_examples=samples)
