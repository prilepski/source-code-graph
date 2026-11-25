"""The COM and ADO linkers, the shared SQL name resolution, and the ids, schema and ProgID helpers behind Phase 7."""
from __future__ import annotations

import pytest

from legacy_graph import ids, progids
from legacy_graph.assemble import Assembled
from legacy_graph.linkers import adosql, com, ibatis, run_linkers
from legacy_graph.schema_def import load_schema


def node(nid, label, name, **props):
    return {"type": "node", "id": nid, "label": label, "props": {"name": name, **props}, "file": None, "line": None, "origin": "first-party", "producer": "t@1"}


def unres(src, text, kind, **extra):
    return {"from": src, "text": text, "kind": kind, "file": "r/a.asp", "line": 7, "producer": "t@1", **extra}


def graph():
    d = Assembled()
    d.nodes = [
        node("asp:r/page.asp", "AspPage", "page.asp"),
        node("vbproc:r/page.asp:Run", "VbProcedure", "Run"),
        node("vb6:r/a.vbp:Orders", "Vb6Class", "Orders", progid="Acme.Orders", typename="Acme.Orders", project="Acme"),
        node("vbproc:r/a.vbp:Orders.Place", "VbProcedure", "Place", owner="vb6:r/a.vbp:Orders", visibility="public"),
        node("vbproc:r/a.vbp:Orders.Hidden", "VbProcedure", "Hidden", owner="vb6:r/a.vbp:Orders", visibility="private"),
        node("vb6:r/a.vbp:Customer", "Vb6Class", "Customer", typename="Acme.Customer", project="Acme"),
        node("vb6:r/b.vbp:Twin", "Vb6Class", "Twin", progid="Dup.Twin", typename="Dup.Twin"),
        node("vb6:r/c.vbp:Twin", "Vb6Class", "Twin", progid="Dup.Twin", typename="Dup.Twin"),
        node("sqltable:shop.dbo.orders", "Table", "Orders", schema="dbo", database="shop"),
        node("sqltable:other.dbo.orders", "Table", "Orders", schema="dbo", database="other"),
        node("sqltable:shop.dbo.customers", "Table", "Customers", schema="dbo", database="shop"),
        node("sqlproc:shop.dbo.usp_place", "StoredProcedure", "usp_Place", schema="dbo", database="shop"),
        node("sqlfunc:shop.dbo.fn_total", "Function", "fn_Total", schema="dbo", database="shop"),
        node("ibatis:Order.Get", "IbatisStatement", "Get", namespace="Order", kind="select"),
    ]
    return d


def run(d, *linkers):
    return run_linkers(d, load_schema(), {"r"}, True, linkers=list(linkers))


def edges(d, rel):
    return {(e["from"], e["to"]): e for e in d.edges if e["rel"] == rel}


RUN = "vbproc:r/page.asp:Run"


@pytest.mark.parametrize("text,conf", [("Acme.Orders", 0.9), ("acme.orders", 0.9), ("ACME.ORDERS.1", 0.8)])
def test_a_progid_resolves_to_the_one_class_that_has_it(text, conf):
    d = graph()
    d.unresolved = [unres(RUN, text, "com_instantiate", how="progid")]
    st = run(d, ("com", com.link))
    e = edges(d, "INSTANTIATES")[(RUN, "vb6:r/a.vbp:Orders")]
    assert (e["evidence_class"], e["confidence"], e["producer"], e["file"], e["line"]) == ("regex", conf, "linker-com@1", "r/a.asp", 7)
    assert d.unresolved == [] and st["com"]["instantiations_resolved"] == 1


def test_a_progid_two_classes_share_is_ambiguous_not_guessed():
    d = graph()
    d.unresolved = [unres(RUN, "Dup.Twin", "com_instantiate", how="progid")]
    run(d, ("com", com.link))
    assert not d.edges and [u["kind"] for u in d.unresolved] == ["progid_ambiguous"]


def test_system_progids_are_counted_and_other_unknown_ones_are_listed():
    d = graph()
    d.unresolved = [unres(RUN, "ADODB.Connection", "com_instantiate", how="progid"), unres(RUN, "Scripting.Dictionary", "com_instantiate", how="progid"),
                    unres(RUN, "Persits.Upload", "com_instantiate", how="progid")]
    st = run(d, ("com", com.link))
    assert [(u["kind"], u["text"]) for u in d.unresolved] == [("progid_not_found", "Persits.Upload")] and st["com"]["system_progids"] == 2


