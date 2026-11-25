"""The project-build adapter on a fixture repository (tests/project_repo.py): what it emits, with which confidence, and what it
refuses to guess."""
from __future__ import annotations

import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest

import project_repo
from legacy_graph import config
from legacy_graph.adapters import project_build as pb
from legacy_graph.jsonl import read_jsonl


def load(out: Path) -> dict:
    d = {}
    for name in ("nodes", "edges", "errors", "unresolved"):
        d[name] = [r for _, r in read_jsonl(out / f"{name}.jsonl")]
    return d


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    root = tmp_path_factory.mktemp("pb") / "repo"
    project_repo.write_repo(root)
    out = root.parent / "out"
    stats = pb.run("demo", root, out)
    return {"root": root, "out": out, "stats": stats, **load(out)}


def short(node_id: str) -> str:
    """Drop the `project:` / `file:` / `solution:` prefix (they are all `demo/...`); keep `assembly:`, `com:` and `sqldb:`."""
    head, _, rest = node_id.partition(":")
    return rest if head in ("project", "file", "solution") else node_id


def edges(result, rel):
    """(from, to) -> the last edge between them; use result["edges"] directly when several edges share endpoints."""
    return {(short(e["from"]), short(e["to"])): e for e in result["edges"] if e["rel"] == rel}


def conf(result, rel, frm, to):
    return edges(result, rel)[(f"demo/{frm}", to if ":" in to else f"demo/{to}")]["confidence"]


def test_counts(result):
    assert result["stats"] == {"projects": 8, "solutions": 3, "unparsed_projects": 1, "nodes": 29, "edges": 55, "errors": 2, "unresolved": 13}


def test_projects_solutions_and_properties(result):
    nodes = {n["id"]: n for n in result["nodes"]}
    app = nodes["project:demo/src/App/App.csproj"]["props"]
    assert app == {"name": "App", "kind": "csproj", "language": "csharp", "sdk_style": False, "output_type": "Exe", "root_namespace": "Acme",
                   "assembly_name": "Acme.App", "project_guid": "11111111-1111-1111-1111-111111111111", "target_frameworks": ["net48"],
                   "solution": "App"}
    lib = nodes["project:demo/src/Lib/Lib.csproj"]["props"]
    assert lib["sdk_style"] and lib["target_frameworks"] == ["netstandard2.0", "net6.0"]
    assert "solution" not in lib                                         # in two solutions: the PART_OF_SOLUTION edges say which
    db = nodes["project:demo/db/Db.sqlproj"]["props"]
    assert db["language"] == "sql" and db["database"] == "Db" and db["sqlcmd_variables"] == {"Env": "dev"}
    assert db["dsp"].endswith("Sql130DatabaseSchemaProvider")
    native = nodes["project:demo/native/Native.vcxproj"]["props"]
    assert native["parsed"] is False and native["language"] == "cpp"      # listed by a solution, not read
    assert nodes["project:demo/bad/Broken.csproj"]["props"]["parsed"] is False
    assert nodes["project:demo/vb/Lib/Lib.vbp"]["props"] == {"name": "Lib", "kind": "vbp", "language": "vb6", "vb6_name": "VbLib",
                                                              "project_type": "OleDll", "output": "VbLib.dll", "version": "1.2.3", "solution": "Group"}
    # two solutions with the same stem: the second is named by its path
    assert {nodes[k]["props"]["name"] for k in nodes if k.startswith("solution:")} == {"App", "other/App", "Group"}
    assert nodes["solution:demo/App.sln"]["props"] == {"name": "App", "format_version": "12.00", "visual_studio_version": "12.0.21005.1", "project_count": 4}
    assert nodes["solution:demo/vb/Group.vbg"]["props"]["startup_project"] == "App\\App.vbp"


