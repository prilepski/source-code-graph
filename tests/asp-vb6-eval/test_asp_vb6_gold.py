"""Phase 7 exit gate: ASP page -> COM -> VB6 class -> SQL chains, audits, recall and the adjudicated sample (designs/asp-vb6-accuracy.md).

Thresholds are PROPOSED values, to be confirmed by the project owner; the lower bound of the 95% Wilson interval is what is asserted.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import asp_vb6_gold as gold  # noqa: E402

PRECISION_LOWER_BOUND = 0.90          # proposed; measured lower bound 0.982 (210 of 210)


def test_the_gold_file_is_well_formed():
    g = gold.load_gold()
    items = g["items"]
    keys = [gold.item_key(i) for i in items]
    assert len(items) == 210 and len(set(keys)) == 210 and all(i["label"] in ("TP", "FP") for i in items)
    assert g["adjudicator"].startswith("AI assistant") and "NOT reviewed by a human" in g["adjudicator"]
    per = {}
    for i in items:
        per[(i["corpus"], i["stratum"])] = per.get((i["corpus"], i["stratum"]), 0) + 1
    assert per == {("qs", "call_by_name"): 30, ("qs", "call_by_receiver"): 25, ("qs", "instantiates_class"): 15, ("qs", "page_reference"): 10,
                   ("qs", "sql_record"): 30, ("qs", "call_by_name_declared_elsewhere"): 15, ("vb", "call_by_name"): 30, ("vb", "call_by_receiver"): 20,
                   ("vb", "instantiates_class"): 10, ("vb", "call_by_name_declared_elsewhere"): 10, ("vb", "call_global_member"): 15}
    chains = g["chains"]
    assert len(chains) == 22 and sum(1 for c in chains if c["source"].startswith("synthetic")) == 12 and all(c["label"] == "TP" for c in chains)


def test_the_synthetic_chain_lab_resolves_what_it_should_and_refuses_what_it_cannot(tmp_path):
    """42 generated chains in 7 ASP styles x 7 SQL styles. Expected by construction: a late-bound ProgID and a method the class does not have
    are not followed to the procedure, and a table name built at run time yields no SQL edge."""
    lab = gold.run_chain_lab(tmp_path)
    assert lab["rejected"] == 0 and lab["wrong"] == [] and lab["refused_but_should_resolve"] == []
    assert lab["expected_to_resolve"] == lab["resolved"] == 20 and lab["refused_as_documented"] == 22
    assert lab["unresolved_kinds"] == {"late_bound_createobject": 6, "progid_not_found": 6}        # the 6 late-bound pages; the 6 `Other.Thing` shadows


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["classic_asp_vbscript"])
def test_audits_recall_sample_and_chains_on_the_corpora(tech, corpus_verdict):
    r = gold.run()
    for corpus, audits in r["audits"].items():
        for name, a in audits.items():
            assert a["wrong"] == [], (corpus, name, a["wrong"][:3])
    qs, vb = r["audits"]["qs"], r["audits"]["vb"]
    assert qs["includes"]["edges"] == 1258 and qs["createobject"]["edges"] == 254 and qs["page_references"]["edges"] == 197 and vb["exposes"]["edges"] == 284
    assert qs["attribution"]["checked"] > 6700 and vb["attribution"]["checked"] > 31000
    rc = r["recall"]
    assert rc["qs"]["include_directives"] == {"independent": 1266, "adapter": 1266}
    assert rc["qs"]["createobject_literals"]["independent"] == rc["qs"]["createobject_literals"]["found"] == 274
    assert rc["qs"]["new_of_defined_classes"]["independent"] == rc["qs"]["new_of_defined_classes"]["found"] == 392
    assert rc["qs"]["procedure_headers"]["independent"] == rc["qs"]["procedure_headers"]["found"] == 1272
    assert rc["qs"]["direct_sql_calls"]["found"] == 369 and rc["qs"]["direct_sql_calls"]["table_name_built_at_run_time"] == 3 and rc["qs"]["direct_sql_calls"]["independent"] == 372
    assert rc["qs"]["literal_redirects"] == {"page_target_pairs": 122, "target_in_corpus": 110, "linked": 110, "target_not_in_corpus": 12}
    assert rc["vb"]["creatable_progids"] == {"independent": 284, "adapter": 284}
    assert rc["vb"]["procedure_headers"]["independent"] == rc["vb"]["procedure_headers"]["found"] == 13199
    assert rc["qs"]["member_calls_lower_bound"]["ratio"] >= 0.5 and rc["vb"]["member_calls_lower_bound"]["ratio"] >= 0.35          # lower bounds, see member_call_recall
    s = r["sample"]
    assert s["missing"] == [] and s["unlabelled"] == [] and s["false_positives"] == []
    assert s["n"] == 210 and s["ci95"][0] >= PRECISION_LOWER_BOUND, s
    assert r["chains"]["broken_hops"] == [] and r["chains"]["chains"] == 22 and r["chains"]["tp"] == 22
