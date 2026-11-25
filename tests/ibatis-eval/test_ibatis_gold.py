"""Phase 5 exit gate: iBATIS-to-procedure-to-caller chains verified end to end on SqlBatis (needs codegraph installed).

Thresholds are PROPOSED values, to be confirmed by the project owner; the lower bound of the 95% Wilson interval is what is asserted.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ibatis_gold  # noqa: E402

PRECISION_LOWER_BOUND = 0.90     # proposed; measured lower bound about 0.96 (103 of 103)


def test_the_gold_file_is_well_formed():
    g = ibatis_gold.load_gold()
    assert len(g["calls_sample"]) == 45 and len(g["links_sample"]) == 58 and len(g["chains"]) == 19
    keys = [(i["from"], i["rel"], i["to"]) for i in g["calls_sample"] + g["links_sample"]]
    assert len(set(keys)) == len(keys) == 103 and all(i["label"] == "TP" for i in g["calls_sample"] + g["links_sample"])
    assert sum(1 for c in g["chains"] if c["provider_variant_caveat"]) == 4
    assert g["population"] == {"CALLS": 538, "EXECUTES": 13, "READS": 196, "WRITES": 41}


@pytest.mark.codegraph
@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["xml_ibatis"])
def test_chains_precision_and_recall_on_sqlbatis(tech, corpus_verdict):
    r = ibatis_gold.run()
    assert r["rejected"] == 0
    assert r["calls"]["wrong"] == [] and r["calls"]["edges"] >= 500                      # every caller edge cites a real sqlMap call naming the statement
    assert r["links"]["lost"] == [] and r["links"]["ci95"][0] >= PRECISION_LOWER_BOUND, r["links"]
    assert r["chains"]["missing"] == [] and r["chains"]["extra"] == [], r["chains"]      # all 19 chains, and no chain nobody has read
    rc = r["recall"]
    assert rc["unlinked"] == ["ComplexMap", "GetAccountJIRA45", "InsertComplexAccountViaInlineDefaultNull"]   # same id in two namespaces: never guessed
    assert rc["linked"] >= 351 and rc["pairs"] == 354
    assert rc["procedure_statements"] == 15 and rc["with_executes"] == 13
    assert rc["without"] == ["Account.GetAccountViaStoredProcRefCursor", "Account.GetAllAccountsViaStoredProcRefCursor"]   # Oracle packages, not in the repository