def test_solution_membership_and_dependencies(result):
    part = {(a, b) for a, b in edges(result, "PART_OF_SOLUTION")}
    assert part == {("demo/src/App/App.csproj", "demo/App.sln"), ("demo/src/Lib/Lib.csproj", "demo/App.sln"), ("demo/db/Db.sqlproj", "demo/App.sln"),
                    ("demo/native/Native.vcxproj", "demo/App.sln"), ("demo/src/Lib/Lib.csproj", "demo/other/App.sln"),
                    ("demo/vb/App/App.vbp", "demo/vb/Group.vbg"), ("demo/vb/Lib/Lib.vbp", "demo/vb/Group.vbg")}
    assert conf(result, "REFERENCES_PROJECT", "src/App/App.csproj", "src/Lib/Lib.csproj") in (0.9, 1.0)
    dep = [e for e in result["edges"] if e["rel"] == "REFERENCES_PROJECT" and e["evidence"]["snippet"] == "solution build dependency"]
    assert len(dep) == 1 and dep[0]["confidence"] == 0.9 and dep[0]["evidence"]["file"] == "demo/App.sln"


def test_project_references_resolve_case_insensitively_and_by_guid(result):
    refs = {(short(e["from"]), short(e["to"]), e["evidence"]["snippet"]) for e in result["edges"] if e["rel"] == "REFERENCES_PROJECT"}
    assert ("demo/src/App/App.csproj", "demo/src/Lib/Lib.csproj", '<ProjectReference Include="..\\LIB\\lib.csproj">') in refs
    assert ("demo/db/Db.sqlproj", "demo/src/Lib/Lib.csproj", '<ProjectReference Include="..\\src\\Lib\\Lib.csproj">') in refs
    assert ("demo/vb/App/App.vbp", "demo/vb/Lib/Lib.vbp", "<ProjectReference Include=\"..\\Lib\\Lib.vbp\">") in refs


def test_vb6_dll_name_match_is_lower_confidence_than_an_explicit_reference(result):
    e = [e for e in result["edges"] if e["rel"] == "REFERENCES_PROJECT" and e["from"] == "project:demo/vb/App/App.vbp"]
    assert sorted(x["confidence"] for x in e) == [0.8, 1.0]
    assert any("DLL name" in x["evidence"]["snippet"] for x in e)


def test_assemblies_frameworks_and_com(result):
    assert {t for (f, t) in edges(result, "REFERENCES_ASSEMBLY") if f == "demo/src/App/App.csproj"} == {
        "assembly:system.data", "assembly:newtonsoft.json", "assembly:debug.only", "com:typelib:420b2830-e718-11cf-893d-00a0c9054228"}
    assert conf(result, "REFERENCES_ASSEMBLY", "src/App/App.csproj", "assembly:debug.only") == 0.8       # under a Condition
    nj = edges(result, "REFERENCES_ASSEMBLY")[("demo/src/App/App.csproj", "assembly:newtonsoft.json")]
    assert "HintPath" in nj["evidence"]["snippet"] and nj["evidence"]["line"] == 13
    assert conf(result, "REFERENCES_ASSEMBLY", "src/Lib/Lib.csproj", "assembly:dapper") == 0.9           # PackageReference
    assert {t for (f, t) in edges(result, "TARGETS_FRAMEWORK") if f == "demo/src/Lib/Lib.csproj"} == {"assembly:netstandard2.0", "assembly:net6.0"}
    nodes = {n["id"]: n for n in result["nodes"]}
    assert nodes["assembly:net48"]["props"] == {"name": "net48", "kind": "framework"}
    assert nodes["assembly:newtonsoft.json"]["props"] == {"name": "Newtonsoft.Json"}                      # spelling kept, id case-folded
    assert nodes["com:typelib:831fdd16-0c5c-11d2-a9fc-0000f8754da1"]["props"]["name"] == "MSCOMCTL.OCX"
    assert nodes["sqldb:master"]["label"] == "Database"
    assert ("demo/db/Db.sqlproj", "sqldb:master") in edges(result, "DEPENDS_ON")


def test_builds_has_lower_confidence_when_the_name_is_assumed(result):
    assert conf(result, "BUILDS", "src/App/App.csproj", "assembly:acme.app") == 1.0                       # $(RootNamespace).App expanded
    assert conf(result, "BUILDS", "src/Lib/Lib.csproj", "assembly:lib") == 0.7                            # no AssemblyName: file name assumed
    assert conf(result, "BUILDS", "vb/Lib/Lib.vbp", "assembly:vblib.dll") == 1.0
    assert conf(result, "BUILDS", "vb/App/App.vbp", "assembly:vbapp.exe") == 0.7                          # derived from Name and Type


