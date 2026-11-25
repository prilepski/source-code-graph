"""Accuracy gate for the codegraph adapter: an adjudicated sample against the adapter on Dnn.Platform (needs codegraph installed).

Thresholds are PROPOSED values, to be confirmed by the project owner; the lower bound of the 95% Wilson interval is what is asserted.
Recall is a regression tripwire, not a quality bar: 10 methods are a small sample and the measured 0.78 has a lower bound near 0.58.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cg_gold  # noqa: E402

PRECISION_LOWER_BOUND = 0.90     # proposed; measured lower bound 0.96
RECALL_LOWER_BOUND = 0.50        # proposed tripwire; measured lower bound 0.58


def test_the_gold_file_is_well_formed():
    g = cg_gold.load_gold()
    s = g["precision"]["sample"]
    assert len(s) == 120 and len({(i["from"], i["rel"], i["to"]) for i in s}) == 120
    assert {i["label"] for i in s} == {"TP", "FP", "SKIP"} and sum(1 for i in s if i["label"] == "FP") == 25
    assert sum(g["precision"]["population"].values()) > 60000
    assert len(g["recall"]) == 10 and sum(len(r[k]) for r in g["recall"] for k in ("calls", "instantiates", "uses_type")) == 23


@pytest.mark.codegraph
@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["csharp_dotnet"])
def test_precision_and_recall_on_the_reviewed_sample(tech, corpus_verdict):
    r = cg_gold.run()
    p, q = r["precision"], r["recall"]
    assert r["rejected"] == 0
    assert p["lost_true_positives"] == [], (p["lost_true_positives"][:3], p["diagnostics"])
    assert p["wrong_still_claimed"] == [], p["wrong_still_claimed"][:3]               # every reviewed wrong edge is dropped or demoted below 0.5
    assert p["ci95"][0] >= PRECISION_LOWER_BOUND, p
    assert q["ci95"][0] >= RECALL_LOWER_BOUND, q
    assert q["found"] >= 18                                                           # the known misses are all missing type inference (see the report)
