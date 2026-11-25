"""Names, candidate generation and specificity (Phase 9 stage 1), on hand-made interface summaries. No database, no model."""
from __future__ import annotations

import random

import pytest

from legacy_graph.llmlink import candidates as cm
from legacy_graph.llmlink import names
from legacy_graph.llmlink.model import INTRA_KINDS, family_of, ref_id
from legacy_graph.llmlink.settings import LlmCfg

CFG = LlmCfg()


def item(label, name, key, **props):
    return {"id": key, "label": label, "name": name, "file": None, "line": None, "props": props}


def table(db, name, sol="b/B"):
    return item("Table", name, f"sqltable:{db}.dbo.{name.casefold()}", database=db, schema="dbo")


def summaries(**sols):
    return {"solutions": {k: {"tables": [], "procedures": [], "com_progids": [], "ibatis_ids": [], "asp_pages": [], "types": [], **v} for k, v in sols.items()},
            "links": {}}


def ref(text, kind="sql_object_not_found", sol="a/A", src="ibatis:Orders.X", scope=None):
    fam = family_of(kind).name
    return {"id": ref_id(src, kind, text), "kind": kind, "family": fam, "text": text, "from": src, "from_label": "IbatisStatement", "from_name": "X",
            "solution": sol, "solutions": [sol], "scope": scope or ("any" if kind in INTRA_KINDS else "cross"), "file": "r/x.xml", "line": 3}


def run(refs, summ, cfg=CFG):
    return cm.run(refs, summ, cfg)


# ------------------------------------------------------------------------------------------------------------------ names
def test_normalisation_removes_case_separators_and_brackets():
    assert names.norm("[Orders_Archive]") == names.norm("ordersArchive") == names.norm("Orders-Archive") == names.norm("Orders Archive") == "ordersarchive"
    assert names.strip_prefix(names.norm("usp_SaveOrder")) == "saveorder"
    assert names.strip_prefix("spy") == "spy" and names.strip_prefix("spx") == "spx"          # nothing of substance would be left: unchanged


def test_tokens_split_camel_case_digits_and_separators():
    assert names.tokens("GetOrderLines_v2") == ["get", "order", "lines", "v", "2"]
    assert names.content_tokens("GetOrderLines") == ["order", "lines"]                          # `get` is a generic word


def test_parsing_each_family():
    p = names.parse_sql("[Crm].dbo.[GetUser]")
    assert (p.name, p.qualifiers, p.extra["database"], p.extra["schema"]) == ("GetUser", ("crm", "dbo"), "crm", "dbo")      # the case of the name is kept
    c = names.parse_progid("Acme.Quote.1")
    assert (c.name, c.qualifiers, c.extra["version_stripped"]) == ("Quote", ("acme",), True)
    assert names.parse_dotted("Shop.Orders.Repo`1").name == "Repo"
    i = names.parse_path("inc\\DbConn.asp")
    assert (i.name, i.qualifiers) == ("DbConn.asp", ("inc",))
    e = names.parse_expression('"Acme." & kind')
    assert e.name == "" and e.hint_literals == ("Acme.",)


@pytest.mark.parametrize("name,expect", [("Utils", "generic_words"), ("GetUser", "generic_words"), ("Id", "too_short"), ("Calc", "too_short"),
                                         ("QuoteBuilder", None), ("Orders_Archive", None), ("usp_Get", "generic_words")])
def test_low_specificity(name, expect):
    assert names.is_low_specificity(names.parse_dotted(name), 5) == expect


def test_a_name_defined_in_many_solutions_and_a_listed_name_are_low_specificity():
    p = names.parse_dotted("Invoices")
    assert names.is_low_specificity(p, 5, common_in_solutions=3, common_threshold=3) == "common"
    assert names.is_low_specificity(p, 5, extra_names=frozenset({"invoices"})) == "listed"
    assert names.is_low_specificity(p, 5, common_in_solutions=2, common_threshold=3) is None


def test_normalisation_is_idempotent_and_tokens_ignore_case():
    rng = random.Random(7)
    alphabet = "abcXYZ_- .[]$12"
    for _ in range(200):
        s = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))
        assert names.norm(names.norm(s)) == names.norm(s)
        assert names.tokens(s.upper()) == names.tokens(s.lower()) or any(c.isdigit() for c in s)      # case never changes the words (digits may split differently)