def test_membership_explicit_glob_link_conditional_and_implicit(result):
    m = defaultdict(set)
    for (f, p), e in edges(result, "MEMBER_OF_PROJECT").items():
        m[p].add((f, e["confidence"]))
    app = {f.removeprefix("demo/") : c for f, c in m["demo/src/App/App.csproj"]}
    assert app == {"src/App/Program.cs": 1.0, "src/Lib/Shared.cs": 1.0, "src/App/Scripts/a.js": 1.0, "src/App/Scripts/sub/b.js": 1.0,
                   "src/App/web.config": 0.8, "src/App/notes.txt": 1.0}
    lib = {f.removeprefix("demo/"): c for f, c in m["demo/src/Lib/Lib.csproj"]}
    assert lib == {"src/Lib/L.cs": 0.9, "src/Lib/Sub/M.cs": 0.9, "src/Lib/Shared.cs": 0.9}               # Legacy/ removed, obj/ skipped
    assert ("demo/src/Lib/Shared.cs", "demo/src/App/App.csproj") in edges(result, "MEMBER_OF_PROJECT")      # shared file: two projects
    sql = {f.removeprefix("demo/") for f, _ in m["demo/db/Db.sqlproj"]}
    assert sql == {"db/Tables/T.sql", "db/Script.PostDeployment1.sql"}
    vb = {f.removeprefix("demo/") for f, _ in m["demo/vb/Lib/Lib.vbp"]}
    assert vb == {"vb/Lib/CFoo.cls", "vb/Lib/modUtil.bas"}


def test_imports_that_resolve_in_the_repository_become_edges(result):
    assert set(edges(result, "IMPORTS")) == {("demo/src/App/App.csproj", "demo/src/common.targets")}


def test_nothing_unresolvable_is_guessed_it_is_listed(result):
    got = {(r["kind"], r["text"]) for r in result["unresolved"]}
    assert got == {
        ("missing_file", "Tables\\Gone.sql"), ("missing_file", "Missing.cs"), ("missing_file", "CGone.cls"),
        ("com_reference_without_guid", "NoGuid"), ("unexpanded_variable", "$(SolutionDir)Gen.cs"),
        ("outside_repository", "..\\..\\..\\outside.cs"), ("outside_repository", "..\\..\\..\\OtherRepo\\X.csproj"),
        ("missing_import", "..\\absent.targets"), ("missing_project_reference", "..\\Nowhere\\Nowhere.csproj"),
        ("missing_project_file", "src\\Gone\\Gone.csproj"), ("unsupported_project_type", "http://localhost/site"),
        ("missing_project_file", "App2\\X.vbp"), ("missing_project_file", "Missing\\M.vbp")}
    assert ("missing_file", "does-not-exist.txt") not in got              # a missing `None` item is not worth reporting
    assert all(r["file"].startswith("demo/") and r["line"] >= 1 for r in result["unresolved"])


def test_broken_and_hostile_projects_are_errors_not_failures(result):
    by_file = {e["file"]: e["message"] for e in result["errors"]}
    assert "mismatched tag" in by_file["demo/bad/Broken.csproj"]
    assert "entity declarations" in by_file["demo/bad/Bomb.csproj"]
    assert all(e["line"] == 1 for e in result["errors"])


def test_every_edge_endpoint_is_a_node_except_files(result):
    ids_ = {n["id"] for n in result["nodes"]}
    for e in result["edges"]:
        assert all(x in ids_ or x.startswith("file:") for x in (e["from"], e["to"])), e
        assert 0 < e["confidence"] <= 1 and e["evidence_class"] in ("parser", "config", "structural")


def test_every_project_is_contained_in_the_repository(result):
    contained = {e["to"] for e in result["edges"] if e["rel"] == "CONTAINS" and e["from"] == "repo:demo"}
    assert {n["id"] for n in result["nodes"] if n["label"] in ("Project", "Solution")} <= contained