def test_type_names_resolve_through_the_typename_property_which_public_not_creatable_classes_have():
    d = graph()
    d.unresolved = [unres(RUN, "Acme.Customer", "com_instantiate", how="typename"), unres(RUN, "Acme.Customer", "com_instantiate", how="progid")]
    run(d, ("com", com.link))
    assert (RUN, "vb6:r/a.vbp:Customer") in edges(d, "INSTANTIATES")                      # by type name: yes
    assert [u["kind"] for u in d.unresolved] == ["progid_not_found"]                       # by CreateObject: a class that is not creatable has no ProgID


def test_member_calls_go_to_the_public_procedure_else_to_the_class():
    d = graph()
    d.unresolved = [unres(RUN, "Acme.Orders", "com_member_call", method="PLACE", how="progid"), unres(RUN, "Acme.Orders", "com_member_call", method="Hidden", how="progid"),
                    unres(RUN, "Acme.Orders", "com_member_call", method="Nope", how="progid"), unres(RUN, "Dup.Twin", "com_member_call", method="x", how="progid"),
                    unres(RUN, "Unknown.Thing", "com_member_call", method="x", how="progid")]
    st = run(d, ("com", com.link))
    calls = edges(d, "CALLS")
    assert calls[(RUN, "vbproc:r/a.vbp:Orders.Place")]["confidence"] == 0.8
    assert calls[(RUN, "vb6:r/a.vbp:Orders")]["confidence"] == 0.7                       # Hidden is private, Nope does not exist: the class, once
    assert len(calls) == 2 and d.unresolved == []
    assert st["com"]["member_calls_to_methods"] == 1 and st["com"]["member_calls_to_classes"] == 2 and st["com"]["member_calls_without_a_unique_class"] == 2


def test_com_linker_leaves_records_of_unknown_sources_alone():
    d = graph()
    d.unresolved = [unres("vbproc:gone", "Acme.Orders", "com_instantiate", how="progid")]
    run(d, ("com", com.link))
    assert len(d.unresolved) == 1 and not d.edges


# ---- ADO SQL

@pytest.mark.parametrize("kind,text,via,rel,target,conf", [
    ("sql_read", "dbo.Customers", "literal", "READS", "sqltable:shop.dbo.customers", 0.8),
    ("sql_write", "customers", "variable", "WRITES", "sqltable:shop.dbo.customers", 0.7),
    ("sql_exec", "dbo.usp_Place", "commandtext", "EXECUTES", "sqlproc:shop.dbo.usp_place", 0.8),
    ("sql_read", "dbo.fn_Total", "literal", "EXECUTES", "sqlfunc:shop.dbo.fn_total", 0.8),
])
def test_sql_names_from_code_resolve_to_objects(kind, text, via, rel, target, conf):
    d = graph()
    d.unresolved = [unres(RUN, text, kind, via=via)]
    st = run(d, ("adosql", adosql.link))
    e = edges(d, rel)[(RUN, target)]
    assert (e["evidence_class"], e["confidence"], e["producer"]) == ("regex", conf, "linker-adosql@1") and d.unresolved == [] and st["adosql"]["sql_resolved"] == 1


def test_a_name_in_two_databases_is_ambiguous_a_missing_one_is_listed_and_the_kind_must_match():
    d = graph()
    d.unresolved = [unres(RUN, "dbo.Orders", "sql_read", via="literal"), unres(RUN, "dbo.Nope", "sql_read", via="literal"),
                    unres(RUN, "dbo.usp_Place", "sql_read", via="literal"), unres(RUN, "dbo.Customers", "sql_exec", via="literal")]
    run(d, ("adosql", adosql.link))
    assert not d.edges
    assert sorted(u["kind"] for u in d.unresolved) == ["sql_object_ambiguous", "sql_object_not_found", "sql_object_not_found", "sql_object_not_found"]


def test_one_edge_per_pair_with_the_best_confidence():
    d = graph()
    d.unresolved = [unres(RUN, "dbo.Customers", "sql_read", via="variable"), unres(RUN, "dbo.Customers", "sql_read", via="literal")]
    run(d, ("adosql", adosql.link))
    assert [e["confidence"] for e in d.edges] == [0.8]