# ------------------------------------------------------------------------------------------------------------------ rules
def test_exact_normalized_and_fuzzy_rules_and_their_reasons():
    summ = summaries(**{"b/B": {"tables": [table("crm", "Orders_Archive"), table("crm", "PriceRules"), table("crm", "Foreign1")]}})
    items, none = run([ref("dbo.OrdersArchive"), ref("dbo.PriceRule"), ref("dbo.PRICERULES"), ref("X.dbo.Foreign1")], summ)
    got = {i["reference"]["text"]: i["candidates"][0] for i in items}
    assert got["dbo.OrdersArchive"]["reasons"] == ["normalized_name", "qualifiers_agree"] and got["dbo.OrdersArchive"]["score"] == 0.9
    assert got["dbo.PriceRule"]["reasons"][0].startswith("fuzzy_name:") and got["dbo.PriceRule"]["score"] < 0.9
    assert got["dbo.PRICERULES"]["reasons"][0] == "exact_name" and got["dbo.PRICERULES"]["score"] == 1.0
    assert got["X.dbo.Foreign1"]["reasons"][0] == "exact_name" and any(r.startswith("qualifier_differs") for r in got["X.dbo.Foreign1"]["reasons"])
    assert none == []


def test_token_set_matches_reordered_words():
    summ = summaries(**{"b/B": {"tables": [table("crm", "ArchiveOrder")]}})
    items, _ = run([ref("dbo.OrderArchive")], summ)
    assert items[0]["candidates"][0]["reasons"][0] == "token_set"


def test_keyword_matching_is_for_leftovers_and_needs_two_shared_words():
    summ = summaries(**{"b/B": {"tables": [table("crm", "CustomerPriceHistory"), table("crm", "Warehouse")]}})
    items, none = run([ref("dbo.PriceHistoryCustomerStatement"), ref("dbo.PriceOnly")], summ)
    assert items[0]["candidates"][0]["reasons"][0].startswith("keyword:") and 0.4 < items[0]["candidates"][0]["score"] <= 0.7
    assert [n["reason"] for n in none] == ["no_name_match"]                                     # one shared word is not enough


def test_the_candidate_list_is_bounded_and_ordered_by_score_then_id():
    tabs = [table("crm", f"Orders{c}") for c in "ABCDEFGH"]
    items, _ = run([ref("dbo.Orders")], summaries(**{"b/B": {"tables": tabs}}), LlmCfg(max_candidates=3))
    c = items[0]["candidates"]
    assert len(c) == 3 and c[0]["truncated_from"] == 8
    assert [x["score"] for x in c] == sorted((x["score"] for x in c), reverse=True)


def test_a_cross_solution_reference_never_gets_a_candidate_in_its_own_solution_but_an_intra_kind_may():
    own = summaries(**{"a/A": {"tables": [table("shop", "Orders_Archive")]}})
    assert run([ref("dbo.OrdersArchive")], own)[0] == []
    items, _ = run([ref("dbo.OrdersArchive", kind="sql_object_ambiguous")], own)               # the deterministic linker found several: pick among them
    assert items[0]["candidates"][0]["same_solution"] is True


def test_a_reference_is_never_its_own_candidate():
    summ = summaries(**{"b/B": {"tables": [item("Table", "Orders_Archive", "sqltable:crm.dbo.orders_archive")]}})
    items, none = run([ref("dbo.OrdersArchive", src="sqltable:crm.dbo.orders_archive")], summ)
    assert items == [] and none[0]["reason"] == "no_name_match"


def test_nothing_to_match_is_logged_with_its_reason():
    cls = item("Vb6Class", "Quote", "vb6:b/Acme.vbp:Quote", progid="Acme.Quote")
    items, none = run([ref("prog", kind="late_bound_createobject", src="asp:a/x.asp", scope="any")], summaries(**{"b/B": {"com_progids": [cls]}}))
    assert items == [] and none[0]["reason"] == "no_name_to_match"                              # a bare variable name: nothing to match on
    items, none = run([ref("dbo.Zzz")], summaries())
    assert none[0]["reason"] == "no_interface_entries_for_family"


