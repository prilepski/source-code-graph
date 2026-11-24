"""The project-build adapter on real, license-gated open-source repositories (Phase 2 exit evidence).

Assertions are invariants of the adapter rather than exact counts, plus a few facts about the pinned commits that were checked
by hand (see the comments). The repositories are checked out sparsely: only the file types a technology needs are present, so
membership edges to other file types are legitimately unresolved.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path, PurePosixPath

import pytest

import fetch
from legacy_graph.adapters import project_build as pb
from legacy_graph.jsonl import read_jsonl

TECHS = ["build_project_metadata", "csharp_dotnet", "tsql_ssdt", "vb6_com"]
KNOWN_KINDS = {"missing_file", "missing_project_reference", "missing_project_file", "unsupported_project_type", "outside_repository",
               "unexpanded_variable", "unexpanded_property", "missing_import", "com_reference_without_guid"}


@pytest.fixture(scope="module")
def corpus_cache():
    return {}


ROOTS = {"tsql_ssdt": "samples/databases/wide-world-importers"}       # the tree is shared by every technology of the same repository


def run_on(tech, tmp_path_factory, cache):
    if tech not in cache:
        c = fetch.fetch_technology(tech)
        out = tmp_path_factory.mktemp(f"pb-{tech}")
        stats = pb.run("corp", c.path / ROOTS.get(tech, ""), out)
        load = lambda name: [r for _, r in read_jsonl(out / f"{name}.jsonl")]
        cache[tech] = (c, stats, {n: load(n) for n in ("nodes", "edges", "errors", "unresolved")})
    return cache[tech]


@pytest.mark.corpus
@pytest.mark.parametrize("tech", TECHS)
def test_every_project_file_is_read_without_errors(tech, tmp_path_factory, corpus_cache, corpus_verdict):
    c, stats, d = run_on(tech, tmp_path_factory, corpus_cache)
    root = ROOTS.get(tech, "")
    rel = (lambda p: p[len(root) + 1:]) if root else (lambda p: p)
    project_files = [rel(p) for p in c.files if PurePosixPath(p).suffix.lower() in pb.PROJECT_EXTS]
    assert project_files, "the corpus has no project files"
    assert d["errors"] == [], d["errors"][:3]
    nodes = {n["id"]: n for n in d["nodes"]}
    for p in project_files:
        n = nodes[f"project:corp/{p}"]
        assert n["props"].get("parsed", True) is True, p


@pytest.mark.corpus
@pytest.mark.parametrize("tech", TECHS)
def test_edges_are_well_formed_and_unresolved_kinds_are_known(tech, tmp_path_factory, corpus_cache, corpus_verdict):
    _, _, d = run_on(tech, tmp_path_factory, corpus_cache)
    node_ids = {n["id"] for n in d["nodes"]}
    for e in d["edges"]:
        assert all(x in node_ids or x.startswith("file:") for x in (e["from"], e["to"]))
        assert 0 < e["confidence"] <= 1
    assert {r["kind"] for r in d["unresolved"]} <= KNOWN_KINDS


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["build_project_metadata"])
def test_dnn_solutions_and_projects(tech, tmp_path_factory, corpus_cache, corpus_verdict):
    c, stats, d = run_on(tech, tmp_path_factory, corpus_cache)
    assert stats["solutions"] >= 4 and stats["projects"] >= 74                     # corpora.json: 4 .sln, 73 .csproj, 1 .vbproj
    projects = [n for n in d["nodes"] if n["label"] == "Project"]
    assert all(n["props"].get("assembly_name") and n["props"].get("target_frameworks") for n in projects)
    assert sum(1 for n in projects if n["props"]["sdk_style"]) > 10 and sum(1 for n in projects if not n["props"]["sdk_style"]) > 10   # both styles occur
    # every ProjectReference in the pinned commit resolves to a project in the repository (checked by hand)
    assert not [r for r in d["unresolved"] if r["kind"] == "missing_project_reference"]
    refs = Counter(e["rel"] for e in d["edges"])
    assert refs["REFERENCES_PROJECT"] >= 250 and refs["REFERENCES_ASSEMBLY"] >= 500 and refs["PART_OF_SOLUTION"] >= 80
    # the solutions list the same projects the disk holds: nearly every project file is in at least one solution
    in_solution = {e["from"] for e in d["edges"] if e["rel"] == "PART_OF_SOLUTION"}
    assert len(in_solution) >= 0.9 * len(projects)


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["csharp_dotnet"])
def test_dnn_missing_sources_come_only_from_one_stale_project(tech, tmp_path_factory, corpus_cache, corpus_verdict):
    """`log4net.vs2010.csproj` lists `Appender\\X.cs`, but the files are under `log4net/Appender/`: the project is stale upstream.
    Every other project's .cs files resolve, which exercises case-insensitive and glob resolution on thousands of paths."""
    c, _, d = run_on(tech, tmp_path_factory, corpus_cache)
    missing_cs = {r["file"] for r in d["unresolved"] if r["kind"] == "missing_file" and r["text"].lower().endswith(".cs")}
    assert missing_cs <= {"corp/DNN Platform/DotNetNuke.Log4net/log4net.vs2010.csproj"}
    members = sum(1 for e in d["edges"] if e["rel"] == "MEMBER_OF_PROJECT")
    assert members > 3000


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_wwi_sqlprojects_own_every_sql_file(tech, tmp_path_factory, corpus_cache, corpus_verdict):
    c, stats, d = run_on(tech, tmp_path_factory, corpus_cache)
    assert d["unresolved"] == []
    sql_files = {f"file:corp/{p[len(ROOTS[tech]) + 1:]}" for p in c.files if p.lower().endswith(".sql")}
    members = {e["from"] for e in d["edges"] if e["rel"] == "MEMBER_OF_PROJECT"}
    assert len(members) >= 368 and {m for m in members if m.lower().endswith(".sql")} <= sql_files
    assert {n["props"]["language"] for n in d["nodes"] if n["label"] == "Project"} == {"sql"}
    assert any(n["label"] == "Database" for n in d["nodes"])


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["vb6_com"])
def test_vb6_projects_groups_and_members(tech, tmp_path_factory, corpus_cache, corpus_verdict):
    c, stats, d = run_on(tech, tmp_path_factory, corpus_cache)
    assert stats["projects"] >= 18 and stats["solutions"] >= 2                     # corpora.json: 18 .vbp, 2 .vbg
    members = [e for e in d["edges"] if e["rel"] == "MEMBER_OF_PROJECT"]
    assert len(members) >= 900
    # only file types the sparse checkout leaves out may be missing: every listed .cls and .bas exists (case-insensitively)
    missing_ext = {PurePosixPath(r["text"].replace("\\", "/")).suffix.lower() for r in d["unresolved"] if r["kind"] == "missing_file"}
    assert missing_ext <= {".frm", ".res", ".ctl", ".pag", ".dob", ".dsr", ".frx", ".ico"}
    assert any(e["rel"] == "REFERENCES_PROJECT" for e in d["edges"]) and any(n["label"] == "ComComponent" for n in d["nodes"])
