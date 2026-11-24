"""End to end: classifier + project-build + tsql adapters + SQLite, queried the way a user would."""
from __future__ import annotations

import json

import pytest

import tsql_repo
from legacy_graph import config, loader, orchestrator


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("tsqle2e")
    root = tsql_repo.write_repo(tmp / "src" / "shop")
    cfgp = tmp / "config.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out")}, "repositories": [{"name": "shop", "path": str(root)}],
                                "adapters": [{"builtin": "project-build"}, {"builtin": "tsql"}]}), encoding="utf-8")
    return orchestrator.run_build(config.load_config(cfgp)), cfgp


def q(res, sql, *a):
    con = loader.open_readonly(res.layout.db)
    try:
        return con.execute(sql, a).fetchall()
    finally:
        con.close()


def test_nothing_is_rejected_and_the_two_adapters_agree_on_shared_nodes(built):
    res, _ = built
    assert res.assembled.rejections == [], [r.reason for r in res.assembled.rejections]
    assert res.assembled.prop_conflicts == 0                      # the Database nodes of both adapters carry the same properties


def test_impact_questions_are_plain_sql(built):
    """Who reads or writes dbo.Orders? What does usp_SaveOrder touch?"""
    res, _ = built
    rows = q(res, "SELECT src_key, rel FROM v_edges_named WHERE dst_key='sqltable:shop.dbo.orders' AND rel IN ('READS','WRITES','FOREIGN_KEY_TO') ORDER BY 1, 2")
    assert ("sqlproc:shop.dbo.usp_saveorder", "READS") in rows and ("sqlproc:shop.dbo.usp_saveorder", "WRITES") in rows
    assert ("sqlview:shop.dbo.ordersummary", "READS") in rows and ("sqltable:shop.dbo.orderlines", "FOREIGN_KEY_TO") in rows
    touched = q(res, "SELECT rel, dst_key FROM v_edges_named WHERE src_key='sqlproc:shop.dbo.usp_saveorder' AND rel IN ('READS','WRITES','EXECUTES') ORDER BY 1, 2")
    assert ("EXECUTES", "sqlproc:shop.dbo.usp_audit") in touched and ("READS", "sqltable:billing.dbo.invoices") in touched


def test_project_and_sql_graphs_meet_on_the_same_database_and_files(built):
    res, _ = built
    assert q(res, "SELECT COUNT(*) FROM v_nodes WHERE key='sqldb:shop'") == [(1,)]
    assert q(res, "SELECT dst_key FROM v_edges_named WHERE rel='MEMBER_OF_PROJECT' AND src_key='file:shop/db/Tables/Orders.sql'") == [("project:shop/db/Shop.sqlproj",)]
    assert q(res, "SELECT file FROM v_nodes WHERE key='sqltable:shop.dbo.orders'") == [("shop/db/Tables/Orders.sql",)]


def test_unresolved_and_errors_are_in_the_database(built):
    res, _ = built
    kinds = dict(q(res, "SELECT kind, COUNT(*) FROM unresolved GROUP BY kind"))
    assert kinds["sql_object_not_found"] == 2 and kinds["linked_server"] == 1 and kinds["missing_include"] == 1
    assert q(res, "SELECT COUNT(*) FROM errors e JOIN files f ON f.id = e.file_id WHERE e.message LIKE '%already defined%'") == [(1,)]


def test_coverage_report_shows_the_adapter_statistics(built):
    res, _ = built
    st = res.coverage["adapters"]["tsql"]["shop"]
    assert st["files"] == 16 and 0.0 <= st["fallback_rate"] <= 1.0
    assert "references" in st and st["dynamic_sql"]["sites"] == 1
    md = (res.layout.reports / "coverage.md").read_text(encoding="utf-8")
    assert "## Adapter tsql on shop" in md and "## Adapter project-build" not in md      # only adapters that write stats.json appear
    assert "fallback_rate" in md and "dynamic_sql: " in md


def test_rebuild_with_the_cache_gives_the_same_database(built):
    res, cfgp = built
    again = orchestrator.run_build(config.load_config(cfgp))
    assert again.stats.content_hash == res.stats.content_hash
    assert again.coverage["adapters"]["tsql"]["shop"]["cache"]["hits"] == 16
