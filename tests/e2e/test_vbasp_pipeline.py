"""End to end through the real pipeline: ASP page -> COM ProgID -> VB6 class -> procedure -> SQL, on a synthetic repository
(tests/vbasp_repo.py; synthetic by construction, see its docstring). Adapters: project-build, tsql, vb6-asp."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from legacy_graph import config, loader, orchestrator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import vbasp_repo  # noqa: E402

ADAPTERS = [{"builtin": "project-build"}, {"builtin": "tsql"}, {"builtin": "vb6-asp"}]


def build(tmp: Path, files: dict[str, str] | None = None, **kw):
    repo = vbasp_repo.write_repo(tmp / "src" / "shop", files, **kw)
    cfgp = tmp / "config.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out"), "keep_intermediate": True},
                                "repositories": [{"name": "shop", "path": str(repo)}], "adapters": ADAPTERS}), encoding="utf-8")
    return orchestrator.run_build(config.load_config(cfgp))


def q(res, sql, *a):
    con = loader.open_readonly(res.layout.db)
    try:
        return con.execute(sql, a).fetchall()
    finally:
        con.close()


def edges(res, rel):
    return {(s, d): (c, ev) for s, d, c, ev in q(res, "SELECT src_key, dst_key, confidence, evidence_class FROM v_edges_named WHERE rel=?", rel)}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    return build(tmp_path_factory.mktemp("vbe2e"))


PAGE = "asp:shop/web/default.asp"
PLACE = "vbproc:shop/vb/Orders.vbp:Orders.Place"
AUDIT = "vbproc:shop/vb/Orders.vbp:Orders.Audit"


def test_nothing_is_rejected_and_the_database_is_consistent(built):
    assert built.assembled.rejections == [], [r.reason for r in built.assembled.rejections]
    assert q(built, "PRAGMA foreign_key_check") == []


def test_the_chain_page_to_com_to_class_to_procedure_to_sql(built):
    inst, calls = edges(built, "INSTANTIATES"), edges(built, "CALLS")
    assert inst[(PAGE, "com:acme.orders")][1] == "parser"                                  # the page names the ProgID
    assert ("vb6:shop/vb/Orders.vbp:Orders", "com:acme.orders") in edges(built, "EXPOSES")  # the VB6 class carries that ProgID (project Name + class name)
    assert inst[(PAGE, "vb6:shop/vb/Orders.vbp:Orders")][0] == 0.9                         # the linker joined the two by ProgID
    assert calls[(PAGE, PLACE)][0] == 0.8                                                   # `orders.Place 42` through `Set orders = Server.CreateObject("Acme.Orders")`
    assert calls[(PAGE, "vb6:shop/vb/Orders.vbp:Orders")][0] == 0.7                         # `orders.Cancel`: the class has no such procedure
    assert calls[(PLACE, AUDIT)][0] == 0.9
    assert edges(built, "EXECUTES")[(PLACE, "sqlproc:_.dbo.usp_placeorder")][0] == 0.8
    assert edges(built, "WRITES")[(AUDIT, "sqltable:_.dbo.orders")][0] == 0.8
    assert edges(built, "WRITES")[("sqlproc:_.dbo.usp_placeorder", "sqltable:_.dbo.orders")][1] == "parser"     # and on into the T-SQL graph


def test_the_whole_chain_is_walkable_with_a_query(built):
    rows = q(built, """SELECT DISTINCT c1.src_key, c1.dst_key, c2.dst_key, e.dst_key FROM v_edges_named c1
                       JOIN v_edges_named c2 ON c2.src_key = c1.dst_key AND c2.rel = 'CALLS'
                       JOIN v_edges_named e ON e.src_key = c2.dst_key AND e.rel = 'WRITES'
                       WHERE c1.rel = 'CALLS' AND c1.src_key = ?""", PAGE)
    assert rows == [(PAGE, PLACE, AUDIT, "sqltable:_.dbo.orders")]


def test_ado_sql_in_pages_and_classes_links_to_the_tables(built):
    reads = edges(built, "READS")
    assert reads[(PAGE, "sqltable:_.dbo.customers")] == (0.8, "regex")
    assert reads[("vbproc:shop/vb/Orders.vbp:Customer.Touch", "sqltable:_.dbo.customers")] == (0.8, "regex")


def test_includes_page_references_and_project_membership(built):
    assert edges(built, "INCLUDES")[(PAGE, "aspinc:shop/web/inc/db.asp")] == (1.0, "parser")
    assert (PAGE, "asp:shop/web/thanks.asp") in edges(built, "CALLS") and (PAGE, "file:shop/js/shared.js") in edges(built, "IMPORTS")
    assert ("vb6:shop/vb/Orders.vbp:Orders", "project:shop/vb/Orders.vbp") in edges(built, "MEMBER_OF_PROJECT")


def test_what_cannot_be_resolved_is_listed_with_a_reason_and_system_components_are_not(built):
    kinds = {(r[0], r[1]) for r in q(built, "SELECT kind, ref_text FROM unresolved")}
    assert kinds == {("late_bound_createobject", "prog"), ("missing_include", "inc/missing.asp"), ("progid_not_found", "Persits.Upload")}
    assert q(built, "SELECT count(*) FROM unresolved WHERE ref_text LIKE 'ADODB.%' OR ref_text LIKE 'Scripting.%'") == [(0,)]
    assert built.coverage["linkers"]["com"]["system_progids"] >= 3


def test_the_coverage_report_shows_the_adapter_statistics(built):
    st = built.coverage["adapters"]["vb6-asp"]["shop"]
    assert st["asp_pages"] == 4 and st["createobject_late_bound"] == 1 and st["vb6_progids_exposed"] == 1


def test_two_projects_with_the_same_name_and_class_make_the_progid_ambiguous_and_nothing_is_picked(tmp_path):
    files = dict(vbasp_repo.FILES)
    files["vb2/Orders.vbp"] = files["vb/Orders.vbp"]
    files["vb2/Orders.cls"], files["vb2/Customer.cls"], files["vb2/Util.bas"] = (files["vb/Orders.cls"], files["vb/Customer.cls"], files["vb/Util.bas"])
    res = build(tmp_path, files)
    assert res.assembled.rejections == []
    kinds = sorted(r[0] for r in q(res, "SELECT kind FROM unresolved WHERE ref_text = 'Acme.Orders'"))
    assert kinds == ["progid_ambiguous"]
    assert not [k for k in edges(res, "INSTANTIATES") if k[0] == PAGE and k[1].startswith("vb6:")]
    assert not [k for k in edges(res, "CALLS") if k[0] == PAGE and k[1].startswith("vbproc:shop/vb")]
    assert (PAGE, "com:acme.orders") in edges(res, "INSTANTIATES")                         # the ProgID itself is still a fact


def test_crlf_files_give_the_same_graph(tmp_path, built):
    other = build(tmp_path, crlf=True)
    def pick(r):
        return sorted((rel, s, d) for rel in ("CALLS", "INSTANTIATES", "READS", "WRITES", "EXECUTES", "INCLUDES") for (s, d) in edges(r, rel))
    assert pick(other) == pick(built)
