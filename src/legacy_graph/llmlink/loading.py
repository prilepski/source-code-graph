"""Guardrails and loading (design doc 8.2): turn stored verdicts and reviewer decisions into `LIKELY_*` edges, through the assembler's own `add_edges`.

An edge is created only when ALL of this holds:

  * the verdict names one of the candidates in its request, with a valid response, at or above `llm.threshold` (below, `ambiguous`, `none` and errors
    go to the review queue, never into the graph);
  * both endpoints exist in the node inventory (otherwise the edge is dropped and counted; `endpoints_exist` is the rule, and a test breaks it on
    purpose to prove the suite notices);
  * no reviewer decision overrides it: an approval REPLACES the model's verdict for that reference (the edge is the approved one, producer
    `llm-review@1`, confidence `llm.approved_confidence`); a rejection suppresses it;
  * the relationship is a `LIKELY_*` type the schema allows between those two labels (`LIKELY_CALLS`, else `LIKELY_DEPENDS_ON`);
  * `add_edges` validates it again: `evidence_class` llm, `model`, `prompt_version`, confidence, no dangling endpoint.

Loading never calls a model: it replays what is stored in `<output.dir>/llm/` (verdicts and decisions). `replay_into` is what a build does when
`llm.enabled` is true; `apply_to_database` does the same to an already built database (read it, drop the llm edges, add the current ones, write it
again with the real loader), so the result is byte-for-byte what a full rebuild with the same stored files gives.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Collection, Iterable
from pathlib import Path

from ..assemble import Assembled, _edge_sort_key, add_edges
from ..loader import build_database
from ..output import atomic_write_text
from ..query.db import GraphStore
from ..schema_def import Schema
from .model import FAMILIES, KIND_FAMILY, PROMPT_VERSION, PRODUCER_AUTO, PRODUCER_REVIEWED, ref_id
from .queue import bucket_of, decision_state, index_decisions, load_decisions, load_verdicts
from .settings import LlmCfg

MAX_SNIPPET = 200


def endpoints_exist(nodes: Collection[str] | dict, src: str, dst: str) -> bool:
    """The guardrail: both endpoints must be in the node inventory."""
    return src in nodes and dst in nodes


def pick_rel(schema: Schema, family: str, from_label: str, to_label: str) -> str | None:
    """The LIKELY_* type for this pair: the family's own, else the generic one; None when the schema allows neither between these labels."""
    preferred = FAMILIES[family].rel if family in FAMILIES else "LIKELY_DEPENDS_ON"
    for rel in dict.fromkeys((preferred, "LIKELY_CALLS", "LIKELY_DEPENDS_ON")):
        if rel in schema.rels and schema.rels[rel].llm_only and schema.endpoints_allowed(rel, from_label, to_label):
            return rel
    return None


def _edge(rel: str, src: str, dst: str, conf: float, producer: str, file, line, evidence: str, model: str, prompt_version: str) -> dict:
    ev: dict = {}
    if file:
        ev["file"] = file
    if line:
        ev["line"] = int(line)
    if evidence:
        ev["snippet"] = evidence[:MAX_SNIPPET]
    rec = {"type": "edge", "rel": rel, "from": src, "to": dst, "evidence_class": "llm", "confidence": round(float(conf), 3), "producer": producer,
           "model": model, "prompt_version": prompt_version}
    if ev:
        rec["evidence"] = ev
    return rec