def test_output_is_deterministic(result, tmp_path):
    again = tmp_path / "again"
    pb.run("demo", result["root"], again)
    for name in ("nodes", "edges", "errors", "unresolved"):
        assert (again / f"{name}.jsonl").read_bytes() == (result["out"] / f"{name}.jsonl").read_bytes()


# ---- --files-from: only classified files get edges; origin is inherited
def test_files_from_limits_membership_to_classified_files_and_carries_origin(tmp_path):
    root = project_repo.write_repo(tmp_path / "repo")
    listing = tmp_path / "nodes.jsonl"
    keep = [p for p in sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) if p != "src/App/Program.cs"]
    with open(listing, "w", encoding="utf-8") as f:
        for p in keep:
            origin = "vendor" if p == "src/Lib/Lib.csproj" else "first-party"
            f.write(json.dumps({"type": "node", "label": "File", "id": f"file:demo/{p}", "origin": origin, "props": {"path": p, "name": p}}) + "\n")
    stats = pb.run("demo", root, tmp_path / "out", listing)
    d = load(tmp_path / "out")
    members = {e["from"] for e in d["edges"] if e["rel"] == "MEMBER_OF_PROJECT"}
    assert "file:demo/src/App/Program.cs" not in members                  # not in the classifier's list: no (dangling) edge
    assert ("missing_file", "Program.cs") in {(r["kind"], r["text"]) for r in d["unresolved"]}
    lib = next(n for n in d["nodes"] if n["id"] == "project:demo/src/Lib/Lib.csproj")
    assert lib["origin"] == "vendor"
    assert stats["projects"] == 8


# ---- command line
def run_cli(*args, cwd=None):
    return subprocess.run([sys.executable, "-I", "-m", "legacy_graph.adapters.project_build", *args], capture_output=True, text=True, cwd=cwd)


def test_cli_succeeds_and_prints_a_summary(tmp_path):
    root = project_repo.write_repo(tmp_path / "repo")
    p = run_cli("--repo-name", "demo", "--repo-path", str(root), "--out", str(tmp_path / "out"))
    assert p.returncode == 0, p.stderr
    assert p.stdout.startswith("project-build demo: 8 projects, 3 solutions")
    assert (tmp_path / "out/nodes.jsonl").exists()


def test_cli_ignores_a_missing_files_from(tmp_path):
    root = project_repo.write_repo(tmp_path / "repo")
    p = run_cli("--repo-name", "demo", "--repo-path", str(root), "--out", str(tmp_path / "out"), "--files-from", str(tmp_path / "absent.jsonl"))
    assert p.returncode == 0


def test_cli_rejects_an_invalid_repository_name(tmp_path):
    root = project_repo.write_repo(tmp_path / "repo")
    p = run_cli("--repo-name", "Bad Name", "--repo-path", str(root), "--out", str(tmp_path / "out2"))
    assert p.returncode == 2 and "invalid repository name" in p.stderr


def test_an_empty_repository_is_not_an_error(tmp_path):
    (tmp_path / "repo").mkdir()
    stats = pb.run("demo", tmp_path / "repo", tmp_path / "out")
    assert stats["projects"] == 0 and stats["solutions"] == 0 and stats["errors"] == 0
    assert load(tmp_path / "out")["nodes"] == [{"type": "node", "id": "repo:demo", "label": "Repository", "props": {"name": "demo"}, "producer": "project-build@1.0"}]


def test_a_repository_cannot_shadow_the_adapters_imports(tmp_path):
    """The adapter runs with the repository as its working directory; `python -I` must keep that directory off sys.path."""
    root = project_repo.write_repo(tmp_path / "repo")
    marker = tmp_path / "pwned"
    for shadow in ("json.py", "xml.py", "legacy_graph.py", "re.py"):
        (root / shadow).write_text(f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit(99)\n", encoding="utf-8")
    p = run_cli("--repo-name", "demo", "--repo-path", str(root), "--out", str(tmp_path / "out"), cwd=root)
    assert p.returncode == 0, p.stderr
    assert not marker.exists()


# ---- built-in adapter in the configuration
def cfg(tmp_path, adapters):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp_path / "out")}, "repositories": [{"name": "demo", "path": str(tmp_path)}],
                             "adapters": adapters}), encoding="utf-8")
    return p


