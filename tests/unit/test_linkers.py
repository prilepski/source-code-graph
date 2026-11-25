"""The link stage and the iBATIS linker, on hand-built graphs."""
from __future__ import annotations

import pytest

from legacy_graph.assemble import Assembled
from legacy_graph.linkers import ibatis, run_linkers
from legacy_graph.schema_def import load_schema


def node(nid, label, name, **props):
    return {"type": "node", "id": nid, "label": label, "props": {"name": name, **props}, "file": None, "line": None, "origin": "first-party", "producer": "t@1"}


def unres(src, text, kind, **extra):
    return {"from": src, "text": text, "kind": kind, "file": "r/a.cs", "line": 3, "producer": "t@1", **extra}


def graph():
    d = Assembled()
    d.nodes = [
        node("dotnet:a:Acme.Repo.Get()", "DotnetMethod", "Get", fqn="Acme.Repo.Get"),
        node("dotnet:a:Acme.Dom.Account", "DotnetType", "Account", fqn="Acme.Dom.Account"),
        node("ibatis:Account.GetAccount", "IbatisStatement", "GetAccount", namespace="Account", kind="select"),
        node("ibatis:Order.GetAccount", "IbatisStatement", "GetAccount", namespace="Order", kind="select"),
        node("ibatis:Account.SaveAccount", "IbatisStatement", "SaveAccount", namespace="Account", kind="procedure"),
        node("ibatis:Account.Only", "IbatisStatement", "Only", namespace="Account", kind="select"),
        node("sqltable:shop.dbo.accounts", "Table", "Accounts", schema="dbo", database="shop"),
        node("sqltable:other.dbo.accounts", "Table", "Accounts", schema="dbo", database="other"),
        node("sqltable:shop.dbo.orders", "Table", "Orders", schema="dbo", database="shop"),
        node("sqlproc:shop.dbo.ps_save", "StoredProcedure", "ps_Save", schema="dbo", database="shop"),
        node("sqlview:shop.dbo.v_accounts", "View", "v_Accounts", schema="dbo", database="shop"),
    ]
    return d


def link(d, kinds=None):
    return run_linkers(d, load_schema(), {"r"}, True, linkers=[("ibatis", ibatis.link)])


def edges(d, rel):
    return {(e["from"], e["to"]): e for e in d.edges if e["rel"] == rel}


@pytest.mark.parametrize("text,target,conf", [
    ("Account.GetAccount", "ibatis:Account.GetAccount", 0.9),            # namespace-qualified
    ("account.getaccount", "ibatis:Account.GetAccount", 0.9),            # case-insensitive
    ("Only", "ibatis:Account.Only", 0.8),                                 # a bare id that exactly one statement has
    ("Acme.Maps.Account.Only", "ibatis:Account.Only", 0.8),               # an unknown namespace prefix falls back to the id
])
def test_caller_literals_resolve_to_statements(text, target, conf):
    d = graph()
    d.unresolved = [unres("dotnet:a:Acme.Repo.Get()", text, "ibatis_call")]
    st = link(d)
    e = edges(d, "CALLS")[("dotnet:a:Acme.Repo.Get()", target)]
    assert e["confidence"] == conf and e["evidence_class"] == "regex" and e["producer"] == "linker-ibatis@1"
    assert (e["file"], e["line"], e["snippet"]) == ("r/a.cs", 3, f'iBATIS statement "{text}"')
    assert d.unresolved == [] and st["ibatis"]["calls_resolved"] == 1


def test_an_id_shared_by_several_namespaces_is_ambiguous_not_guessed():
    d = graph()
    d.unresolved = [unres("dotnet:a:Acme.Repo.Get()", "GetAccount", "ibatis_call")]
    st = link(d)
    assert not edges(d, "CALLS") and [u["kind"] for u in d.unresolved] == ["ibatis_call_ambiguous"] and st["ibatis"]["calls_ambiguous"] == 1


def test_an_unknown_statement_stays_unresolved_with_a_reason():
    d = graph()
    d.unresolved = [unres("dotnet:a:Acme.Repo.Get()", "Nope", "ibatis_call")]
    link(d)
    assert [u["kind"] for u in d.unresolved] == ["ibatis_statement_not_found"] and not d.edges


def test_records_from_unknown_nodes_are_left_alone():
    d = graph()
    d.unresolved = [unres("dotnet:gone", "Account.GetAccount", "ibatis_call"), unres("x", "y", "something_else")]
    link(d)
    assert len(d.unresolved) == 2 and not d.edges