def desired_edges(verdicts: list[dict], decisions: list[dict], cfg: LlmCfg, labels: dict[str, str], schema: Schema,
                  current_refs: Collection[str] | None = None) -> tuple[list[dict], dict]:
    """The edges the stored verdicts and decisions ask for, and a report. `labels` maps every node id to its label (the node inventory);
    `current_refs`, when given, is the set of reference ids that exist in the graph being built: a model verdict whose reference is gone is stale
    and is not loaded (an approval stays: a person made it)."""
    rep: Counter = Counter()
    idx = index_decisions(decisions)
    best: dict[tuple, tuple[int, dict]] = {}

    def offer(rank: int, e: dict) -> None:
        k = (e["rel"], e["from"], e["to"])
        if k not in best or (rank, e["confidence"]) > (best[k][0], best[k][1]["confidence"]):
            best[k] = (rank, e)

    for d in decisions:
        if d.get("action") != "approve" or not d.get("to"):
            continue
        if not endpoints_exist(labels, d["from"], d["to"]):
            rep["dropped_missing_endpoint"] += 1
            continue
        rel = pick_rel(schema, d.get("family", ""), labels[d["from"]], labels[d["to"]])
        if rel is None:
            rep["dropped_labels_not_allowed"] += 1
            continue
        offer(1, _edge(rel, d["from"], d["to"], cfg.approved_confidence, PRODUCER_REVIEWED, d.get("file"), d.get("line"), d.get("evidence", ""),
                       d["model"], d["prompt_version"]))
        rep["approved_loaded"] += 1
    for v in verdicts:
        b = bucket_of(v, cfg.threshold, cfg.threshold_model)
        if b is not None:
            rep[f"queued_{b}"] += 1
            continue
        state = decision_state(v, idx)
        if state != "open":
            rep[f"suppressed_by_{'approval' if state == 'approved' else 'rejection'}"] += 1
            continue
        if current_refs is not None and v["id"] not in current_refs:
            rep["stale_reference"] += 1
            continue
        src, dst = v["from"], v["choice"]
        if not endpoints_exist(labels, src, dst):
            rep["dropped_missing_endpoint"] += 1
            continue
        rel = pick_rel(schema, v["family"], labels[src], labels[dst])
        if rel is None:
            rep["dropped_labels_not_allowed"] += 1
            continue
        offer(0, _edge(rel, src, dst, v["confidence"], PRODUCER_AUTO, v.get("file"), v.get("line"), v.get("evidence", ""), v["model"], v["prompt_version"]))
        rep["auto_loaded"] += 1
    edges = [best[k][1] for k in sorted(best)]
    rep["edges"] = len(edges)
    return edges, dict(sorted(rep.items()))


def current_reference_ids(unresolved: Iterable[dict]) -> set[str]:
    """Ids of the references in an assembled graph's unresolved records (those of a kind this package extracts)."""
    return {ref_id(u["from"], u["kind"], (u.get("text") or "").strip()) for u in unresolved
            if u.get("from") and u.get("kind") in KIND_FAMILY and (u.get("text") or "").strip()}


def replay_into(data: Assembled, schema: Schema, repos: Collection[str], cfg: LlmCfg, out_dir: Path, include_snippets: bool = True) -> dict:
    """Add the LIKELY_* edges of the stored verdicts and decisions to an assembled graph (the build's `llm` stage). Returns statistics."""
    verdicts, decisions = load_verdicts(out_dir), load_decisions(out_dir)
    labels = {n["id"]: n["label"] for n in data.nodes}
    edges, rep = desired_edges(verdicts, decisions, cfg, labels, schema, current_reference_ids(data.unresolved))
    before = len(data.rejections)
    added = add_edges(data, edges, schema, repos, include_snippets, where="llm-linker")
    rep.update({"edges_added": added, "edges_rejected": len(data.rejections) - before, "verdicts": len(verdicts), "decisions": len(decisions)})
    return dict(sorted(rep.items()))