def test_builtin_adapter_gets_its_name_and_a_safe_command(tmp_path):
    c = config.load_config(cfg(tmp_path, [{"builtin": "project-build"}]))
    a = c.adapters[0]
    assert a.name == "project-build" and a.command[0] == sys.executable.replace("{", "{{").replace("}", "}}")
    assert a.command[1:4] == ("-I", "-m", "legacy_graph.adapters.project_build")
    assert "{work_dir}/classify/{repo_name}/nodes.jsonl" in a.command


def test_builtin_adapter_validation(tmp_path):
    with pytest.raises(config.ConfigError, match="unknown adapter 'nope'"):
        config.load_config(cfg(tmp_path, [{"builtin": "nope"}]))
    with pytest.raises(config.ConfigError, match="either 'builtin' or 'command'"):
        config.load_config(cfg(tmp_path, [{"builtin": "project-build", "command": ["x"]}]))
    ok = config.load_config(cfg(tmp_path, [{"builtin": "project-build", "name": "pb2", "repos": ["demo"]}]))
    assert ok.adapters[0].name == "pb2" and ok.adapters[0].repos == ("demo",)


# ---- names with dots, and scale
def test_database_names_with_dots_stay_one_name(tmp_path):
    root = project_repo.write_repo(tmp_path / "repo", extra={
        "db2/Acme.Orders.sqlproj": f'<Project {project_repo.MSB}><PropertyGroup><Name>Acme.Orders</Name></PropertyGroup>'
                                   '<ItemGroup><ArtifactReference Include="x\\Other.Db.dacpac" /></ItemGroup></Project>'})
    pb.run("demo", root, tmp_path / "out")
    ids_ = {n["id"] for n in load(tmp_path / "out")["nodes"] if n["label"] == "Database"}
    assert {"sqldb:acme.orders", "sqldb:other.db", "sqldb:db", "sqldb:master"} <= ids_


def test_hundreds_of_projects_and_thousands_of_files_are_fast(tmp_path):
    import time
    root = tmp_path / "repo"
    for i in range(200):
        d = root / f"p{i}"
        (d / "sub").mkdir(parents=True)
        files = [f"C{j}.cs" for j in range(40)] + [f"sub/D{j}.cs" for j in range(10)]
        for f in files:
            (d / f).write_text("class X {}\n")
        if i % 2:                                           # old-style: every file listed
            items = "".join(f'<Compile Include="{f.replace("/", chr(92))}" />' for f in files)
            body = f"<Project {project_repo.MSB}><PropertyGroup><AssemblyName>P{i}</AssemblyName></PropertyGroup><ItemGroup>{items}</ItemGroup></Project>"
        else:                                               # SDK-style: default globs
            body = '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net6.0</TargetFramework></PropertyGroup></Project>'
        (d / f"P{i}.csproj").write_text(body)
    t = time.perf_counter()
    stats = pb.run("demo", root, tmp_path / "out")
    took = time.perf_counter() - t
    members = [e for e in load(tmp_path / "out")["edges"] if e["rel"] == "MEMBER_OF_PROJECT"]
    assert stats["projects"] == 200 and len(members) == 200 * 50
    assert took < 10, f"{took:.1f}s"


def test_sdk_style_sql_projects_include_their_sql_files_by_default(tmp_path):
    root = project_repo.write_repo(tmp_path / "repo", extra={
        "sdk/Db.sqlproj": '<Project Sdk="Microsoft.Build.Sql/0.1.12"><PropertyGroup><Name>SdkDb</Name></PropertyGroup></Project>',
        "sdk/Tables/A.sql": "CREATE TABLE a (x int)", "sdk/obj/Gen.sql": "x", "sdk/readme.md": "x"})
    pb.run("demo", root, tmp_path / "out")
    members = {e["from"] for e in load(tmp_path / "out")["edges"] if e["rel"] == "MEMBER_OF_PROJECT" and e["to"] == "project:demo/sdk/Db.sqlproj"}
    assert members == {"file:demo/sdk/Tables/A.sql"}
