"""Accuracy of the iBATIS chain (caller -> statement -> procedure/table) on SqlBatis, against an adjudicated sample.

    python ibatis_gold.py    (from tests/ibatis-eval, inside the project venv with codegraph installed; fetches the corpus on first use)

  calls     EVERY caller -> statement edge is audited mechanically against the C# line it cites (receiver `sqlMap`, an iBATIS call, the literal
            names the statement). That is a population audit, not a sample.
  links     a seeded sample of statement -> table/procedure edges (all 13 EXECUTES, 25 of 196 READS, 20 of 41 WRITES), each reviewed against the
            statement text and the script that defines the object.
  chains    all 19 caller -> statement -> procedure chains, each read end to end (caller line, statement element, procedure definition).
  recall    call sites found by an independent regex over the C# files, and `<procedure>` statements, against what the graph has.
See designs/ibatis-accuracy.md for the method, the numbers and the limits.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("tsql_gold", HERE.parent / "tsql-eval" / "gold.py")
_tsql_gold = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_tsql_gold)
wilson = _tsql_gold.wilson

GOLD = HERE / "gold" / "sqlbatis-gold.json"
KEEP_CONFIDENCE = 0.5
CALL = re.compile(r"\b(\w+)\s*\.\s*(Query\w+|Insert|Update|Delete)\s*(?:<[^>]*>)?\s*\(\s*\"([^\"]+)\"")


def load_gold() -> dict:
    return json.loads(GOLD.read_text(encoding="utf-8"))


def build(corpus_path: Path, out: Path):
    from legacy_graph import config, orchestrator
    cfg = out / "config.json"
    cfg.write_text(json.dumps({"version": 1, "output": {"dir": str(out / "out"), "keep_intermediate": True},
                               "repositories": [{"name": "sb", "path": str(corpus_path)}],
                               "adapters": [{"builtin": "project-build"}, {"builtin": "tsql"}, {"builtin": "xml"}, {"builtin": "codegraph"}]}),
                   encoding="utf-8")
    return orchestrator.run_build(config.load_config(cfg))


def _rows(res, sql, *a):
    from legacy_graph import loader
    con = loader.open_readonly(res.layout.db)
    try:
        return con.execute(sql, a).fetchall()
    finally:
        con.close()


def _line(corpus: Path, evidence_file: str, line: int) -> str:
    p = corpus / evidence_file.split("/", 1)[1]
    return p.read_text(encoding="utf-8-sig", errors="replace").splitlines()[line - 1]


def audit_calls(res, corpus: Path) -> dict:
    bad, n = [], 0
    for src, dst, f, ln in _rows(res, "SELECT src_key, dst_key, file, line FROM v_edges_named WHERE rel='CALLS' AND dst_key LIKE 'ibatis:%'"):
        n += 1
        text = _line(corpus, f, ln)
        ok = any(m.group(1) == "sqlMap" and m.group(3).split(".")[-1] == dst.rsplit(".", 1)[-1] for m in CALL.finditer(text))
        if not ok:
            bad.append((src, dst, f, ln, text.strip()[:100]))
    return {"edges": n, "wrong": bad}


def score_links(res, gold: dict) -> dict:
    have = {(a, r, b): c for a, r, b, c in _rows(res, "SELECT src_key, rel, dst_key, confidence FROM v_edges_named")}
    sample = gold["links_sample"] + gold["calls_sample"]
    lost = [(i["from"], i["rel"], i["to"]) for i in sample if have.get((i["from"], i["rel"], i["to"]), 0) < KEEP_CONFIDENCE]
    tp = len(sample) - len(lost)
    return {"n": len(sample), "tp": tp, "lost": lost, "ci95": wilson(tp, len(sample))}


def score_chains(res, gold: dict) -> dict:
    have = set(_rows(res, "SELECT c.src_key, c.dst_key, e.dst_key FROM v_edges_named c JOIN v_edges_named e ON e.src_key=c.dst_key AND e.rel='EXECUTES' WHERE c.rel='CALLS'"))
    want = {(c["caller"], c["statement"], c["procedure"]) for c in gold["chains"]}
    return {"expected": len(want), "found": len(want & have), "missing": sorted(want - have), "extra": sorted(have - want)}


def score_recall(res, corpus: Path, gold: dict) -> dict:
    sites: dict[tuple[str, str], list[int]] = {}
    for p in sorted(corpus.rglob("*.cs")):
        rel = p.relative_to(corpus).as_posix()
        for i, text in enumerate(p.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
            for m in CALL.finditer(text):
                sites.setdefault((rel, m.group(3).split(".")[-1]), []).append(i)
    linked = {(f.split("/", 1)[1], d.rsplit(".", 1)[-1]) for f, d in _rows(res, "SELECT file, dst_key FROM v_edges_named WHERE rel='CALLS' AND dst_key LIKE 'ibatis:%'")}
    missing = sorted({k[1] for k in sites if k not in linked})
    execs = {s for (s,) in _rows(res, "SELECT src_key FROM v_edges_named WHERE rel='EXECUTES' AND src_key LIKE 'ibatis:%'")}
    procs = set()
    for p in corpus.rglob("*.xml"):
        t = p.read_text(encoding="utf-8-sig", errors="replace")
        ns = re.search(r'<sqlMap[^>]*namespace="([^"]+)"', t)
        if ns:
            procs |= {"ibatis:" + ns.group(1) + "." + m.group(1) for m in re.finditer(r'<procedure\s+id="([^"]+)"', t)}
    return {"pairs": len(sites), "linked": len(sites) - len(missing), "unlinked": missing,
            "procedure_statements": len(procs), "with_executes": len(procs & execs), "without": sorted(p[len("ibatis:"):] for p in procs - execs)}


def run() -> dict:
    sys.path.insert(0, str(HERE.parent / "corpora"))
    import fetch
    c = fetch.fetch_technology("xml_ibatis")
    gold = load_gold()
    with tempfile.TemporaryDirectory() as tmp:
        res = build(c.path, Path(tmp))
        out = {"rejected": len(res.assembled.rejections), "calls": audit_calls(res, c.path), "links": score_links(res, gold),
               "chains": score_chains(res, gold), "recall": score_recall(res, c.path, gold)}
        del res
    return out


if __name__ == "__main__":
    print(json.dumps(run(), indent=1, default=str))