# ---------------------------------------------------------------------------------------------------------- apply to a built database
def database_to_assembled(db_path: Path) -> tuple[Assembled, dict]:
    """The records of a built database, as the loader would receive them (read-only). Returns (data, meta) where meta holds `include_snippets`."""
    store = GraphStore(db_path)
    data = Assembled()
    with store.raw_connection() as con:
        con.row_factory = sqlite3.Row
        for r in con.execute("SELECT * FROM v_nodes ORDER BY key"):
            props = json.loads(r["props"]) if r["props"] else {}
            data.nodes.append({"id": r["key"], "label": r["label"], "props": {"name": r["name"], **props}, "file": r["file"], "line": r["line"],
                               "origin": r["origin"], "producer": r["producer"]})
        for r in con.execute(
                "SELECT a.key AS src, b.key AS dst, t.name AS rel, c.name AS ec, e.confidence, f.path AS file, e.line, e.snippet, p.name AS producer, "
                "m.name AS model, e.prompt_version FROM edges e JOIN nodes a ON a.id = e.src JOIN nodes b ON b.id = e.dst "
                "JOIN rel_types t ON t.id = e.rel_id JOIN evidence_classes c ON c.id = e.evidence_class_id JOIN producers p ON p.id = e.producer_id "
                "LEFT JOIN files f ON f.id = e.file_id LEFT JOIN models m ON m.id = e.model_id ORDER BY e.rowid"):
            data.edges.append({"rel": r["rel"], "from": r["src"], "to": r["dst"], "evidence_class": r["ec"], "confidence": r["confidence"],
                               "producer": r["producer"], "file": r["file"], "line": r["line"], "snippet": r["snippet"], "model": r["model"],
                               "prompt_version": r["prompt_version"]})
        for r in con.execute("SELECT n.key AS src, u.ref_text, u.kind, f.path AS file, u.line, p.name AS producer FROM unresolved u "
                             "LEFT JOIN nodes n ON n.id = u.src LEFT JOIN files f ON f.id = u.file_id LEFT JOIN producers p ON p.id = u.producer_id ORDER BY u.id"):
            rec = {"from": r["src"], "text": r["ref_text"], "kind": r["kind"], "file": r["file"], "line": r["line"]}
            if r["producer"] is not None:
                rec["producer"] = r["producer"]
            data.unresolved.append(rec)
        for r in con.execute("SELECT f.path AS file, e.line, e.message, p.name AS producer FROM errors e LEFT JOIN files f ON f.id = e.file_id "
                             "LEFT JOIN producers p ON p.id = e.producer_id ORDER BY e.id"):
            rec = {"file": r["file"], "line": r["line"], "message": r["message"]}
            if r["producer"] is not None:
                rec["producer"] = r["producer"]
            data.errors.append(rec)
        meta = {k: v for k, v in con.execute("SELECT key, value FROM meta") if k == "include_snippets"}
        repos = json.loads(con.execute("SELECT value FROM meta WHERE key='repos'").fetchone()[0])
    data.edges.sort(key=_edge_sort_key)
    meta["repos"] = repos
    return data, meta


def apply_to_database(out_dir: Path, cfg: LlmCfg, schema: Schema) -> dict:
    """Make the built database at `<out_dir>/db/codegraph.sqlite` carry the current LIKELY_* edges: read it, remove every llm edge, add the ones the
    stored verdicts and decisions ask for, write it again with the real loader, and update the manifest's counts. Idempotent."""
    out_dir = Path(out_dir)
    db_path = out_dir / "db" / "codegraph.sqlite"
    data, meta = database_to_assembled(db_path)
    repos = meta.pop("repos")
    removed = len([e for e in data.edges if e["evidence_class"] == "llm"])
    data.edges = [e for e in data.edges if e["evidence_class"] != "llm"]
    rep = replay_into(data, schema, repos, cfg, out_dir, include_snippets=meta.get("include_snippets", "true") == "true")
    try:
        stats = build_database(db_path, data, schema, repos, meta)
    except OSError as e:
        raise RuntimeError(f"cannot replace {db_path}: {e.strerror or e}. Close any program that has the database open (the MCP server opens it per call, "
                           f"a database browser keeps it open) and run the command again.") from None
    manifest = out_dir / "manifest.json"
    if manifest.is_file():
        m = json.loads(manifest.read_text(encoding="utf-8"))
        m.setdefault("counts", {}).update({"edges": stats.edges, "nodes": stats.nodes, "unresolved": stats.unresolved})
        m.setdefault("db", {}).update({"size_bytes": stats.size_bytes, "content_hash": stats.content_hash})
        models = sorted({v["model"] for v in load_verdicts(out_dir)})
        m["llm"] = {"edges": rep.get("edges", 0), "model": models[0] if len(models) == 1 else (", ".join(models) or cfg.model), "models": models,
                    "threshold_model": cfg.threshold_model, "prompt_version": PROMPT_VERSION}
        atomic_write_text(manifest, json.dumps(m, indent=2, sort_keys=True) + "\n")
    rep.update({"llm_edges_removed_before": removed, "content_hash": stats.content_hash})
    models = sorted({v["model"] for v in load_verdicts(out_dir)})
    rep["verdict_models"] = models                                  # which model(s) decided; `queued_uncalibrated` counts picks the threshold was not applied to
    return rep
