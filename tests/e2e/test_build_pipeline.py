"""End to end: two repositories, a classifier, an adapter subprocess, SQLite, reports, manifest, CLI."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from legacy_graph import SCHEMA_VERSION, config, loader, orchestrator, output

ADAPTER = Path(__file__).with_name("fixture_adapter.py")

AQS = {
    "db/Orders.sql": "CREATE TABLE dbo.Orders (Id INT)\n",
    "db/usp_GetOrder.sql": "CREATE PROCEDURE dbo.usp_GetOrder AS\nSELECT * FROM dbo.Orders o JOIN dbo.Customers c ON c.Id = o.CustomerId\nSELECT * FROM dbo.Ghost\n",
    "db/broken.sql": "SYNTAX_ERROR here\n",
    "src/OrderService.cs": "class OrderService {}\n",
    "src/OrderService.Designer.cs": "// designer\n",
    "Web/Scripts/jquery.min.js": "(function(){})();\n",
    "web/default.asp": "<% Response.Write 1 %>\n",
    "samples/demo.asp": "<% demo %>\n",
    "README.txt": "hello\n",
}
SHARED = {
    "db/Customers.sql": "CREATE TABLE dbo.Customers (Id INT)\n",
    "src/Common.cs": "class Common {}\n",
    "packages/lib/x.cs": "class Vendored {}\n",
}


def make_repo(root: Path, files: dict[str, str], binary: bool = False) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    if binary:
        (root / "bin").mkdir(exist_ok=True)
        (root / "bin" / "x.dll").write_bytes(b"MZ\x00\x00binary")
    return root


@pytest.fixture
def world(tmp_path):
    src = tmp_path / "src"
    make_repo(src / "aqs", AQS, binary=True)
    make_repo(src / "shared", SHARED)
    return src


def cfg_dict(world, out, mode="ok", **over):
    cmd = [sys.executable, str(ADAPTER), "--repo-name", "{repo_name}", "--repo-path", "{repo_path}", "--out", "{out_dir}", "--mode", mode]
    d = {"version": 1, "output": {"dir": str(out)},
         "repositories": [{"name": "aqs", "path": str(world / "aqs")}, {"name": "shared", "path": str(world / "shared")}],
         "adapters": [{"name": "fixture-sql", "command": cmd, "timeout_seconds": 60}]}
    d.update(over)
    return d


def build(world, out, tmp_path, mode="ok", **over):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg_dict(world, out, mode, **over)), encoding="utf-8")
    return orchestrator.run_build(config.load_config(p))


def q(res, sql, *args):
    con = loader.open_readonly(res.layout.db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def test_two_repositories_load_end_to_end(world, tmp_path):
    res = build(world, tmp_path / "out", tmp_path)
    lay = res.layout
    assert lay.marker.exists() and lay.db.exists() and lay.manifest.exists() and (lay.reports / "coverage.md").exists()

    # classification: both repos, origins labelled in the first pass
    origins = dict(q(res, "SELECT key, origin FROM v_nodes WHERE label='File'"))
    assert origins["file:aqs/src/OrderService.cs"] == "first-party"
    assert origins["file:aqs/src/OrderService.Designer.cs"] == "generated"
    assert origins["file:aqs/Web/Scripts/jquery.min.js"] == "vendor"
    assert origins["file:aqs/samples/demo.asp"] == "demo"
    assert origins["file:shared/packages/lib/x.cs"] == "vendor"
    assert "file:aqs/bin/x.dll" not in origins                      # binary files get no node
    assert "file:aqs/.git/config" not in origins

    # the same relative path in two repositories would not collide; here both repos have db/ and src/
    assert {"file:aqs/src/OrderService.cs", "file:shared/src/Common.cs"} <= set(origins)

    # adapter output: cross-repository edge resolves to the node defined in the other repository
    reads = q(res, "SELECT src_key, dst_key, file, line, snippet FROM v_edges_named WHERE rel='READS' ORDER BY dst_key")
    assert [r[1] for r in reads] == ["sqltable:_.dbo.customers", "sqltable:_.dbo.orders"]
    assert reads[0][2] == "aqs/db/usp_GetOrder.sql" and reads[0][4].startswith("SELECT * FROM dbo.Orders o JOIN")
    assert q(res, "SELECT repo FROM v_nodes WHERE key='sqltable:_.dbo.customers'") == [("shared",)]

    # rejections: the dangling edge to dbo.Ghost and the invalid node (emitted once per repository) are reported, not loaded
    assert q(res, "SELECT COUNT(*) FROM v_nodes WHERE key IN ('sqltable:_.dbo.ghost','sqltable:_.dbo.bad')") == [(0,)]
    rej = [json.loads(l) for l in (lay.reports / "rejected.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sorted((r["kind"], r["reason"].split(":")[0]) for r in rej) == [("edge", "dangling endpoint"), ("node", "invalid node"), ("node", "invalid node")]

    # per-file parse failure is recorded, not fatal
    assert q(res, "SELECT f.path, e.message FROM errors e JOIN files f ON f.id = e.file_id") == [("aqs/db/broken.sql", "cannot parse")]

    # full-text search
    assert ("sqlproc:_.dbo.usp_getorder",) in q(res, "SELECT n.key FROM nodes_fts f JOIN nodes n ON n.id=f.rowid WHERE nodes_fts MATCH 'usp_getorder'")

    # manifest and reports
    m = json.loads(lay.manifest.read_text(encoding="utf-8"))
    assert m["schema_version"] == SCHEMA_VERSION and m["db"]["path"] == "db/codegraph.sqlite" and m["db"]["content_hash"] == res.stats.content_hash
    assert [r["name"] for r in m["repositories"]] == ["aqs", "shared"]
    assert m["counts"]["nodes"] == res.stats.nodes and m["counts"]["rejected"] == 3 and m["counts"]["parse_errors"] == 1
    cov = json.loads((lay.reports / "coverage.json").read_text(encoding="utf-8"))
    assert cov["classification"]["aqs"]["by_origin"] == {"demo": 1, "first-party": 6, "generated": 1, "vendor": 1}
    assert cov["classification"]["aqs"]["binary_skipped"] == 1 and cov["classification"]["shared"]["by_origin"] == {"first-party": 2, "vendor": 1}
    assert (lay.reports / "classification-review-aqs.md").exists() and (lay.reports / "classification-review-shared.md").exists()
    assert "reports/classification-review-aqs.md" in json.loads(lay.manifest.read_text(encoding="utf-8"))["reports"]
    assert (lay.reports / "classification-aqs.json").exists() and (lay.reports / "classification-shared.json").exists()
    assert "intermediate" not in os.listdir(lay.root)


def test_same_input_gives_the_same_database_hash_in_a_different_directory(world, tmp_path):
    a = build(world, tmp_path / "out-a", tmp_path)
    b = build(world, tmp_path / "out-b", tmp_path)
    assert a.stats.content_hash == b.stats.content_hash and a.stats.nodes == b.stats.nodes


def test_changing_a_source_file_changes_the_hash_and_rebuilding_in_place_works(world, tmp_path):
    out = tmp_path / "out"
    first = build(world, out, tmp_path)
    (world / "aqs/db/usp_GetOrder.sql").write_text(AQS["db/usp_GetOrder.sql"] + "SELECT * FROM dbo.Orders\n", encoding="utf-8")
    second = build(world, out, tmp_path)
    assert second.stats.content_hash != first.stats.content_hash
    cls = json.loads((out / "reports/classification-aqs.json").read_text(encoding="utf-8"))
    assert cls["hash_cache"]["hits"] > 0 and cls["hash_cache"]["misses"] == 1          # only the edited file was re-hashed
    assert (out / "work" / "cache" / "file-hashes.json").exists()


def test_output_inside_a_repository_does_not_index_its_own_output(world, tmp_path):
    out = world / "aqs" / "graph-out"
    first = build(world, out, tmp_path)
    second = build(world, out, tmp_path)                           # the first build's db/reports now exist inside the repo
    keys = {r[0] for r in q(second, "SELECT key FROM v_nodes WHERE label='File'")}
    assert not any("graph-out" in k for k in keys)
    assert first.stats.content_hash == second.stats.content_hash


def test_a_foreign_non_empty_output_directory_is_refused_untouched(world, tmp_path):
    out = tmp_path / "precious"
    out.mkdir()
    (out / "thesis.docx").write_text("do not delete")
    with pytest.raises(output.OutputError, match="refusing to write"):
        build(world, out, tmp_path)
    assert (out / "thesis.docx").read_text() == "do not delete" and sorted(os.listdir(out)) == ["thesis.docx"]


def test_adapter_infrastructure_failure_fails_the_build_and_leaves_no_database(world, tmp_path):
    with pytest.raises(orchestrator.BuildError, match=r"adapter 'fixture-sql' failed on repository 'aqs' \(exit code 3\)"):
        build(world, tmp_path / "out", tmp_path, mode="fail")
    assert not (tmp_path / "out" / "db" / "codegraph.sqlite").exists()


def test_adapter_timeout_and_missing_executable_fail_cleanly(world, tmp_path):
    d = cfg_dict(world, tmp_path / "out", mode="sleep")
    d["adapters"][0]["timeout_seconds"] = 1
    p = tmp_path / "c.json"
    p.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(orchestrator.BuildError, match="timed out after 1s"):
        orchestrator.run_build(config.load_config(p))
    d["adapters"][0]["command"] = ["definitely-not-a-real-executable-xyz"]
    p.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(orchestrator.BuildError, match="could not be started"):
        orchestrator.run_build(config.load_config(p))


def test_adapter_can_be_limited_to_some_repositories(world, tmp_path):
    d = cfg_dict(world, tmp_path / "out")
    d["adapters"][0]["repos"] = ["shared"]
    p = tmp_path / "c.json"
    p.write_text(json.dumps(d), encoding="utf-8")
    res = orchestrator.run_build(config.load_config(p))
    assert q(res, "SELECT COUNT(*) FROM v_nodes WHERE key LIKE 'sqlproc:%'") == [(0,)]      # usp_GetOrder lives in aqs only
    assert q(res, "SELECT COUNT(*) FROM v_nodes WHERE key='sqltable:_.dbo.customers'") == [(1,)]


def test_without_adapters_only_the_classification_graph_is_built(world, tmp_path):
    res = build(world, tmp_path / "out", tmp_path, adapters=[])
    assert {r[0] for r in q(res, "SELECT DISTINCT label FROM v_nodes")} == {"File", "Repository"}
    assert res.stats.edges == res.stats.nodes - 2                  # one CONTAINS edge per file


def test_keep_intermediate_keeps_work_files_but_default_removes_them(world, tmp_path):
    out_keep, out_drop = tmp_path / "keep", tmp_path / "drop"
    p = tmp_path / "c.json"
    d = cfg_dict(world, out_keep)
    d["output"]["keep_intermediate"] = True
    p.write_text(json.dumps(d), encoding="utf-8")
    orchestrator.run_build(config.load_config(p))
    assert (out_keep / "work" / "classify" / "aqs" / "nodes.jsonl").exists() and (out_keep / "work" / "adapters" / "fixture-sql" / "shared" / "adapter.log").exists()
    build(world, out_drop, tmp_path)
    assert not (out_drop / "work" / "classify").exists() and (out_drop / "work" / "cache").exists()


def test_snippets_can_be_excluded_from_the_database(world, tmp_path):
    d = cfg_dict(world, tmp_path / "out")
    d["output"]["include_snippets"] = False
    p = tmp_path / "c.json"
    p.write_text(json.dumps(d), encoding="utf-8")
    res = orchestrator.run_build(config.load_config(p))
    assert q(res, "SELECT COUNT(*) FROM edges WHERE snippet IS NOT NULL") == [(0,)]
    assert q(res, "SELECT COUNT(*) FROM v_edges_named WHERE rel='READS' AND file IS NOT NULL") == [(2,)]    # file and line are kept


def test_the_database_can_be_copied_and_opened_elsewhere(world, tmp_path):
    res = build(world, tmp_path / "out", tmp_path)
    moved = tmp_path / "elsewhere.sqlite"
    shutil.copy(res.layout.db, moved)
    assert not Path(str(res.layout.db) + "-journal").exists() and not Path(str(res.layout.db) + "-wal").exists()   # a single file
    con = loader.open_readonly(moved)
    assert con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == res.stats.nodes
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


# ---------------- CLI ----------------
def run_cli(*args, cwd=None):
    return subprocess.run([sys.executable, "-m", "legacy_graph", *args], capture_output=True, text=True, cwd=cwd, timeout=120)


def test_cli_build_succeeds_and_prints_a_summary(world, tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg_dict(world, tmp_path / "out")), encoding="utf-8")
    r = run_cli("build", "--config", str(p))
    assert r.returncode == 0, r.stderr
    assert "nodes" in r.stdout and "3 rejected records" in r.stdout and "rejected.jsonl" in r.stderr
    assert (tmp_path / "out" / "db" / "codegraph.sqlite").exists()


def test_cli_validate_config_and_exit_codes(world, tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg_dict(world, tmp_path / "out")), encoding="utf-8")
    ok = run_cli("validate-config", "--config", str(p))
    assert ok.returncode == 0 and "2 repositories" in ok.stdout
    p.write_text(json.dumps({"version": 1}), encoding="utf-8")
    bad = run_cli("validate-config", "--config", str(p))
    assert bad.returncode == 2 and "$.output" in bad.stderr and "$.repositories" in bad.stderr
    p.write_text(json.dumps(cfg_dict(world, tmp_path / "out2", mode="fail")), encoding="utf-8")
    failed = run_cli("build", "--config", str(p))
    assert failed.returncode == 1 and "build failed" in failed.stderr and "exit code 3" in failed.stderr


def test_cli_version():
    r = run_cli("--version")
    assert r.returncode == 0 and r.stdout.startswith("legacy-graph ")
