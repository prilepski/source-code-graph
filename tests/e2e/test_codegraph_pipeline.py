"""End to end with the REAL codegraph: classifier + project-build + codegraph + SQLite. Skipped when codegraph is not installed."""
from __future__ import annotations

import json

import pytest

from legacy_graph import config, loader, orchestrator

pytestmark = pytest.mark.codegraph
MSB = 'xmlns="http://schemas.microsoft.com/developer/msbuild/2003"'

FILES = {
    "src/Lib/Lib.csproj": f'<Project {MSB}><PropertyGroup><AssemblyName>Acme.Lib</AssemblyName></PropertyGroup><ItemGroup><Compile Include="Calc.cs" /></ItemGroup></Project>',
    "src/Lib/Calc.cs": "namespace Acme.Lib\n{\n    public interface ICalc { int Add(int a, int b); }\n    public class Calc : ICalc\n    {\n"
                       "        public int Add(int a, int b) { return Helper.Twice(a) + b; }\n        public int Add(int a, int b, int c) { return Add(a, b) + c; }\n    }\n"
                       "    public static class Helper\n    {\n        public static int Twice(int x) { return x * 2; }\n    }\n}\n",
    "src/App/App.csproj": f'<Project {MSB}><PropertyGroup><AssemblyName>Acme.App</AssemblyName></PropertyGroup><ItemGroup><Compile Include="Program.cs" /><Compile Include="Report.vb" />'
                          '<ProjectReference Include="..\\Lib\\Lib.csproj" /></ItemGroup></Project>',
    "src/App/Program.cs": "using Acme.Lib;\nnamespace Acme.App\n{\n    public class Program : Calc\n    {\n        public static void Main(string[] args)\n        {\n"
                          "            var c = new Calc();\n            System.Console.WriteLine(c.Add(1, 2));\n            var o = new Acme.Other.Other();\n            o.Ping();\n"
                          "        }\n    }\n}\n",
    "src/App/Report.vb": "Imports Acme.Lib\nNamespace Acme.App\n    Public Class Report\n        Inherits Calc\n    End Class\nEnd Namespace\n",
    "src/Other/Other.csproj": f'<Project {MSB}><PropertyGroup><AssemblyName>Acme.Other</AssemblyName></PropertyGroup><ItemGroup><Compile Include="Other.cs" /></ItemGroup></Project>',
    "src/Other/Other.cs": "namespace Acme.Other\n{\n    public class Other\n    {\n        public void Ping() { }\n    }\n}\n",
    "web/app.js": "function twice(x) { return x * 2; }\nfunction total(a) { return twice(a) + 1; }\nclass Widget { render() { return total(3); } }\n",
    "web/jquery.min.js": "var j=1;\n",
}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("cge2e")
    repo = tmp / "src" / "shop"
    for rel, text in FILES.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    cfgp = tmp / "config.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out"), "keep_intermediate": True},
                                "repositories": [{"name": "shop", "path": str(repo)}],
                                "adapters": [{"builtin": "project-build"}, {"builtin": "codegraph"}]}), encoding="utf-8")
    before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
    res = orchestrator.run_build(config.load_config(cfgp))
    return res, repo, before


def q(res, sql, *a):
    con = loader.open_readonly(res.layout.db)
    try:
        return con.execute(sql, a).fetchall()
    finally:
        con.close()


def test_nothing_is_rejected_and_the_repository_is_untouched(built):
    res, repo, before = built
    assert res.assembled.rejections == [], [r.reason for r in res.assembled.rejections]
    assert sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*")) == before and not (repo / ".codegraph").exists()


def test_types_and_methods_carry_assembly_names_from_the_project_files(built):
    res, _, _ = built
    keys = {r[0] for r in q(res, "SELECT key FROM v_nodes WHERE label IN ('DotnetType','DotnetMethod')")}
    assert {"dotnet:acme.lib:Acme.Lib.Calc", "dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)", "dotnet:acme.lib:Acme.Lib.Calc.Add(int,int,int)",
            "dotnet:acme.lib:Acme.Lib.Helper.Twice(int)", "dotnet:acme.app:Acme.App.Program.Main(string[])", "dotnet:acme.app:Acme.App.Report"} <= keys


