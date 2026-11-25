"""Accuracy of the codegraph adapter against an adjudicated sample (no oracle exists: codegraph itself is name-based).

    python cg_gold.py     (from tests/codegraph-eval, inside the project venv with codegraph installed; fetches the corpus on first use)

  precision  of the emitted edges: a stratified sample of 120 edges of the first run (ten strata, the risky ones over-sampled), each
             reviewed in its source context. The review found 25 wrong, which led to four policy changes; this file scores the
             adapter AFTER those changes, so an item the policy now drops counts as removed, not as correct.
  recall     of calls, instantiations and type uses that target repository code, in 10 methods read in full BEFORE looking at the
             tool's output (8 C#, 2 VB.NET; no JavaScript method was drawn, so JavaScript recall is unmeasured).
Both with Wilson 95% intervals; with samples this small, the lower bound is the number to trust. See designs/codegraph-accuracy.md.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import importlib.util

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("tsql_gold", HERE.parent / "tsql-eval" / "gold.py")
_tsql_gold = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_tsql_gold)
wilson = _tsql_gold.wilson                       # the same interval as the T-SQL gold set

GOLD = HERE / "gold" / "dnn-gold.json"
KEEP_CONFIDENCE = 0.5            # an edge below this is "weak": reported, but not counted as a claim
REL_OF = {"calls": "CALLS", "instantiates": "INSTANTIATES", "uses_type": "USES_TYPE"}


def load_gold() -> dict:
    return json.loads(GOLD.read_text(encoding="utf-8"))


def precision(edges: list[dict], gold: dict) -> dict:
    by_key = {(e["from"], e["rel"], e["to"]): e for e in edges}
    tp = fp = 0
    per: dict[str, list[int]] = {}
    lost_tp, kept_fp, weak_fp = [], [], []
    for it in gold["precision"]["sample"]:
        if it["label"] == "SKIP":
            continue
        e = by_key.get((it["from"], it["rel"], it["to"]))
        strong = e is not None and e["confidence"] >= KEEP_CONFIDENCE
        if it["label"] == "TP":
            if not strong:
                # say what happened instead: absent, weaker, or resolved to something else (needed to diagnose platform differences)
                tail = it["to"].rsplit(":", 1)[-1].rsplit(".", 1)[-1]
                others = sorted((x["rel"], x["to"].rsplit("/", 1)[-1], x["confidence"]) for (f, r, t), x in by_key.items()
                                if f == it["from"] and t.rsplit(":", 1)[-1].rsplit(".", 1)[-1] == tail)
                lost_tp.append((it["stratum"], it["from"], it["to"], "present at %s" % e["confidence"] if e else "absent", others[:4]))
            else:
                tp += 1
                per.setdefault(it["stratum"], [0, 0])[0] += 1
        else:
            if strong:
                fp += 1
                kept_fp.append((it["stratum"], it["from"], it["to"]))
                per.setdefault(it["stratum"], [0, 0])[1] += 1
            elif e is not None:
                weak_fp.append((it["stratum"], e["confidence"]))
    n = tp + fp
    lo, hi = wilson(tp, n)
    return {"claims": n, "correct": tp, "wrong": fp, "precision": tp / n if n else None, "ci95": (round(lo, 4), round(hi, 4)),
            "lost_true_positives": lost_tp, "wrong_still_claimed": kept_fp, "wrong_demoted_to_weak": weak_fp,
            "by_stratum": {k: f"{a}/{a + b}" for k, (a, b) in sorted(per.items())}}


def recall(nodes: list[dict], edges: list[dict], gold: dict) -> dict:
    by_fqn: dict[str, list[dict]] = {}
    for n in nodes:
        if n["label"] in ("DotnetMethod", "JsFunction"):
            by_fqn.setdefault(n["props"].get("fqn") or n["props"]["name"], []).append(n)
    fqn_of = {n["id"]: (n["props"].get("fqn") or n["props"]["name"]) for n in nodes}
    out: dict[str, list[dict]] = {}
    for e in edges:
        out.setdefault(e["from"], []).append(e)
    found = missed = 0
    misses = []
    for item in gold["recall"]:
        srcs = by_fqn.get(item["method"], [])
        if not srcs:
            missed += sum(len(item[k]) for k in REL_OF)
            misses.append((item["method"], "method not in the graph"))
            continue
        edges_out = [e for s in srcs for e in out.get(s["id"], []) if e["confidence"] >= KEEP_CONFIDENCE]
        for kind, rel in REL_OF.items():
            targets = [fqn_of.get(e["to"], "") for e in edges_out if e["rel"] == rel]
            for want in item[kind]:
                if any(t == want or t.endswith("." + want) for t in targets):
                    found += 1
                else:
                    missed += 1
                    misses.append((item["method"].rsplit(".", 1)[-1], f"{kind}: {want}"))
    n = found + missed
    lo, hi = wilson(found, n)
    return {"items": n, "found": found, "missed": misses, "recall": found / n if n else None, "ci95": (round(lo, 4), round(hi, 4))}


def diagnose(stage_db: Path, stage: Path, lost: list[tuple]) -> list[str]:
    """What codegraph itself recorded for each lost reviewed edge's source function (used to diagnose a platform difference)."""
    import sqlite3
    out = []
    if not stage_db.is_file():
        return ["no stage database kept"]
    con = sqlite3.connect(f"file:{stage_db.as_posix()}?mode=ro", uri=True)
    for item in lost:
        src = item[1]                                   # js:<repo>/<path>:<name>
        path, _, name = src[len("js:dnn/"):].rpartition(":")
        f = stage / path
        raw = f.read_bytes() if f.is_file() else b""
        info = {"file": path, "crlf": raw.count(b"\r\n"), "lf": raw.count(b"\n"), "bytes": len(raw)}
        ids = [r[0] for r in con.execute("select id from nodes where file_path=? and name=?", (path, name))]
        info["nodes"] = len(ids)
        for i in ids:
            info["edges"] = [tuple(r) for r in con.execute("select e.kind, t.name, t.file_path, e.line from edges e join nodes t on t.id=e.target where e.source=? and e.kind<>'contains' limit 12", (i,))]
            info["unresolved"] = [tuple(r) for r in con.execute("select reference_name, reference_kind, status, line from unresolved_refs where from_node_id=? limit 12", (i,))]
        info["imports_of_file"] = [tuple(r) for r in con.execute("select reference_name, status from unresolved_refs where file_path=? and reference_kind='imports' limit 8", (path,))]
        out.append(json.dumps(info, default=str))
    con.close()
    return out


