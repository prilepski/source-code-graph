"""Linkers: the stage between assembly and loading that connects what adapters could only name (design doc section 8.1).

An adapter that sees `QueryForObject("GetAccount")`, `FROM dbo.Orders` inside an iBATIS statement or `Service="Acme.Svc.Orders"` in a .svc file
cannot create an edge: the other end is another adapter's node. It writes an `unresolved` record instead (`from`, `text`, `kind`, `file`,
`line`, `producer`; the kinds are listed in KINDS). Each linker takes the records of its kinds, resolves them against the complete node set
and returns edges; they go through the assembler's own validation (no dangling endpoints, allowed labels, no duplicates). What a linker
consumed leaves the `unresolved` table, so that table holds only references nobody could resolve, with a kind that says why.

Linkers are deterministic and never guess: a name with several possible targets stays unresolved (`*_ambiguous`), never picked at random.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable

from ..assemble import Assembled, EdgeIndex, add_edges
from ..schema_def import Schema

KINDS = {"ibatis_call", "sql_read", "sql_write", "sql_exec", "ibatis_type_ref", "service_implementation",
         "com_instantiate", "com_member_call"}


@dataclass
class Context:
    data: Assembled
    nodes: dict[str, dict]
    by_label: dict[str, list[dict]]
    include_snippets: bool = True


@dataclass
class Linked:
    edges: list[dict] = field(default_factory=list)
    consumed: set[int] = field(default_factory=set)               # indices into data.unresolved
    relabel: dict[int, str] = field(default_factory=dict)         # index -> new unresolved kind (ambiguous, ...)
    stats: Counter = field(default_factory=Counter)


Linker = Callable[[Context], Linked]


def edge(rel: str, src: str, dst: str, cls: str, conf: float, producer: str, file: str | None, line: int | None, snippet: str = "") -> dict:
    ev = {}
    if file:
        ev["file"] = file
    if line:
        ev["line"] = line
    if snippet:
        ev["snippet"] = snippet[:200]
    rec = {"type": "edge", "rel": rel, "from": src, "to": dst, "evidence_class": cls, "confidence": round(conf, 3), "producer": producer}
    if ev:
        rec["evidence"] = ev
    return rec


def run_linkers(data: Assembled, schema: Schema, repos, include_snippets: bool = True, linkers: list[tuple[str, Linker]] | None = None) -> dict:
    """Run the linkers in order and fold their results into `data`. Returns per-linker statistics."""
    from . import adosql, com, ibatis, services, web
    linkers = linkers if linkers is not None else [("ibatis", ibatis.link), ("services", services.link), ("com", com.link),
                                                   ("adosql", adosql.link), ("web", web.link)]
    out: dict[str, dict] = {}
    # Linkers add edges and settle unresolved references; they never add or remove a node, so the node lookups and the edge index are built once
    # for all of them (rebuilding both for each of five linkers was the largest part of this stage on a large graph).
    by_label: dict[str, list[dict]] = defaultdict(list)
    for n in data.nodes:
        by_label[n["label"]].append(n)
    nodes_by_id = {n["id"]: n for n in data.nodes}
    index = EdgeIndex(data)
    for name, fn in linkers:
        ctx = Context(data, nodes_by_id, by_label, include_snippets)
        res = fn(ctx)
        before = len(data.rejections)
        added = add_edges(data, res.edges, schema, repos, include_snippets, where=f"linker {name}", index=index)
        if res.consumed or res.relabel:
            kept = []
            for i, rec in enumerate(data.unresolved):
                if i in res.consumed:
                    continue
                if i in res.relabel:
                    rec = {**rec, "kind": res.relabel[i]}
                kept.append(rec)
            data.unresolved = kept
        s = dict(sorted(res.stats.items()))
        s.update({"edges_added": added, "edges_rejected": len(data.rejections) - before, "unresolved_consumed": len(res.consumed)})
        out[name] = s
    return out
