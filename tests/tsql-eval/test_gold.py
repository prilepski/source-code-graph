"""Accuracy gate: the adjudicated gold set (tests/tsql-eval/gold) against the tsql adapter on WideWorldImporters.

Thresholds are PROPOSED values (design doc, Phase 3 exit: "the agreed threshold"): they are to be confirmed or changed by the project
owner. The lower bound of the 95% Wilson interval is what is asserted, so a small sample cannot flatter the result.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gold  # noqa: E402
from legacy_graph.adapters.tsql import fluff  # noqa: E402

PRECISION_LOWER_BOUND = 0.95     # proposed
RECALL_LOWER_BOUND = 0.90        # proposed


def test_wilson_interval_matches_known_values():
    lo, hi = gold.wilson(10, 10)
    assert round(lo, 4) == 0.7225 and hi == 1.0
    lo, hi = gold.wilson(0, 10)
    assert lo == 0.0 and round(hi, 4) == 0.2775
    lo, hi = gold.wilson(50, 100)
    assert round(lo, 4) == 0.4038 and round(hi, 4) == 0.5962
    assert gold.wilson(0, 0) == (0.0, 1.0)
    lo, _ = gold.wilson(168, 168)
    assert lo > 0.97 and math.isclose(gold.wilson(1, 2)[0] + gold.wilson(1, 2)[1], 1.0)


def test_the_gold_file_is_well_formed():
    g = gold.load_gold()
    assert g["corpus"] == "tsql_ssdt" and g["configuration"].startswith("scanner only")
    s = g["precision"]["sample"]
    assert len(s) == 120 and len({(i["from"], i["rel"], i["to"]) for i in s}) == 120
    assert {i["label"] for i in s + g["precision"]["exhaustive"]} <= {"TP", "FP"}
    assert sum(g["precision"]["population"].values()) == 681
    assert len(g["recall"]) == 18 and all(r["file"].startswith("samples/") for r in g["recall"])
    assert sum(len(r.get(k, [])) for r in g["recall"] for k in ("reads", "writes", "executes", "defines")) == 52


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_precision_and_recall_meet_the_proposed_thresholds_scanner_only(tech, corpus_verdict):
    r = gold.run("off", workers=1)
    p, q = r["precision"], r["recall"]
    assert p["lost_true_positives"] == [], p["lost_true_positives"][:5]
    assert p["ci95"][0] >= PRECISION_LOWER_BOUND, p
    assert q["missed"] == [], q["missed"]
    assert q["ci95"][0] >= RECALL_LOWER_BOUND, q


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
@pytest.mark.skipif(not fluff.available(), reason="sqlfluff (extra tsql-parser) is not installed")
def test_adding_sqlfluff_loses_no_reviewed_edge_and_no_recall(tech, corpus_verdict):
    r = gold.run("auto", workers=2)
    assert r["precision"]["lost_true_positives"] == []
    assert r["recall"]["missed"] == [] and r["precision"]["ci95"][0] >= PRECISION_LOWER_BOUND
