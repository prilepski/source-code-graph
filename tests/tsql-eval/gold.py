"""Accuracy of the tsql adapter against an adjudicated gold set (no SQL Server oracle exists in this project).

    python gold.py [--parser off|auto]       (from tests/tsql-eval, inside the project venv; fetches the corpus on first use)

Two independent measurements on WideWorldImporters (see gold/README.md for how the labels were made and their limits):
  precision  of the emitted READS / WRITES / EXECUTES edges: a stratified sample of 120 edges, each reviewed in its source context,
             plus every alias-derived write and every function call (48 edges) reviewed exhaustively
  recall     of 18 files read in full BEFORE looking at the tool's output: every object they define, every reference they make,
             every foreign key, every history table and the number of columns of each table
Both are reported with Wilson 95% intervals. Small samples give wide intervals: the number to trust is the lower bound.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GOLD = HERE / "gold" / "wwi-gold.json"
WWI_ROOT = "samples/databases/wide-world-importers"    # the corpus tree is shared with other technologies: run on this subtree only
KIND = {"READS": "reads", "WRITES": "writes", "EXECUTES": "executes"}
LABEL_KIND = {"Table": "table", "View": "view", "StoredProcedure": "proc", "Function": "func", "Trigger": "trigger"}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for k successes in n trials."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def load_gold() -> dict:
    return json.loads(GOLD.read_text(encoding="utf-8"))


def _short(node_id: str) -> str:
    """`sqltable:db.schema.name` -> `schema.name` (case-folded already)."""
    return node_id.split(":", 1)[1].split(".", 1)[1]


def precision(edges: list[dict], gold: dict) -> dict:
    present = {(e["from"], e["rel"], e["to"]) for e in edges}
    items = {(i["from"], i["rel"], i["to"]): i for i in gold["precision"]["sample"] + gold["precision"]["exhaustive"]}
    still = [k for k in items if k in present]
    gone = [k for k in items if k not in present]
    tp_present = sum(1 for k in still if items[k]["label"] == "TP")
    fp_present = sum(1 for k in still if items[k]["label"] == "FP")
    n = tp_present + fp_present
    lo, hi = wilson(tp_present, n)
    return {"reviewed_edges": len(items), "still_emitted": len(still), "no_longer_emitted": gone, "true_positives": tp_present,
            "false_positives": fp_present, "precision": tp_present / n if n else None, "ci95": (round(lo, 4), round(hi, 4)),
            "lost_true_positives": [k for k in gone if items[k]["label"] == "TP"]}


def recall(nodes: list[dict], edges: list[dict], gold: dict, repo: str = "wwi") -> dict:
    by_file: dict[str, list[dict]] = {}
    for n in nodes:
        if n.get("file"):
            by_file.setdefault(n["file"], []).append(n)
    cols_by_table: dict[str, int] = {}
    for n in nodes:
        if n["label"] == "Column":
            t = n["id"].rsplit(".", 1)[0].replace("sqlcol:", "sqltable:")
            cols_by_table[t] = cols_by_table.get(t, 0) + 1
    out_edges: dict[str, list[dict]] = {}
    for e in edges:
        out_edges.setdefault(e["from"], []).append(e)
    found = missed = 0
    misses, per_kind = [], {}
    for item in gold["recall"]:
        f = f"{repo}/{item['file'].removeprefix(WWI_ROOT + '/')}"
        defs = [n for n in by_file.get(f, []) if n["label"] in LABEL_KIND]
        have_defs = {f"{LABEL_KIND[n['label']]}:{_short(n['id'])}" for n in defs}
        srcs = {n["id"] for n in defs} | {f"file:{f}"}
        have = {"reads": set(), "writes": set(), "executes": set()}
        for s in srcs:
            for e in out_edges.get(s, []):
                if e["rel"] in KIND:
                    have[KIND[e["rel"]]].add(_short(e["to"]))
        checks = [("defines", d, d in have_defs) for d in item.get("defines", [])]
        for kind in ("reads", "writes", "executes"):
            checks += [(kind, t, t in have[kind]) for t in item.get(kind, [])]
        for table in [n for n in defs if n["label"] == "Table"]:
            t_id = table["id"]
            fk_have = {(_short(e["from"]).rsplit(".", 1)[1], _short(e["to"]).rsplit(".", 1)[0], _short(e["to"]).rsplit(".", 1)[1])
                       for e in edges if e["rel"] == "FOREIGN_KEY_TO" and e["from"].startswith("sqlcol:") and e["from"].startswith(t_id.replace("sqltable:", "sqlcol:") + ".")}
            checks += [("foreign_key", "/".join(fk), tuple(fk) in fk_have) for fk in item.get("foreign_keys", [])]
            if "history" in item:
                hist = {_short(e["to"]) for e in out_edges.get(t_id, []) if e["rel"] == "DEPENDS_ON"}
                checks.append(("history_table", item["history"], item["history"] in hist))
            if "columns" in item:
                checks.append(("column_count", f"{item['columns']}", cols_by_table.get(t_id, 0) == item["columns"]))
        for kind, what, ok in checks:
            per_kind.setdefault(kind, [0, 0])
            per_kind[kind][1] += 1
            if ok:
                found += 1
                per_kind[kind][0] += 1
            else:
                missed += 1
                misses.append((item["file"].rsplit("/", 1)[-1], kind, what))
    n = found + missed
    lo, hi = wilson(found, n)
    return {"items": n, "found": found, "missed": misses, "recall": found / n if n else None, "ci95": (round(lo, 4), round(hi, 4)),
            "by_kind": {k: f"{a}/{b}" for k, (a, b) in sorted(per_kind.items())}}


def run(parser: str = "off", workers: int = 4) -> dict:
    sys.path.insert(0, str(HERE.parent / "corpora"))
    import fetch
    import tempfile
    from legacy_graph.adapters.tsql import adapter
    from legacy_graph.jsonl import read_jsonl
    corpus = fetch.fetch_technology("tsql_ssdt")
    gold = load_gold()
    assert corpus.ref == gold["ref"], "the corpus is not at the commit the gold set was labelled on"
    with tempfile.TemporaryDirectory() as d:
        stats = adapter.run("wwi", corpus.path / WWI_ROOT, Path(d), parser=parser, workers=workers)
        nodes = [r for _, r in read_jsonl(Path(d) / "nodes.jsonl")]
        edges = [r for _, r in read_jsonl(Path(d) / "edges.jsonl")]
    return {"stats": stats, "precision": precision(edges, gold), "recall": recall(nodes, edges, gold)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--parser", default="off", choices=("off", "auto"))
    a = ap.parse_args()
    r = run(a.parser)
    p, q = r["precision"], r["recall"]
    print(f"configuration: parser {a.parser}")
    print(f"precision: {p['true_positives']}/{p['true_positives'] + p['false_positives']} reviewed edges are correct "
          f"= {p['precision']:.3f}, 95% CI {p['ci95']}; lost: {len(p['lost_true_positives'])}")
    print(f"recall:    {q['found']}/{q['items']} items found = {q['recall']:.3f}, 95% CI {q['ci95']}")
    print("by kind:", q["by_kind"])
    for m in q["missed"]:
        print("  missed:", m)