def test_the_two_sql_linkers_each_take_only_their_own_sources():
    d = graph()
    d.unresolved = [unres(RUN, "dbo.Customers", "sql_read", via="literal"), unres("ibatis:Order.Get", "dbo.Customers", "sql_read")]
    run(d, ("ibatis", ibatis.link), ("adosql", adosql.link))
    assert {(e["from"], e["producer"]) for e in d.edges if e["rel"] == "READS"} == {(RUN, "linker-adosql@1"), ("ibatis:Order.Get", "linker-ibatis@1")}
    assert not any(e["rel"] == "MAPS_TO" and e["from"] == RUN for e in d.edges)


# ---- ids, schema, ProgIDs

def test_ids_of_the_new_node_kinds():
    assert ids.aspinc_id("aqs", "web\\inc/x.asp") == "aspinc:aqs/web/inc/x.asp"
    assert ids.script_id("aqs", "tools/run.vbs") == "script:aqs/tools/run.vbs"
    assert ids.vbs_id("aqs", "a.asp", "cls_db") == "vbs:aqs/a.asp:cls_db"
    assert ids.vbproc_id("asp:aqs/a.asp", "Run") == "vbproc:aqs/a.asp:Run"
    assert ids.vbproc_id("aspinc:aqs/a.asp", "Exec", "cls_db") == "vbproc:aqs/a.asp:cls_db.Exec" == ids.vbproc_id("vbs:aqs/a.asp:cls_db", "Exec")
    assert ids.vbproc_id("vb6:aqs/x/P.vbp:Orders", "Place") == "vbproc:aqs/x/P.vbp:Orders.Place"
    with pytest.raises(ids.IdError):
        ids.vbproc_id("nocolon", "x")


def test_schema_accepts_the_new_labels_and_edges():
    s = load_schema()
    assert s.prefix("VbProcedure") == "vbproc" and s.prefix("VbsClass") == "vbs" and s.prefix("AspInclude") == "aspinc"
    ok = [("CONTAINS", "AspPage", "VbProcedure"), ("CONTAINS", "VbsClass", "VbProcedure"), ("CONTAINS", "Vb6Module", "VbProcedure"), ("CALLS", "VbProcedure", "VbProcedure"),
          ("CALLS", "AspPage", "Vb6Class"), ("CALLS", "AspPage", "File"), ("INSTANTIATES", "VbProcedure", "VbsClass"), ("INSTANTIATES", "AspPage", "ComComponent"),
          ("INSTANTIATES", "VbProcedure", "Vb6Class"), ("EXPOSES", "Vb6Class", "ComComponent"), ("INCLUDES", "AspPage", "AspInclude"), ("IMPORTS", "AspPage", "File"),
          ("READS", "VbProcedure", "Table"), ("WRITES", "VbProcedure", "Table"), ("EXECUTES", "AspPage", "StoredProcedure"), ("IMPLEMENTS", "Vb6Class", "Vb6Class"),
          ("MEMBER_OF_PROJECT", "Vb6Class", "Project"), ("INCLUDES", "AspInclude", "AspInclude")]
    for rel, a, b in ok:
        assert s.endpoints_allowed(rel, a, b), (rel, a, b)
    assert not s.endpoints_allowed("INSTANTIATES", "VbProcedure", "Table") and not s.endpoints_allowed("READS", "Table", "VbProcedure")


def test_system_progids_and_spellings():
    for p in ("ADODB.Connection", "adodb.recordset", "Scripting.FileSystemObject", "MSXML2.ServerXMLHTTP.6.0", "Microsoft.XMLDOM", "WScript.Shell", "CDO.Message",
              "Excel.Application", "Shell.Application", "MSWC.BrowserType"):
        assert progids.is_system(p), p
    for p in ("Persits.Upload", "JMail.Message", "aspZip.EasyZIP", "Acme.Orders", "Microsoft.Custom.Thing", ""):
        assert not progids.is_system(p), p
    assert progids.display_name("scripting.dictionary") == "Scripting.Dictionary" and progids.display_name("Persits.Upload") == "Persits.Upload"
    assert progids.strip_version("Acme.Orders.1") == "Acme.Orders" and progids.strip_version("Acme.Orders") is None and progids.strip_version("Acme.1") is None
