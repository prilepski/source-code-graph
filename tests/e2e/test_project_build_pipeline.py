"""End to end: classifier + built-in project-build adapter + SQLite, queried the way a user would."""
from __future__ import annotations

import json

import pytest

import project_repo
from legacy_graph import cli, config, loader, orchestrator


class Db:
    """Opens a fresh read-only connection per call: Windows cannot delete a database file that is still open, and the
    rebuild tests below replace it."""

    def __init__(self, path):
        self.path = path

    def execute(self, sql, params=()):
        con = loader.open_readonly(self.path)
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("pbe2e")
    root = project_repo.write_repo(tmp / "src" / "demo", extra={"packages/Vendor/Vendor.csproj": "<Project/>\n", "bin/Debug/x.dll": "binary"})
    (root / "bin/Debug/x.dll").write_bytes(b"MZ\x00\x00")
    cfgp = tmp / "config.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out")},
                                "repositories": [{"name": "demo", "path": str(root)}],
                                "adapters": [{"builtin": "project-build"}]}), encoding="utf-8")
    res = orchestrator.run_build(config.load_config(cfgp))
    return res, Db(res.layout.db), cfgp


def q(con, sql, *a):
    return con.execute(sql, a)


def test_nothing_is_rejected(built):
    res, _, _ = built
    assert res.assembled.rejections == [], [r.reason for r in res.assembled.rejections]


def test_membership_edges_point_at_classified_file_nodes(built):
    _, con, _ = built
    rows = q(con, "SELECT src_key, dst_key FROM v_edges_named WHERE rel='MEMBER_OF_PROJECT' AND dst_key='project:demo/src/App/App.csproj' ORDER BY src_key")
    assert [r[0] for r in rows] == ["file:demo/src/App/Program.cs", "file:demo/src/App/Scripts/a.js", "file:demo/src/App/Scripts/sub/b.js",
                                    "file:demo/src/App/notes.txt", "file:demo/src/App/web.config", "file:demo/src/Lib/Shared.cs"]


def test_projects_carry_the_origin_of_their_file(built):
    _, con, _ = built
    assert q(con, "SELECT origin FROM v_nodes WHERE key='project:demo/packages/Vendor/Vendor.csproj'") == [("vendor",)]
    assert q(con, "SELECT origin FROM v_nodes WHERE key='project:demo/src/App/App.csproj'") == [("first-party",)]


def test_solution_filter_and_file_columns(built):
    _, con, _ = built
    assert q(con, "SELECT solution, repo, file FROM v_nodes WHERE key='project:demo/db/Db.sqlproj'") == [("App", "demo", "demo/db/Db.sqlproj")]
    names = [r[0] for r in q(con, "SELECT name FROM v_nodes WHERE label='Project' AND solution='App' ORDER BY name")]
    assert names == ["App", "Db", "Native"]                      # Lib is in two solutions and so carries none


def test_unresolved_and_errors_are_in_the_database(built):
    _, con, _ = built
    kinds = dict(q(con, "SELECT kind, COUNT(*) FROM unresolved GROUP BY kind"))
    assert kinds["missing_file"] == 3 and kinds["missing_project_reference"] == 1 and kinds["outside_repository"] == 2
    assert q(con, "SELECT COUNT(*) FROM unresolved u JOIN nodes n ON n.id = u.src") == [(13,)]
    errs = q(con, "SELECT f.path FROM errors e JOIN files f ON f.id = e.file_id ORDER BY 1")
    assert errs == [("demo/bad/Bomb.csproj",), ("demo/bad/Broken.csproj",)]


def test_dependency_questions_are_plain_sql(built):
    """Who depends on Lib.csproj? Which assemblies does App.csproj reference?"""
    _, con, _ = built
    deps = q(con, "SELECT src_key FROM v_edges_named WHERE rel='REFERENCES_PROJECT' AND dst_key='project:demo/src/Lib/Lib.csproj' ORDER BY src_key")
    assert {r[0] for r in deps} == {"project:demo/db/Db.sqlproj", "project:demo/src/App/App.csproj"}
    asm = q(con, "SELECT dst_name FROM v_edges_named WHERE rel='REFERENCES_ASSEMBLY' AND src_key='project:demo/src/App/App.csproj' ORDER BY dst_name")
    assert [r[0] for r in asm] == ["Debug.Only", "Newtonsoft.Json", "Scripting", "System.Data"]


def test_search_finds_projects_and_assemblies(built):
    _, con, _ = built
    hits = {r[0] for r in q(con, "SELECT n.key FROM nodes_fts f JOIN nodes n ON n.id=f.rowid WHERE nodes_fts MATCH 'newtonsoft'")}
    assert "assembly:newtonsoft.json" in hits


def test_coverage_report_counts_the_new_node_and_edge_kinds(built):
    res, _, _ = built
    cov = res.coverage
    assert cov["nodes_by_label_and_origin"]["Project/first-party"] == 8 and cov["nodes_by_label_and_origin"]["Solution/first-party"] == 3
    assert cov["edges_by_rel_and_evidence"]["PART_OF_SOLUTION/parser"] == 7
    assert cov["edge_producers"]["project-build@1.0"] > 0 and cov["unresolved_references"] == 13 and cov["parse_errors"] == 2


def test_rebuild_is_identical(built, tmp_path):
    res, _, cfgp = built
    again = orchestrator.run_build(config.load_config(cfgp))
    assert again.stats.content_hash == res.stats.content_hash


def test_cli_build_with_the_builtin_adapter(built, capsys):
    _, _, cfgp = built
    assert cli.main(["build", "--config", str(cfgp)]) == 0
    assert "0 rejected records" in capsys.readouterr().out
