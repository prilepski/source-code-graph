"""Assemble: merge every producer's JSONL, validate it, dedupe, reject what is wrong, and sort deterministically.

Rules (design doc section 4, principles 4 and 5):
  * every record is validated against the schema; invalid records are rejected, never repaired;
  * dangling edges (an endpoint that is not an assembled node) are rejected, never auto-created;
  * edges whose endpoint labels are not allowed for the relationship are rejected;
  * duplicate nodes merge (first producer in sorted file order wins; a different label is a conflict and is rejected);
  * output order is sorted, so the same inputs always give the same database.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import records
from .jsonl import JsonlError, read_jsonl
from .schema_def import Schema

NODE_FILE, EDGE_FILE, ERROR_FILE, UNRESOLVED_FILE = "nodes.jsonl", "edges.jsonl", "errors.jsonl", "unresolved.jsonl"


@dataclass
class Rejection:
    kind: str            # "node" | "edge" | "file"
    where: str           # path:line
    reason: str
    id: str = ""

    def as_dict(self) -> dict:
        return {"kind": self.kind, "where": self.where, "reason": self.reason, "id": self.id}


@dataclass
class Assembled:
    nodes: list[dict] = field(default_factory=list)
    edges: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    unresolved: list[dict] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    prop_conflicts: int = 0
    duplicate_nodes: int = 0
    duplicate_edges: int = 0

    def rejection_summary(self) -> dict[str, int]:
        c = Counter(f"{r.kind}: {r.reason.split(':')[0][:80]}" for r in self.rejections)
        return dict(sorted(c.items()))


def find_inputs(root: Path) -> list[Path]:
    """All producer output files under `root`, in a fixed order independent of the filesystem."""
    names = {NODE_FILE, EDGE_FILE, ERROR_FILE, UNRESOLVED_FILE}
    return sorted((p for p in Path(root).rglob("*.jsonl") if p.name in names), key=lambda p: p.as_posix())


def _canonical_node(rec: dict) -> dict:
    return {"type": "node", "id": rec["id"], "label": rec["label"], "props": dict(rec["props"]),
            "file": rec.get("file"), "line": rec.get("line"), "origin": rec.get("origin", "first-party"),
            "producer": rec["producer"]}


def _canonical_edge(rec: dict, include_snippets: bool) -> dict:
    ev = rec.get("evidence") or {}
    return {"rel": rec["rel"], "from": rec["from"], "to": rec["to"], "evidence_class": rec["evidence_class"],
            "confidence": float(rec["confidence"]), "producer": rec["producer"],
            "file": ev.get("file"), "line": ev.get("line"),
            "snippet": ev.get("snippet") if include_snippets else None,
            "model": rec.get("model"), "prompt_version": rec.get("prompt_version")}


def _edge_sort_key(e: dict):
    return (e["rel"], e["from"], e["to"], e["evidence_class"], e["producer"], e["file"] or "", e["line"] or 0,
            e["snippet"] or "", e["confidence"])


def assemble(files: Iterable[Path], schema: Schema, repos: Collection[str], include_snippets: bool = True,
             base: Path | None = None) -> Assembled:
    out = Assembled()
    nodes: dict[str, dict] = {}
    pending_edges: list[tuple[str, dict]] = []

    def shown_path(p: Path) -> str:
        try:
            return p.relative_to(base).as_posix() if base else p.as_posix()
        except ValueError:
            return p.as_posix()

    for path in files:
        try:
            lines = list(read_jsonl(path))
        except (JsonlError, OSError, UnicodeDecodeError) as e:
            out.rejections.append(Rejection("file", path.as_posix(), f"unreadable: {e}"))
            continue
        kind = path.name
        shown = shown_path(path)                                     # once per file: building a Path per record cost a quarter of this stage on a large graph
        for no, rec in lines:
            loc = f"{shown}:{no}"
            if kind == NODE_FILE:
                errs = records.validate_node(rec, schema, repos)
                if errs:
                    out.rejections.append(Rejection("node", loc, "invalid node: " + "; ".join(errs), str(rec.get("id", ""))))
                    continue
                node = _canonical_node(rec)
                old = nodes.get(node["id"])
                if old is None:
                    nodes[node["id"]] = node
                    continue
                out.duplicate_nodes += 1
                if old["label"] != node["label"]:
                    out.rejections.append(Rejection("node", loc, f"label conflict: {node['label']} vs {old['label']} (kept the first)", node["id"]))
                    continue
                for k, v in node["props"].items():
                    if k not in old["props"]:
                        old["props"][k] = v
                    elif old["props"][k] != v:
                        out.prop_conflicts += 1
                for k in ("file", "line"):
                    if old[k] is None and node[k] is not None:
                        old[k] = node[k]
            elif kind == EDGE_FILE:
                errs = records.validate_edge(rec, schema, repos)
                if errs:
                    out.rejections.append(Rejection("edge", loc, "invalid edge: " + "; ".join(errs), f"{rec.get('from')} -{rec.get('rel')}-> {rec.get('to')}"))
                    continue
                pending_edges.append((loc, _canonical_edge(rec, include_snippets)))
            elif kind == ERROR_FILE:
                out.errors.append(dict(rec))
            else:
                out.unresolved.append(dict(rec))

    seen: set[tuple] = set()
    for loc, e in pending_edges:
        label = f"{e['from']} -{e['rel']}-> {e['to']}"
        missing = [x for x in (e["from"], e["to"]) if x not in nodes]
        if missing:
            out.rejections.append(Rejection("edge", loc, f"dangling endpoint: {', '.join(missing)} is not a node", label))
            continue
        fl, tl = nodes[e["from"]]["label"], nodes[e["to"]]["label"]
        if not schema.endpoints_allowed(e["rel"], fl, tl):
            out.rejections.append(Rejection("edge", loc, f"endpoint labels not allowed for {e['rel']}: {fl} -> {tl}", label))
            continue
        key = _edge_key(e)
        if key in seen:
            out.duplicate_edges += 1
            continue
        seen.add(key)
        out.edges.append(e)

    out.nodes = [nodes[k] for k in sorted(nodes)]
    out.edges.sort(key=_edge_sort_key)
    out.errors.sort(key=lambda r: (str(r.get("producer", "")), str(r.get("file", "")), r.get("line") or 0, str(r.get("message", ""))))
    out.unresolved.sort(key=lambda r: (str(r.get("from", "")), str(r.get("text", "")), str(r.get("file", "")), r.get("line") or 0))
    return out


def _edge_key(e: dict) -> tuple:
    return tuple(sorted(e.items(), key=lambda kv: kv[0]))


class EdgeIndex:
    """What `add_edges` needs to know about the graph so far: the nodes by id and the edges already present. Building it reads every node and edge,
    so a caller that adds edges several times (the link stage runs five linkers) builds it once and passes it to each call. It is valid only while
    the nodes are not changed and every edge is added through `add_edges` with this index."""

    def __init__(self, data: Assembled):
        self.by_id = {n["id"]: n for n in data.nodes}
        self.seen = {_edge_key(e) for e in data.edges}


def add_edges(data: Assembled, raw_edges: Iterable[dict], schema: Schema, repos: Collection[str], include_snippets: bool = True,
              where: str = "linker", index: EdgeIndex | None = None) -> int:
    """Validate and add edges produced after assembly (by linkers) with exactly the rules the assembler applies: schema validation,
    no dangling endpoints, allowed endpoint labels, no duplicates. Returns the number added; the rest are recorded as rejections."""
    idx = index if index is not None else EdgeIndex(data)
    by_id, seen = idx.by_id, idx.seen
    added = 0
    for i, rec in enumerate(raw_edges, 1):
        label = f"{rec.get('from')} -{rec.get('rel')}-> {rec.get('to')}"
        errs = records.validate_edge(rec, schema, repos)
        if errs:
            data.rejections.append(Rejection("edge", f"{where}:{i}", "invalid edge: " + "; ".join(errs), label))
            continue
        e = _canonical_edge(rec, include_snippets)
        missing = [x for x in (e["from"], e["to"]) if x not in by_id]
        if missing:
            data.rejections.append(Rejection("edge", f"{where}:{i}", f"dangling endpoint: {', '.join(missing)} is not a node", label))
            continue
        fl, tl = by_id[e["from"]]["label"], by_id[e["to"]]["label"]
        if not schema.endpoints_allowed(e["rel"], fl, tl):
            data.rejections.append(Rejection("edge", f"{where}:{i}", f"endpoint labels not allowed for {e['rel']}: {fl} -> {tl}", label))
            continue
        key = _edge_key(e)
        if key in seen:
            data.duplicate_edges += 1
            continue
        seen.add(key)
        data.edges.append(e)
        added += 1
    data.edges.sort(key=_edge_sort_key)
    return added