def test_sql_names_resolve_to_tables_views_procedures_with_the_right_relationship():
    d = graph()
    s = "ibatis:Account.GetAccount"
    d.unresolved = [unres(s, "dbo.Orders", "sql_read"), unres(s, "Orders", "sql_write"), unres(s, "v_Accounts", "sql_read"),
                    unres(s, "ps_Save", "sql_exec", declared=True), unres(s, "ps_Save", "sql_read")]
    link(d)
    assert (s, "sqltable:shop.dbo.orders") in edges(d, "READS") and (s, "sqltable:shop.dbo.orders") in edges(d, "WRITES")
    assert (s, "sqlview:shop.dbo.v_accounts") in edges(d, "READS")
    ex = edges(d, "EXECUTES")[(s, "sqlproc:shop.dbo.ps_save")]
    assert ex["confidence"] == 0.95 and ex["evidence_class"] == "config"          # a procedure a <procedure> element names
    assert edges(d, "READS")[(s, "sqlview:shop.dbo.v_accounts")]["confidence"] == 0.8
    assert [u["kind"] for u in d.unresolved] == ["sql_object_not_found"]           # ps_Save "read" as a table: a mislabel, not a link


def test_a_name_in_several_databases_needs_the_statements_database_hint():
    d = graph()
    s = "ibatis:Account.GetAccount"
    d.unresolved = [unres(s, "Accounts", "sql_read")]
    link(d)
    assert [u["kind"] for u in d.unresolved] == ["sql_object_ambiguous"] and not edges(d, "READS")
    d = graph()
    d.unresolved = [unres(s, "Accounts", "sql_read", db="shop"), unres(s, "other.dbo.Accounts", "sql_read")]
    link(d)
    assert {t for (_, t) in edges(d, "READS")} == {"sqltable:shop.dbo.accounts", "sqltable:other.dbo.accounts"} and d.unresolved == []


def test_three_part_names_pick_the_database():
    d = graph()
    d.unresolved = [unres("ibatis:Account.GetAccount", "other.dbo.Accounts", "sql_read")]
    link(d)
    assert list(edges(d, "READS")) == [("ibatis:Account.GetAccount", "sqltable:other.dbo.accounts")]


def test_missing_sql_objects_and_wrong_kinds_are_relabelled():
    d = graph()
    d.unresolved = [unres("ibatis:Account.GetAccount", "Ghost", "sql_read"), unres("ibatis:Account.GetAccount", "dbo.ps_Save", "sql_write"),
                    unres("ibatis:Account.GetAccount", "dbo.Orders", "sql_exec")]
    link(d)
    assert [u["kind"] for u in d.unresolved] == ["sql_object_not_found"] * 3 and not d.edges


def test_maps_to_for_procedure_statements_and_single_object_statements():
    d = graph()
    d.unresolved = [unres("ibatis:Account.SaveAccount", "ps_Save", "sql_exec", declared=True),
                    unres("ibatis:Account.Only", "Accounts", "sql_read", db="shop"),
                    unres("ibatis:Account.GetAccount", "Orders", "sql_read"), unres("ibatis:Account.GetAccount", "v_Accounts", "sql_read")]
    st = link(d)
    m = edges(d, "MAPS_TO")
    assert m[("ibatis:Account.SaveAccount", "sqlproc:shop.dbo.ps_save")]["confidence"] == 0.95
    assert m[("ibatis:Account.Only", "sqltable:shop.dbo.accounts")]["confidence"] == 0.7
    assert not [k for k in m if k[0] == "ibatis:Account.GetAccount"]               # two objects: no single mapping
    assert st["ibatis"]["maps_to"] == 2


def test_entity_classes_resolve_by_fully_qualified_name():
    d = graph()
    d.nodes.append(node("dotnet:b:Acme.Dom.Account", "DotnetType", "Account", fqn="Acme.Dom.Account"))        # the same name in a second assembly
    d.unresolved = [unres("ibatis:Account.Only", "Acme.Dom.Account", "ibatis_type_ref"), unres("ibatis:Account.Only", "Acme.Dom.Nope", "ibatis_type_ref")]
    link(d)
    assert not edges(d, "USES_TYPE") and sorted(u["kind"] for u in d.unresolved) == ["type_ambiguous", "type_not_found"]
    d = graph()
    d.unresolved = [unres("ibatis:Account.Only", "Acme.Dom.Account", "ibatis_type_ref")]
    link(d)
    e = edges(d, "USES_TYPE")[("ibatis:Account.Only", "dotnet:a:Acme.Dom.Account")]
    assert e["evidence_class"] == "config" and e["confidence"] == 0.9


def test_linker_edges_go_through_the_assemblers_validation():
    """A linker can never create a dangling edge or one between labels the schema does not allow; it is rejected and listed."""
    from legacy_graph.assemble import add_edges
    d = graph()
    bad = [{"type": "edge", "rel": "CALLS", "from": "dotnet:a:Acme.Repo.Get()", "to": "ibatis:Ghost", "evidence_class": "regex", "confidence": 0.8, "producer": "t@1"},
           {"type": "edge", "rel": "READS", "from": "sqltable:shop.dbo.orders", "to": "sqltable:shop.dbo.accounts", "evidence_class": "regex", "confidence": 0.8, "producer": "t@1"},
           {"type": "edge", "rel": "CALLS", "from": "dotnet:a:Acme.Repo.Get()", "to": "ibatis:Account.Only", "evidence_class": "regex", "confidence": 2, "producer": "t@1"}]
    assert add_edges(d, bad, load_schema(), {"r"}) == 0
    assert [r.reason.split(":")[0] for r in d.rejections] == ["dangling endpoint", "endpoint labels not allowed for READS", "invalid edge"]


