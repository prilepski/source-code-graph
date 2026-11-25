"""Coverage by adapter and by technology (design doc sections 9.6 and 10), from the database, in one place.

The build writes it into `reports/coverage.json` and `reports/coverage.md`, and the viewer's Coverage view shows the same numbers (`/api/coverage`), so the two
cannot disagree. Nothing here is a new measurement: it groups the counts the database already holds.

* **adapter** is the `producer` of a row: the adapter (or linker) that wrote the node, edge, unresolved reference or parse error.
* **technology** is the viewer theme's grouping of node labels (SQL, .NET, JavaScript, ASP / VB6 / COM, ...). A node is counted under its own label's technology,
  an edge under the technology of its source node, an unresolved reference under the technology of the node it was found in.
  A parse error belongs to a file, not to a node, so it has no technology: parse errors are counted per adapter only.
"""
from __future__ import annotations

import sqlite3

from ..viewer.theme import OTHER, _technology
from ..schema_def import load_schema

NO_SOURCE = "(no source node)"


def _kinds_table(rows) -> dict:
    out: dict = {}
    for key, kind, n in rows:
        d = out.setdefault(key, {"total": 0, "by_kind": {}})
        d["total"] += n
        d["by_kind"][kind] = d["by_kind"].get(kind, 0) + n
    return {k: {"total": v["total"], "by_kind": dict(sorted(v["by_kind"].items()))} for k, v in sorted(out.items())}


def coverage_breakdown(con: sqlite3.Connection) -> dict:
    """`{"by_adapter": {producer: {nodes, edges, unresolved: {total, by_kind}, parse_errors}}, "by_technology": {technology: {nodes, edges, unresolved}}}`."""
    labels = load_schema().labels
    tech_of = {name: _technology(spec["prefix"])[0] for name, spec in labels.items()}

    def tech(label: str | None) -> str:
        return NO_SOURCE if label is None else tech_of.get(label, OTHER[0])

    nodes = dict(con.execute("SELECT p.name, COUNT(*) FROM nodes n JOIN producers p ON p.id = n.producer_id GROUP BY p.name").fetchall())
    edges = dict(con.execute("SELECT p.name, COUNT(*) FROM edges e JOIN producers p ON p.id = e.producer_id GROUP BY p.name").fetchall())
    errors = dict(con.execute("SELECT COALESCE(p.name, '?'), COUNT(*) FROM errors e LEFT JOIN producers p ON p.id = e.producer_id GROUP BY 1").fetchall())
    unresolved = _kinds_table(con.execute("SELECT COALESCE(p.name, '?'), COALESCE(u.kind, '?'), COUNT(*) FROM unresolved u LEFT JOIN producers p ON p.id = u.producer_id "
                                          "GROUP BY 1, 2").fetchall())
    names = sorted(set(nodes) | set(edges) | set(errors) | set(unresolved))
    by_adapter = {p: {"nodes": nodes.get(p, 0), "edges": edges.get(p, 0), "unresolved": unresolved.get(p, {"total": 0, "by_kind": {}}),
                      "parse_errors": errors.get(p, 0)} for p in names}

    t_nodes: dict[str, int] = {}
    for label, n in con.execute("SELECT l.name, COUNT(*) FROM nodes n JOIN labels l ON l.id = n.label_id GROUP BY l.name").fetchall():
        t_nodes[tech(label)] = t_nodes.get(tech(label), 0) + n
    t_edges: dict[str, int] = {}
    for label, n in con.execute("SELECT l.name, COUNT(*) FROM edges e JOIN nodes s ON s.id = e.src JOIN labels l ON l.id = s.label_id GROUP BY l.name").fetchall():
        t_edges[tech(label)] = t_edges.get(tech(label), 0) + n
    rows = [(tech(label), kind, n) for label, kind, n in con.execute(
        "SELECT l.name, COALESCE(u.kind, '?'), COUNT(*) FROM unresolved u LEFT JOIN nodes s ON s.id = u.src LEFT JOIN labels l ON l.id = s.label_id GROUP BY 1, 2").fetchall()]
    t_unres = _kinds_table(rows)
    techs = sorted(set(t_nodes) | set(t_edges) | set(t_unres))
    by_technology = {t: {"nodes": t_nodes.get(t, 0), "edges": t_edges.get(t, 0), "unresolved": t_unres.get(t, {"total": 0, "by_kind": {}})} for t in techs}
    return {"by_adapter": by_adapter, "by_technology": by_technology}