def run() -> dict:
    sys.path.insert(0, str(HERE.parent / "corpora"))
    import fetch
    import os
    os.environ["LEGACY_GRAPH_KEEP_STAGE"] = "1"                 # so a missing reviewed edge can be diagnosed from codegraph's own database
    from legacy_graph import config, orchestrator
    from legacy_graph.jsonl import read_jsonl
    for tech in ("csharp_dotnet", "vbnet", "javascript"):                # the C#, VB.NET and JavaScript files of the same repository (additive)
        corpus = fetch.fetch_technology(tech)
    gold = load_gold()
    assert corpus.ref == gold["ref"], "the corpus is not at the commit the gold set was labelled on"
    with tempfile.TemporaryDirectory() as d:
        cfg = Path(d) / "config.json"
        cfg.write_text(json.dumps({"version": 1, "output": {"dir": str(Path(d) / "out"), "keep_intermediate": True},
                                   "repositories": [{"name": "dnn", "path": str(corpus.path)}],
                                   "adapters": [{"builtin": "project-build"}, {"builtin": "codegraph"}]}), encoding="utf-8")
        res = orchestrator.run_build(config.load_config(cfg))
        w = Path(d) / "out" / "work" / "adapters" / "codegraph" / "dnn"
        nodes = [r for _, r in read_jsonl(w / "nodes.jsonl")]
        edges = [r for _, r in read_jsonl(w / "edges.jsonl")]
        stats = json.loads((w / "stats.json").read_text(encoding="utf-8"))
        prec = precision(edges, gold)
        prec["diagnostics"] = diagnose(w / "stage" / ".codegraph" / "codegraph.db", w / "stage", prec["lost_true_positives"]) if prec["lost_true_positives"] else []
    return {"stats": stats, "precision": prec, "recall": recall(nodes, edges, gold), "rejected": len(res.assembled.rejections)}


if __name__ == "__main__":
    r = run()
    p, q = r["precision"], r["recall"]
    print(f"precision: {p['correct']}/{p['claims']} claimed reviewed edges are correct = {p['precision']:.3f}, 95% CI {p['ci95']}")
    print("  by stratum:", p["by_stratum"])
    print("  wrong but still claimed:", p["wrong_still_claimed"])
    print(f"  lost true positives: {len(p['lost_true_positives'])}; wrong edges demoted to weak: {len(p['wrong_demoted_to_weak'])}")
    print(f"recall: {q['found']}/{q['items']} = {q['recall']:.3f}, 95% CI {q['ci95']}")
    for m in q["missed"]:
        print("  missed:", m)