# ------------------------------------------------------------------------------------------------------------------ specificity
def test_generic_names_need_corroboration_and_get_it_from_three_signals():
    procs = [item("StoredProcedure", "GetUsers", "sqlproc:crm.dbo.getusers", database="crm", schema="dbo")]
    summ = summaries(**{"b/B": {"procedures": procs}})
    r = ref("dbo.GetUser", kind="sql_object_not_found")
    items, none = run([r], summ)
    assert items == [] and none[0]["reason"] == "low_specificity_uncorroborated" and none[0]["dropped"] == ["sqlproc:crm.dbo.getusers"]
    # 1. the database is named in the text and the candidate's solution uses it
    items, _ = run([ref("crm.dbo.GetUser")], summ)
    assert items[0]["candidates"][0]["corroboration"] == ["shared_database"]
    # 2. the reference's solution references a project of the candidate's solution
    summ["links"] = {"solution_references": {"a/A": ["b/B"]}}
    items, _ = run([r], summ)
    assert items[0]["candidates"][0]["corroboration"] == ["project_reference"]
    # 3. both solutions use the same database
    summ["links"] = {"solution_databases": {"a/A": ["crm"], "b/B": ["crm"]}}
    items, _ = run([r], summ)
    assert items[0]["candidates"][0]["corroboration"] == ["shared_database"]


def test_progid_namespace_corroboration_and_the_version_suffix():
    cls = item("Vb6Class", "Utils", "vb6:b/Acme.vbp:Utils", progid="Acme.Utils", typename="Acme.Utils")
    summ = summaries(**{"b/B": {"com_progids": [cls]}})
    items, none = run([ref("Contoso.Utils", kind="progid_not_found", src="asp:a/x.asp")], summ)
    assert items == [] and none[0]["reason"] == "low_specificity_uncorroborated"
    items, _ = run([ref("Acme.Utils.2", kind="progid_not_found", src="asp:a/x.asp")], summ)       # Lib.Class.2 is Lib.Class; same library: corroborated
    assert items[0]["candidates"][0]["reasons"][0] == "exact_name" and items[0]["candidates"][0]["corroboration"] == ["namespace"]


def test_the_same_library_with_another_class_name_is_not_a_candidate_by_library_alone():
    cls = item("Vb6Class", "Quote", "vb6:b/Acme.vbp:Quote", progid="Acme.Quote")
    items, none = run([ref("Acme.Invoice", kind="progid_not_found", src="asp:a/x.asp")], summaries(**{"b/B": {"com_progids": [cls]}}))
    assert items == [] and none


# ------------------------------------------------------------------------------------------------------------------ properties
def test_generation_does_not_depend_on_the_order_of_references_or_interface_entries():
    rng = random.Random(11)
    tabs = [table("crm", n) for n in ("Orders_Archive", "PriceRules", "CustomerNotes", "Invoice_Archive", "TaxRates", "Warehouse_Stock")]
    refs = [ref(t) for t in ("dbo.OrdersArchive", "dbo.PriceRule", "dbo.CustomerNote", "dbo.InvoiceArchive", "dbo.TaxRate", "dbo.Nope")]
    first = {i["reference"]["id"]: [(c["id"], c["score"]) for c in i["candidates"]] for i in run(refs, summaries(**{"b/B": {"tables": tabs}}))[0]}
    for _ in range(10):
        rng.shuffle(tabs)
        rng.shuffle(refs)
        again = {i["reference"]["id"]: [(c["id"], c["score"]) for c in i["candidates"]] for i in run(refs, summaries(**{"b/B": {"tables": tabs}}))[0]}
        assert again == first


def test_every_candidate_is_an_interface_entry_of_another_solution_with_a_reason():
    tabs = [table("crm", n) for n in ("Orders_Archive", "PriceRules", "Foreign1", "Thing")]
    items, none = run([ref(t) for t in ("dbo.OrdersArchive", "dbo.Things", "dbo.PriceRule", "q.dbo.Foreign1", "dbo.Nope")], summaries(**{"b/B": {"tables": tabs}}))
    ids = {t["id"] for t in tabs}
    for i in items:
        for c in i["candidates"]:
            assert c["id"] in ids and c["solution"] == "b/B" and c["reasons"] and 0 < c["score"] <= 1
    assert len(items) + len(none) == 5