def test_calls_inheritance_and_instantiation_between_projects(built):
    res, _, _ = built
    rows = set(q(res, "SELECT rel, src_key, dst_key FROM v_edges_named WHERE evidence_class='codegraph'"))
    assert ("CALLS", "dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)", "dotnet:acme.lib:Acme.Lib.Helper.Twice(int)") in rows
    assert ("INHERITS", "dotnet:acme.app:Acme.App.Program", "dotnet:acme.lib:Acme.Lib.Calc") in rows
    assert ("INHERITS", "dotnet:acme.app:Acme.App.Report", "dotnet:acme.lib:Acme.Lib.Calc") in rows         # VB.NET too
    assert ("IMPLEMENTS", "dotnet:acme.lib:Acme.Lib.Calc", "dotnet:acme.lib:Acme.Lib.ICalc") in rows
    assert ("INSTANTIATES", "dotnet:acme.app:Acme.App.Program.Main(string[])", "dotnet:acme.lib:Acme.Lib.Calc") in rows


def test_no_cross_assembly_call_exists_without_a_project_reference(built):
    """App references Lib but not Other: whatever codegraph resolved, no CALLS/INSTANTIATES edge from App to Other may remain."""
    res, _, _ = built
    bad = q(res, "SELECT src_key, dst_key FROM v_edges_named WHERE rel IN ('CALLS','INSTANTIATES') AND src_key LIKE 'dotnet:acme.app:%' AND dst_key LIKE 'dotnet:acme.other:%'")
    assert bad == []
    st = res.coverage["adapters"]["codegraph"]["shop"]
    assert st["mapped"]["cross_assembly"].get("supported", 0) >= 1


def test_javascript_functions_and_classes(built):
    res, _, _ = built
    rows = set(q(res, "SELECT rel, src_key, dst_key FROM v_edges_named WHERE src_key LIKE 'js:%' AND rel='CALLS'"))
    assert ("CALLS", "js:shop/web/app.js:total", "js:shop/web/app.js:twice") in rows and ("CALLS", "js:shop/web/app.js:Widget.render", "js:shop/web/app.js:total") in rows
    assert q(res, "SELECT COUNT(*) FROM v_nodes WHERE key LIKE 'js:shop/web/jquery.min.js%'") == [(0,)]          # vendor is not indexed


def test_files_membership_and_the_coverage_report(built):
    res, _, _ = built
    st = res.coverage["adapters"]["codegraph"]["shop"]
    assert st["files_indexed"] == st["staged"] == 5 and st["vendor_left_out"] == 1 and st["project_data"]["available"] and st["codegraph_version"] == "1.6.2"
    assert q(res, "SELECT dst_key FROM v_edges_named WHERE rel='MEMBER_OF_PROJECT' AND src_key='dotnet:acme.lib:Acme.Lib.Calc'") == [("project:shop/src/Lib/Lib.csproj",)]
    assert "## Adapter codegraph on shop" in (res.layout.reports / "coverage.md").read_text(encoding="utf-8")


def test_rebuild_gives_the_same_database(built, tmp_path):
    res, repo, _ = built
    cfgp = tmp_path / "again.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp_path / "out2")}, "repositories": [{"name": "shop", "path": str(repo)}],
                                "adapters": [{"builtin": "project-build"}, {"builtin": "codegraph"}]}), encoding="utf-8")
    assert orchestrator.run_build(config.load_config(cfgp)).stats.content_hash == res.stats.content_hash


def test_windows_line_endings_give_the_same_graph_as_unix_ones(tmp_path):
    """codegraph attributes some calls to the wrong enclosing function when the file has CRLF line endings (found as a Windows-only difference in
    CI, then reduced to tests/fixtures/crlf_reproducer.js). The staging copy is normalised, so a repository with either gives the same graph."""
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "fixtures" / "crlf_reproducer.js").read_bytes().decode("utf-8").replace("\r\n", "\n")
    edge_sets = {}
    for name, eol in (("lf", "\n"), ("crlf", "\r\n")):
        repo = tmp_path / name / "r"
        (repo / "web").mkdir(parents=True)
        (repo / "web" / "svc.js").write_bytes(f"export function getServers() {{ return 1; }}{eol}".encode())
        (repo / "web" / "a.js").write_bytes(text.replace("\n", eol).encode())
        cfgp = tmp_path / f"{name}.json"
        cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp_path / f"out-{name}")}, "repositories": [{"name": "r", "path": str(repo)}],
                                    "adapters": [{"builtin": "codegraph"}]}), encoding="utf-8")
        before = (repo / "web" / "a.js").read_bytes()
        res = orchestrator.run_build(config.load_config(cfgp))
        edge_sets[name] = sorted(q(res, "SELECT rel, src_key, dst_key FROM v_edges_named WHERE evidence_class='codegraph'"))
        assert (repo / "web" / "a.js").read_bytes() == before                                       # the repository file is untouched
    assert edge_sets["lf"] and edge_sets["lf"] == edge_sets["crlf"]