def test_linking_twice_changes_nothing_and_output_is_sorted():
    d = graph()
    d.unresolved = [unres("dotnet:a:Acme.Repo.Get()", "Account.GetAccount", "ibatis_call"), unres("ibatis:Account.Only", "Orders", "sql_read")]
    link(d)
    snapshot = ([dict(e) for e in d.edges], list(d.unresolved))
    link(d)
    assert (d.edges, d.unresolved) == snapshot
    assert d.edges == sorted(d.edges, key=lambda e: (e["rel"], e["from"], e["to"], e["evidence_class"], e["producer"], e["file"] or "", e["line"] or 0, e["snippet"] or "", e["confidence"]))


# ---- services
def services_graph():
    d = Assembled()
    d.nodes = [
        node("service:r/Svc/A.asmx", "Service", "A.asmx", kind="asmx"),
        node("service:r/Svc/B.svc", "Service", "B.svc", kind="svc"),
        node("service:r/Svc/C.svc", "Service", "C.svc", kind="svc"),
        node("dotnet:svc:Acme.Svc.AccountService", "DotnetType", "AccountService", fqn="Acme.Svc.AccountService"),
        node("dotnet:x:Acme.Dup.Thing", "DotnetType", "Thing", fqn="Acme.Dup.Thing"),
        node("dotnet:y:Acme.Dup.Thing", "DotnetType", "Thing", fqn="Acme.Dup.Thing"),
        node("svc:Acme.Svc.AccountService:Get", "ServiceOperation", "Get", contract="Acme.Svc.AccountService"),
        node("svc:Other:Get", "ServiceOperation", "Get", contract="Other"),
    ]
    d.unresolved = [unres("service:r/Svc/A.asmx", "acme.svc.accountservice", "service_implementation"),
                    unres("service:r/Svc/B.svc", "Acme.Dup.Thing", "service_implementation"),
                    unres("service:r/Svc/C.svc", "Acme.Nope", "service_implementation")]
    return d


def test_service_endpoint_is_linked_to_its_class_and_the_class_operations():
    from legacy_graph.linkers import services
    d = services_graph()
    stats = run_linkers(d, load_schema(), {"r"}, True, linkers=[("services", services.link)])
    rows = {(e["rel"], e["from"], e["to"]) for e in d.edges}
    assert ("EXPOSES", "dotnet:svc:Acme.Svc.AccountService", "service:r/Svc/A.asmx") in rows
    assert ("EXPOSES", "service:r/Svc/A.asmx", "svc:Acme.Svc.AccountService:Get") in rows
    assert ("EXPOSES", "service:r/Svc/A.asmx", "svc:Other:Get") not in rows
    assert stats["services"]["implementations_resolved"] == 1


def test_an_ambiguous_or_missing_implementation_is_not_guessed():
    from legacy_graph.linkers import services
    d = services_graph()
    run_linkers(d, load_schema(), {"r"}, True, linkers=[("services", services.link)])
    assert sorted((u["from"], u["kind"]) for u in d.unresolved) == [("service:r/Svc/B.svc", "type_ambiguous"), ("service:r/Svc/C.svc", "type_not_found")]


def test_a_bare_class_name_that_is_no_alias_links_only_when_one_type_has_it():
    d = graph()
    d.unresolved = [unres("ibatis:Account.GetAccount", "Account", "ibatis_type_ref")]
    run_linkers(d, load_schema(), {"r"}, True, linkers=[("ibatis", ibatis.link)])
    e = [x for x in d.edges if x["rel"] == "USES_TYPE"]
    assert len(e) == 1 and e[0]["to"] == "dotnet:a:Acme.Dom.Account" and e[0]["confidence"] == 0.7


def test_an_edge_index_shared_between_calls_gives_exactly_the_result_of_a_fresh_index_each_time():
    """The link stage builds the lookups once for its five linkers (a measured saving); the result must equal what rebuilding them for every call gives."""
    from legacy_graph.assemble import EdgeIndex, add_edges
    schema = load_schema()
    e1 = {"type": "edge", "rel": "CALLS", "from": "dotnet:a:Acme.Repo.Get()", "to": "ibatis:Account.Only", "evidence_class": "regex", "confidence": 0.8, "producer": "t@1"}
    e2 = {"type": "edge", "rel": "CALLS", "from": "dotnet:a:Acme.Repo.Get()", "to": "ibatis:Account.GetAccount", "evidence_class": "regex", "confidence": 0.8, "producer": "t@1"}
    ghost = {**e1, "to": "ibatis:Ghost"}
    batches = [[e1, ghost], [e1, e2], [e2]]                       # the second and third batches repeat edges the earlier ones added

    def run(shared: bool):
        d = graph()
        idx = EdgeIndex(d) if shared else None
        added = [add_edges(d, b, schema, {"r"}, True, where="t", index=idx) for b in batches]
        return added, d.edges, [r.reason for r in d.rejections], d.duplicate_edges
    assert run(True) == run(False) and run(True)[0] == [1, 1, 0] and run(True)[3] == 2
