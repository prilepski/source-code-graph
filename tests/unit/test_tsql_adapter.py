"""The tsql adapter on a fixture repository (tests/tsql_repo.py): databases, resolution, evidence, statistics, caching, safety."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import tsql_repo
from legacy_graph.adapters.tsql import adapter, fluff
from legacy_graph.jsonl import read_jsonl

HAS_FLUFF = fluff.available()


def load(out: Path) -> dict:
    d = {n: [r for _, r in read_jsonl(out / f"{n}.jsonl")] for n in ("nodes", "edges", "errors", "unresolved")}
    d["stats"] = json.loads((out / "stats.json").read_text(encoding="utf-8"))
    return d


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    root = tsql_repo.write_repo(tmp_path_factory.mktemp("tsql") / "repo")
    out = root.parent / "out"
    stats = adapter.run("shop", root, out, parser="off", workers=1)
    return {"root": root, "out": out, **load(out)}


def E(result, rel):
    return {(e["from"], e["to"]): e for e in result["edges"] if e["rel"] == rel}


def N(result):
    return {n["id"]: n for n in result["nodes"]}


# ---------------- objects and databases ----------------
def test_objects_get_the_database_of_their_ssdt_project(result):
    ids_ = set(N(result))
    assert {"sqltable:shop.dbo.customers", "sqltable:shop.dbo.orders", "sqltable:shop.dbo.orderlines", "sqltable:shop.dbo.orders_history",
            "sqlview:shop.dbo.ordersummary", "sqlfunc:shop.dbo.fnordertotal", "sqlfunc:shop.dbo.fnlines",
            "sqlproc:shop.dbo.usp_saveorder", "sqlproc:shop.dbo.usp_audit", "sqltrigger:shop.dbo.trg_orders",
            "sqltable:billing.dbo.invoices", "sqldb:shop", "sqldb:billing"} <= ids_


def test_files_under_a_project_directory_but_not_listed_inherit_its_database(result):
    assert N(result)["sqlproc:shop.dbo.usp_orphan"]["file"] == "shop/db/Orphan/Loose.sql"
    assert result["stats"]["files_assigned_to_project_by_directory"] == 3      # Loose.sql, CustomersDup.sql, seed/data.sql


def test_loose_script_uses_its_use_statement_and_defines_nothing_new(result):
    reads = {(e["from"], e["to"]) for e in result["edges"] if e["rel"] == "READS"}
    assert ("file:shop/scripts/adhoc.sql", "sqltable:shop.dbo.customers") in reads


def test_node_properties(result):
    n = N(result)
    assert n["sqlproc:shop.dbo.usp_saveorder"]["props"] == {"name": "usp_SaveOrder", "schema": "dbo", "database": "shop",
                                                            "parameters": ["@CustomerId INT", "@Total MONEY"], "dynamic_sql": 1}
    assert n["sqlfunc:shop.dbo.fnlines"]["props"]["function_kind"] == "inline_table"
    assert n["sqltrigger:shop.dbo.trg_orders"]["props"]["trigger_table"] == "dbo.Orders"
    assert n["sqltable:shop.dbo.orders"]["props"]["system_versioned"] is True
    assert n["sqldb:shop"] == {"type": "node", "id": "sqldb:shop", "label": "Database", "props": {"name": "shop"}, "producer": "tsql@1"}
    assert n["sqltable:shop.dbo.customers"]["line"] == 1 and n["sqltable:shop.dbo.customers"]["file"] == "shop/db/Tables/Customers.sql"


def test_columns(result):
    n = N(result)
    c = n["sqlcol:shop.dbo.customers.customerid"]
    assert c["label"] == "Column" and c["props"] == {"name": "CustomerId", "data_type": "INT", "nullable": False, "identity": True, "primary_key": True}
    assert n["sqlcol:shop.dbo.customers.email"]["props"]["nullable"] is True
    assert ("sqltable:shop.dbo.customers", "sqlcol:shop.dbo.customers.name") in E(result, "HAS_COLUMN")


def test_database_contains_its_objects_and_unknown_database_has_no_node(result):
    contains = E(result, "CONTAINS")
    assert ("sqldb:shop", "sqlproc:shop.dbo.usp_audit") in contains and ("sqldb:billing", "sqltable:billing.dbo.invoices") in contains
    assert not [n for n in result["nodes"] if n["id"] == "sqldb:_"]


def test_duplicate_definition_keeps_the_first_and_reports_the_second(result):
    msgs = [e["message"] for e in result["errors"] if "already defined" in e["message"]]
    assert len(msgs) == 1 and "dbo.Customers" in msgs[0] and "Tables/Customers.sql" in msgs[0]
    assert result["stats"]["duplicate_definitions"] == 1


# ---------------- structural edges ----------------
def test_foreign_keys_table_and_column_level_including_alter_table(result):
    fk = E(result, "FOREIGN_KEY_TO")
    assert ("sqltable:shop.dbo.orders", "sqltable:shop.dbo.customers") in fk
    assert ("sqlcol:shop.dbo.orders.customerid", "sqlcol:shop.dbo.customers.customerid") in fk
    assert ("sqltable:shop.dbo.orderlines", "sqltable:shop.dbo.orders") in fk                 # ALTER TABLE ... ADD CONSTRAINT
    assert ("sqlcol:shop.dbo.orderlines.orderid", "sqlcol:shop.dbo.orders.orderid") in fk
    assert fk[("sqltable:shop.dbo.orders", "sqltable:shop.dbo.customers")]["evidence_class"] == "parser"


def test_trigger_and_history_table_dependencies(result):
    dep = E(result, "DEPENDS_ON")
    assert ("sqltrigger:shop.dbo.trg_orders", "sqltable:shop.dbo.orders") in dep
    assert ("sqltable:shop.dbo.orders", "sqltable:shop.dbo.orders_history") in dep
    assert ("sqltable:shop.dbo.orders", "sqlfunc:shop.dbo.fnordertotal") not in dep


# ---------------- references ----------------
def test_reads_writes_executes_between_resolved_objects(result):
    save = "sqlproc:shop.dbo.usp_saveorder"
    assert (save, "sqltable:shop.dbo.orders") in E(result, "READS") and (save, "sqltable:shop.dbo.orders") in E(result, "WRITES")
    assert (save, "sqltable:shop.dbo.customers") in E(result, "WRITES")                       # UPDATE c ... FROM dbo.Customers c
    assert (save, "sqlproc:shop.dbo.usp_audit") in E(result, "EXECUTES")
    assert (save, "sqlfunc:shop.dbo.fnlines") in E(result, "EXECUTES")                        # a table-valued function in FROM
    assert ("sqlview:shop.dbo.ordersummary", "sqltable:shop.dbo.orders") in E(result, "READS")    # a view reads tables
    assert ("sqlview:shop.dbo.ordersummary", "sqlfunc:shop.dbo.fnordertotal") in E(result, "EXECUTES")
    assert ("sqlfunc:shop.dbo.fnordertotal", "sqltable:shop.dbo.orderlines") in E(result, "READS")
    assert ("sqltrigger:shop.dbo.trg_orders", "sqltable:shop.dbo.customers") in E(result, "WRITES")


def test_cross_database_reference_resolves_through_the_sqlcmd_variable_default(result):
    assert ("sqlproc:shop.dbo.usp_saveorder", "sqltable:billing.dbo.invoices") in E(result, "READS")


def test_cte_alias_temp_table_and_system_names_are_not_references(result):
    targets = {e["to"] for e in result["edges"] if e["rel"] in ("READS", "WRITES", "EXECUTES")}
    assert not [t for t in targets if t.endswith((".recent", ".work", ".c", ".l", ".x"))]
    assert result["stats"]["references"]["system"] >= 1 and result["stats"]["references"]["alias_or_cte"] >= 1


def test_dynamic_sql_literal_is_followed_at_low_confidence(result):
    e = E(result, "READS")[("sqlproc:shop.dbo.usp_saveorder", "sqltable:shop.dbo.orderlines")]
    assert e["confidence"] == 0.6 and e["evidence_class"] == "regex"
    assert result["stats"]["dynamic_sql"] == {"sites": 1, "parsed_literal_sites": 1, "objects": 1}


def test_loose_statements_belong_to_their_file(result):
    assert ("file:shop/db/seed/data.sql", "sqltable:shop.dbo.customers") in E(result, "WRITES")
    assert ("file:shop/db/Script.PostDeployment1.sql", "sqlproc:shop.dbo.usp_audit") in E(result, "EXECUTES")
    assert ("file:shop/scripts/adhoc.sql", "sqlproc:shop.dbo.usp_audit") in E(result, "EXECUTES")


def test_unresolved_references_are_listed_with_their_kind_and_never_become_edges(result):
    got = {(r["kind"], r["text"]) for r in result["unresolved"] if r["from"] == "sqlproc:shop.dbo.usp_saveorder"}
    assert got == {("sql_object_not_found", "dbo.usp_Missing"), ("linked_server", "LinkedSrv.RemoteDb.dbo.Things"),
                   ("unexpanded_variable", "$(Unset).dbo.T"), ("cross_database_not_in_repository", "UnknownDb.dbo.Foreign1")}
    assert ("sql_object_not_found", "dbo.Nothing") in {(r["kind"], r["text"]) for r in result["unresolved"]}
    nodes = set(N(result))
    assert all(x in nodes or x.startswith("file:") for e in result["edges"] for x in (e["from"], e["to"]))


def test_sqlcmd_includes(result):
    inc = E(result, "INCLUDES")
    assert inc == {("file:shop/db/Script.PostDeployment1.sql", "file:shop/db/seed/data.sql"): inc[("file:shop/db/Script.PostDeployment1.sql", "file:shop/db/seed/data.sql")]}
    kinds = {(r["kind"], r["text"]) for r in result["unresolved"] if r["from"].startswith("file:")}
    assert ("missing_include", ".\\seed\\missing.sql") in kinds and ("unexpanded_variable", "$(Unset)\\x.sql") in kinds


# ---------------- evidence ----------------
def test_without_a_parser_references_are_regex_at_0_8_and_structure_is_parser_at_1_0(result):
    reads = E(result, "READS")[("sqlview:shop.dbo.ordersummary", "sqltable:shop.dbo.orders")]
    assert (reads["evidence_class"], reads["confidence"]) == ("regex", 0.8)
    fk = E(result, "FOREIGN_KEY_TO")[("sqltable:shop.dbo.orders", "sqltable:shop.dbo.customers")]
    assert (fk["evidence_class"], fk["confidence"]) == ("parser", 1.0)
    assert all(e["evidence"]["line"] >= 1 and e["evidence"]["file"].startswith("shop/") for e in result["edges"])


@pytest.mark.skipif(not HAS_FLUFF, reason="sqlfluff (extra tsql-parser) is not installed")
def test_with_sqlfluff_confirmed_references_become_parser_evidence(tmp_path):
    root = tsql_repo.write_repo(tmp_path / "repo")
    adapter.run("shop", root, tmp_path / "out", parser="auto", workers=1)
    d = load(tmp_path / "out")
    e = E(d, "READS")[("sqlview:shop.dbo.ordersummary", "sqltable:shop.dbo.orders")]
    assert (e["evidence_class"], e["confidence"]) == ("parser", 1.0)
    assert d["stats"]["parser"]["used"] and d["stats"]["files_by_parse"]["ok"] > 5
    dyn = E(d, "READS")[("sqlproc:shop.dbo.usp_saveorder", "sqltable:shop.dbo.orderlines")]
    assert dyn["confidence"] <= 0.6


# ---------------- statistics ----------------
def test_statistics_report_what_the_exit_criteria_ask_for(result):
    s = result["stats"]
    assert s["files"] == 16 and s["sqlprojects"] == 2 and s["files_without_database"] == 1 and s["files_with_database"] == 15   # adhoc.sql has USE, not a project
    assert s["parser"] == {"requested": "off", "available": HAS_FLUFF, "used": False, "version": fluff.version(), "cap_kb": 200}
    assert s["fallback_rate"] == 1.0 and s["files_by_parse"] == {"unavailable": 16}
    assert s["definitions"]["table"] == 5 and s["definitions"]["proc"] == 3 and s["definitions"]["func"] == 2 and s["definitions"]["view"] == 1
    assert s["references"]["unresolved"]["sql_object_not_found"] == 2 and s["includes"] == {"resolved": 1, "unresolved": 2}
    assert s["nodes"] == len(result["nodes"]) and s["edges"] == len(result["edges"]) and s["unresolved"] == len(result["unresolved"])
    assert "READS/regex" in s["edges_by_evidence"] and "FOREIGN_KEY_TO/parser" in s["edges_by_evidence"]


def test_output_is_deterministic_and_independent_of_the_number_of_workers(result, tmp_path):
    adapter.run("shop", result["root"], tmp_path / "again", parser="off", workers=1)
    adapter.run("shop", result["root"], tmp_path / "pool", parser="off", workers=3)
    for n in ("nodes", "edges", "errors", "unresolved"):
        a = (result["out"] / f"{n}.jsonl").read_bytes()
        assert (tmp_path / "again" / f"{n}.jsonl").read_bytes() == a
        assert (tmp_path / "pool" / f"{n}.jsonl").read_bytes() == a


# ---------------- cache ----------------
def test_cache_hits_on_the_second_run_and_misses_when_a_file_or_variable_changes(tmp_path):
    root = tsql_repo.write_repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    s1 = adapter.run("shop", root, tmp_path / "o1", cache_dir=cache, parser="off", workers=1)
    s2 = adapter.run("shop", root, tmp_path / "o2", cache_dir=cache, parser="off", workers=1)
    assert s1["cache"]["misses"] >= 15 and s2["cache"] == {"hits": 16, "misses": 0}
    (root / "db/Tables/Customers.sql").write_text("CREATE TABLE [dbo].[Customers] ([CustomerId] INT NOT NULL, [Nick] NVARCHAR(9) NULL);\n")
    s3 = adapter.run("shop", root, tmp_path / "o3", cache_dir=cache, parser="off", workers=1)
    assert s3["cache"] == {"hits": 15, "misses": 1}
    assert "sqlcol:shop.dbo.customers.nick" in {n["id"] for n in load(tmp_path / "o3")["nodes"]}
    assert (tmp_path / "o1/nodes.jsonl").read_bytes() == (tmp_path / "o2/nodes.jsonl").read_bytes()


def test_a_damaged_cache_entry_is_recomputed(tmp_path):
    root = tsql_repo.write_repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    adapter.run("shop", root, tmp_path / "o1", cache_dir=cache, parser="off", workers=1)
    for f in cache.rglob("*"):
        if f.is_file():
            f.write_text("{ not json")
    s = adapter.run("shop", root, tmp_path / "o2", cache_dir=cache, parser="off", workers=1)
    assert s["cache"]["hits"] == 0 and s["nodes"] > 0


# ---------------- robustness ----------------
def test_binary_garbage_unreadable_and_huge_files_do_not_stop_the_run(tmp_path):
    root = tsql_repo.write_repo(tmp_path / "repo", extra={
        "scripts/garbage.sql": bytes(range(256)) * 40, "scripts/empty.sql": "", "scripts/utf16.sql": "SELECT * FROM dbo.Customers".encode("utf-16"),
        "scripts/open.sql": "CREATE PROC dbo.usp_Open AS SELECT * FROM dbo.Customers /* never closed",
        "scripts/cp1252.sql": "SELECT * FROM dbo.Customers -- caf\xe9".encode("cp1252")})
    s = adapter.run("shop", root, tmp_path / "out", parser="off", workers=1)
    d = load(tmp_path / "out")
    assert s["files"] == 21 and any("unterminated" in e["message"] for e in d["errors"])
    for f in ("utf16", "cp1252"):                                                     # other encodings are decoded, not skipped
        assert ("file:shop/scripts/%s.sql" % f, "sqltable:shop.dbo.customers") in E(d, "READS")
    open_edge = [x for x in d["edges"] if x["from"] == "sqlproc:_.dbo.usp_open"]
    assert open_edge and all(x["confidence"] <= 0.5 for x in open_edge)               # an unterminated comment lowers trust


def test_a_repository_cannot_shadow_imports_even_with_worker_processes(tmp_path):
    root = tsql_repo.write_repo(tmp_path / "repo")
    marker = tmp_path / "pwned"
    for shadow in ("json.py", "re.py", "legacy_graph.py", "concurrent.py", "hashlib.py"):
        (root / shadow).write_text(f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit(99)\n", encoding="utf-8")
    for i in range(30):                                                    # enough files to start the process pool
        (root / "scripts" / f"s{i}.sql").write_text(f"SELECT * FROM dbo.T{i}\n")
    p = subprocess.run([sys.executable, "-I", "-m", "legacy_graph.adapters.tsql", "--repo-name", "shop", "--repo-path", str(root),
                        "--out", str(tmp_path / "out"), "--parser", "off", "--workers", "2"], capture_output=True, text=True, cwd=root)
    assert p.returncode == 0, p.stderr
    assert not marker.exists()
    assert "tsql shop: 46 files" in p.stdout


def test_cli_without_files_from_and_with_extensions(tmp_path):
    root = tsql_repo.write_repo(tmp_path / "repo", extra={"db/legacy/old.prc": "CREATE PROCEDURE dbo.usp_Old AS SELECT * FROM dbo.Customers"})
    p = subprocess.run([sys.executable, "-I", "-m", "legacy_graph.adapters.tsql", "--repo-name", "shop", "--repo-path", str(root),
                        "--out", str(tmp_path / "out"), "--parser", "off", "--ext", ".sql", "--ext", ".prc"], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert "sqlproc:shop.dbo.usp_old" in {n["id"] for n in load(tmp_path / "out")["nodes"]}


def test_an_empty_repository_is_not_an_error(tmp_path):
    (tmp_path / "repo").mkdir()
    s = adapter.run("shop", tmp_path / "repo", tmp_path / "out", parser="off", workers=1)
    assert s["files"] == 0 and s["nodes"] == 0 and s["fallback_rate"] == 0.0


def test_objects_of_scripts_that_name_no_database_are_visible_from_a_script_that_says_use(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "setup.sql").write_text("CREATE TABLE dbo.Product (Id INT);\nGO\nCREATE PROCEDURE dbo.RestoreProduct AS SELECT * FROM dbo.Product;\n")
    (root / "use.sql").write_text("USE ProductCatalog\nGO\nSELECT * FROM dbo.Product;\nEXEC dbo.RestoreProduct;\nSELECT * FROM dbo.Nope;\n")
    s = adapter.run("held", root, tmp_path / "out", parser="off", workers=1)
    d = load(tmp_path / "out")
    reads = {(e["from"], e["to"]) for e in d["edges"] if e["rel"] == "READS"}
    assert ("file:held/use.sql", "sqltable:_.dbo.product") in reads
    assert ("file:held/use.sql", "sqlproc:_.dbo.restoreproduct") in {(e["from"], e["to"]) for e in d["edges"] if e["rel"] == "EXECUTES"}
    assert [(u["text"]) for u in d["unresolved"]] == ["dbo.Nope"]


def test_a_project_database_does_not_borrow_unknown_database_objects(tmp_path):
    root = tsql_repo.write_repo(tmp_path / "repo", extra={"loose/Ghost.sql": "CREATE TABLE dbo.Ghost (Id INT);"})
    root_proc = root / "db/StoredProcedures/usp_Ghost.sql"
    root_proc.write_text("CREATE PROCEDURE dbo.usp_Ghost AS SELECT * FROM dbo.Ghost;")
    (root / "db/Shop.sqlproj").write_text((root / "db/Shop.sqlproj").read_text().replace("</ItemGroup>", '<Build Include="StoredProcedures\\usp_Ghost.sql" /></ItemGroup>', 1))
    adapter.run("shop", root, tmp_path / "out", parser="off", workers=1)
    d = load(tmp_path / "out")
    assert ("sqlproc:shop.dbo.usp_ghost", "sqltable:_.dbo.ghost") not in {(e["from"], e["to"]) for e in d["edges"]}
    assert ("sql_object_not_found", "dbo.Ghost") in {(u["kind"], u["text"]) for u in d["unresolved"] if u["from"] == "sqlproc:shop.dbo.usp_ghost"}
