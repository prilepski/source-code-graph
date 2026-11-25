"""codegraph database -> nodes and edges: ids, overloads, evidence, and the policies measured on a reviewed sample."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from codegraph_db import Db
from legacy_graph.adapters.codegraph.mapping import Mapper
from legacy_graph.adapters.codegraph.projects import ProjectData, load_project_data
from legacy_graph.adapters.codegraph.reader import CodegraphDbError, read_db

SOURCES = {
    "src/Lib/Calc.cs": "namespace Acme.Lib\n{\n    public class Calc\n    {\n        public int Add(int a, int b) { return 1; }\n"
                       "        public int Add(int a, int b, int c) { return 2; }\n        public string Add(string s, List<int> xs = null) { return s; }\n    }\n}\n",
    "src/App/Program.cs": "namespace Acme.App\n{\n    public class Program\n    {\n        public void Main(string[] args) { }\n    }\n}\n",
    "src/Other/Other.cs": "namespace Acme.Other\n{\n    public class Other\n    {\n        public int Add(int a, int b) { return 1; }\n    }\n}\n",
}


def project_data() -> ProjectData:
    pd = ProjectData(available=True)
    pd.members = {"src/Lib/Calc.cs": ["project:w/src/Lib/Lib.csproj"], "src/App/Program.cs": ["project:w/src/App/App.csproj"],
                  "src/App/Legacy.vb": ["project:w/src/App/App.csproj"], "src/Other/Other.cs": ["project:w/src/Other/Other.csproj"]}
    pd.builds = {"project:w/src/Lib/Lib.csproj": "acme.lib", "project:w/src/App/App.csproj": "acme.app", "project:w/src/Other/Other.csproj": "acme.other"}
    pd.refs = {"project:w/src/App/App.csproj": {"project:w/src/Lib/Lib.csproj"}}
    return pd


def world(tmp_path: Path):
    """Lib.Calc (two overloads of Add + a third), App.Program, Other.Other, a JS file and a VB file."""
    for rel, text in SOURCES.items():
        p = tmp_path / "stage" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    d = Db()
    f_calc = d.n("f1", "file", "src/Lib/Calc.cs", "src/Lib/Calc.cs", 1)
    ns_lib = d.n("ns1", "namespace", "Acme.Lib", "src/Lib/Calc.cs", 1)
    calc = d.n("c1", "class", "Acme.Lib::Calc", "src/Lib/Calc.cs", 3, visibility="public")
    add2 = d.n("m1", "method", "Acme.Lib::Calc::Add", "src/Lib/Calc.cs", 5)
    add3 = d.n("m2", "method", "Acme.Lib::Calc::Add", "src/Lib/Calc.cs", 6)
    adds = d.n("m3", "method", "Acme.Lib::Calc::Add", "src/Lib/Calc.cs", 7)
    f_prog = d.n("f2", "file", "src/App/Program.cs", "src/App/Program.cs", 1)
    ns_app = d.n("ns2", "namespace", "Acme.App", "src/App/Program.cs", 1)
    prog = d.n("c2", "class", "Acme.App::Program", "src/App/Program.cs", 3)
    main = d.n("m4", "method", "Acme.App::Program::Main", "src/App/Program.cs", 5)
    f_oth = d.n("f3", "file", "src/Other/Other.cs", "src/Other/Other.cs", 1)
    other = d.n("c3", "class", "Acme.Other::Other", "src/Other/Other.cs", 3)
    oadd = d.n("m5", "method", "Acme.Other::Other::Add", "src/Other/Other.cs", 5)
    for child, parent in ((ns_lib, f_calc), (calc, ns_lib), (add2, calc), (add3, calc), (adds, calc), (ns_app, f_prog), (prog, ns_app), (main, prog),
                          (other, f_oth), (oadd, other)):
        d.e(parent, child, "contains")
    return d


def run(d: Db, tmp_path: Path, origins=None, projects=None):
    db = d.write(tmp_path / "x.db")
    return Mapper("w", read_db(db), tmp_path / "stage", origins or {}, projects or project_data()).run()


def edges(res, rel):
    return {(e["from"], e["to"]): e for e in res.edges.values() if e["rel"] == rel}


# ---------------- ids and nodes ----------------
def test_types_and_overloads_get_assembly_qualified_ids_with_parameter_types(tmp_path):
    res = run(world(tmp_path), tmp_path)
    ids_ = set(res.nodes)
    assert "dotnet:acme.lib:Acme.Lib.Calc" in ids_
    assert {"dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)", "dotnet:acme.lib:Acme.Lib.Calc.Add(int,int,int)",
            "dotnet:acme.lib:Acme.Lib.Calc.Add(string,List<int>)"} <= ids_
    n = res.nodes["dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)"]
    assert n["label"] == "DotnetMethod" and n["file"] == "w/src/Lib/Calc.cs" and n["line"] == 5
    assert n["props"] == {"name": "Add", "fqn": "Acme.Lib.Calc.Add", "kind": "method", "language": "csharp", "assembly": "acme.lib", "signature": "Add(int,int)"}
    assert res.nodes["dotnet:acme.lib:Acme.Lib.Calc"]["props"]["namespace"] == "Acme.Lib"
    assert res.stats["signatures"] == {"read": 5}


def test_unreadable_signatures_fall_back_to_a_line_suffix_and_are_counted(tmp_path):
    d = world(tmp_path)
    d.n("m9", "method", "Acme.Lib::Calc::Weird", "src/Lib/Calc.cs", 1)              # no `Weird(` near line 1
    d.n("m10", "method", "Acme.Lib::Calc::Weird", "src/Lib/Calc.cs", 2)
    res = run(d, tmp_path)
    assert {"dotnet:acme.lib:Acme.Lib.Calc.Weird", "dotnet:acme.lib:Acme.Lib.Calc.Weird#L2"} <= set(res.nodes)
    assert res.stats["signatures"]["unreadable"] == 2 and res.stats["id_collisions"] == 1


def test_files_without_project_data_use_the_unknown_assembly(tmp_path):
    res = run(world(tmp_path), tmp_path, projects=ProjectData())
    assert "dotnet:_:Acme.Lib.Calc" in res.nodes and "assembly" not in res.nodes["dotnet:_:Acme.Lib.Calc"]["props"]


def test_partial_classes_are_one_node_and_origin_follows_the_file(tmp_path):
    d = world(tmp_path)
    d.n("c9", "class", "Acme.Lib::Calc", "src/Lib/Calc.Part2.cs", 3)
    pd = project_data()
    pd.members["src/Lib/Calc.Part2.cs"] = ["project:w/src/Lib/Lib.csproj"]
    res = run(d, tmp_path, origins={"src/Lib/Calc.cs": "generated", "src/Lib/Calc.Part2.cs": "generated"}, projects=pd)    # the first file in path order owns the node
    assert [n for n in res.nodes if n.endswith("Acme.Lib.Calc")] == ["dotnet:acme.lib:Acme.Lib.Calc"]
    assert res.nodes["dotnet:acme.lib:Acme.Lib.Calc"]["origin"] == "generated"
    assert res.stats["nodes"]["partial_type_merged"] == 1


def test_fields_constants_imports_and_routes_are_not_nodes(tmp_path):
    d = world(tmp_path)
    for i, k in enumerate(("field", "constant", "enum_member", "import", "route")):
        d.n(f"x{i}", k, f"Acme.Lib::Calc::X{i}", "src/Lib/Calc.cs", 4)
    res = run(d, tmp_path)
    assert res.stats["skipped_nodes"] == {"csharp/field": 1, "csharp/constant": 1, "csharp/enum_member": 1, "csharp/import": 1, "csharp/route": 1,
                                          "csharp/namespace": 2}
    assert not [n for n in res.nodes if ".X" in n]


def test_properties_are_methods_without_a_signature(tmp_path):
    d = world(tmp_path)
    d.n("p1", "property", "Acme.Lib::Calc::Total", "src/Lib/Calc.cs", 4)
    res = run(d, tmp_path)
    n = res.nodes["dotnet:acme.lib:Acme.Lib.Calc.Total"]
    assert n["label"] == "DotnetMethod" and n["props"]["kind"] == "property" and "signature" not in n["props"]


# ---------------- structure ----------------
def test_containment_and_project_membership(tmp_path):
    res = run(world(tmp_path), tmp_path)
    c = {(e["from"], e["to"]) for e in res.edges.values() if e["rel"] == "CONTAINS"}
    assert ("file:w/src/Lib/Calc.cs", "dotnet:acme.lib:Acme.Lib.Calc") in c
    assert ("dotnet:acme.lib:Acme.Lib.Calc", "dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)") in c
    assert all(e["evidence_class"] == "structural" and e["confidence"] == 1.0 for e in res.edges.values() if e["rel"] == "CONTAINS")
    m = {(e["from"], e["to"]) for e in res.edges.values() if e["rel"] == "MEMBER_OF_PROJECT"}
    assert m == {("dotnet:acme.lib:Acme.Lib.Calc", "project:w/src/Lib/Lib.csproj"), ("dotnet:acme.app:Acme.App.Program", "project:w/src/App/App.csproj"),
                 ("dotnet:acme.other:Acme.Other.Other", "project:w/src/Other/Other.csproj")}


def test_nested_types_and_local_functions(tmp_path):
    d = world(tmp_path)
    inner = d.n("c8", "class", "Acme.Lib::Calc::Inner", "src/Lib/Calc.cs", 4)
    local = d.n("l1", "function", "Acme.Lib::Calc::Add::Helper", "src/Lib/Calc.cs", 5, name="Helper")
    d.e("c1", inner, "contains")
    d.e("m1", local, "contains")
    res = run(d, tmp_path)
    c = {(e["from"], e["to"]) for e in res.edges.values() if e["rel"] == "CONTAINS"}
    assert ("dotnet:acme.lib:Acme.Lib.Calc", "dotnet:acme.lib:Acme.Lib.Calc.Inner") in c              # a nested type is contained by its type
    assert ("file:w/src/Lib/Calc.cs", "dotnet:acme.lib:Acme.Lib.Calc.Add.Helper") in c                # a local function by its file


# ---------------- relationships and policies ----------------
def test_relationship_kinds_and_confidence_come_from_codegraph(tmp_path):
    d = world(tmp_path)
    d.e("m4", "m1", "calls", 5, 0.9, "instance-method", "c.Add")
    d.e("m4", "c1", "instantiates", 5, 0.8, "exact-match", "Calc")
    d.e("c2", "c1", "extends", 3, 0.7, "exact-match", "Calc")
    d.e("c2", "c3", "implements", 3, 0.6, "exact-match", "Other")
    d.e("m4", "c1", "references", 5, 0.9, "exact-match", "Calc")
    res = run(d, tmp_path)
    got = {(e["rel"], e["from"].split(":")[-1], e["to"].split(":")[-1], e["confidence"]) for e in res.edges.values() if e["evidence_class"] == "codegraph"}
    assert ("CALLS", "Acme.App.Program.Main(string[])", "Acme.Lib.Calc.Add(int,int)", 0.9) in got
    assert ("INSTANTIATES", "Acme.App.Program.Main(string[])", "Acme.Lib.Calc", 0.8) in got
    assert ("INHERITS", "Acme.App.Program", "Acme.Lib.Calc", 0.7) in got
    assert ("USES_TYPE", "Acme.App.Program.Main(string[])", "Acme.Lib.Calc", 0.9) in got
    e = [x for x in res.edges.values() if x["rel"] == "CALLS"][0]
    assert e["evidence"] == {"file": "w/src/App/Program.cs", "line": 5, "snippet": "c.Add [instance-method]"} and e["producer"] == "codegraph@1"


def test_a_call_between_assemblies_that_no_project_reference_connects_is_dropped_and_listed(tmp_path):
    d = world(tmp_path)
    d.e("m1", "m5", "calls", 5, 0.9, "instance-method", "x.Add")             # Lib -> Other: Lib references nothing
    d.e("m4", "m5", "calls", 5, 0.9, "instance-method", "x.Add")             # App -> Other: not referenced either
    d.e("m4", "m1", "calls", 5, 0.9, "instance-method", "c.Add")             # App -> Lib: referenced
    d.e("m4", "c3", "instantiates", 5, 0.9, "exact-match", "Other")          # App -> Other: dropped too
    res = run(d, tmp_path)
    calls = edges(res, "CALLS")
    assert list(calls) == [("dotnet:acme.app:Acme.App.Program.Main(string[])", "dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)")]
    assert not edges(res, "INSTANTIATES")
    assert res.stats["cross_assembly"] == {"unsupported": 3, "dropped": 3, "supported": 1}
    kinds = [(u["kind"], u["text"]) for u in res.unresolved.values()]
    assert sorted(kinds) == [("not_supported_by_project_references", "Other"), ("not_supported_by_project_references", "x.Add"),
                             ("not_supported_by_project_references", "x.Add")]            # one per source method


def test_other_relationships_between_unconnected_assemblies_are_kept_at_half_confidence(tmp_path):
    d = world(tmp_path)
    d.e("c1", "c3", "extends", 3, 0.9, "exact-match", "Other")
    res = run(d, tmp_path)
    e = edges(res, "INHERITS")[("dotnet:acme.lib:Acme.Lib.Calc", "dotnet:acme.other:Acme.Other.Other")]
    assert e["confidence"] == 0.45 and "no project reference" in e["evidence"]["snippet"]


def test_interface_dispatch_is_checked_in_the_implementers_direction(tmp_path):
    d = world(tmp_path)
    d.e("m1", "m4", "calls", 5, None, None, None, synth="interface-impl", provenance="heuristic")        # Lib iface -> App impl: App references Lib
    d.e("m1", "m5", "calls", 5, None, None, None, synth="interface-impl", provenance="heuristic")        # Lib iface -> Other impl: nobody references Lib
    res = run(d, tmp_path)
    c = edges(res, "CALLS")
    ok = c[("dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)", "dotnet:acme.app:Acme.App.Program.Main(string[])")]
    assert ok["confidence"] == 0.5 and "synthesised: interface-impl" in ok["evidence"]["snippet"] and "no project reference" not in ok["evidence"]["snippet"]
    weak = c[("dotnet:acme.lib:Acme.Lib.Calc.Add(int,int)", "dotnet:acme.other:Acme.Other.Other.Add(int,int)")]
    assert weak["confidence"] == 0.25                                                                    # kept (never dropped), halved


@pytest.mark.parametrize("ref,expected", [("x.ToString", 0.3), ("module.ModuleID.ToString", 0.3), ("this.ToString", 0.9), ("base.ToString", 0.9),
                                          ("ToString", 0.9), ("x.Add", 0.9)])
def test_receiver_qualified_calls_to_universal_object_members_are_weak(tmp_path, ref, expected):
    d = world(tmp_path)
    d.n("ts", "method", "Acme.Lib::Calc::ToString", "src/Lib/Calc.cs", 4)
    d.e("m4", "ts" if "ToString" in ref else "m1", "calls", 5, 0.9, "instance-method", ref)
    res = run(d, tmp_path)
    assert [e["confidence"] for e in res.edges.values() if e["rel"] == "CALLS"] == [expected]


def test_property_access_is_a_call_capped_at_0_7(tmp_path):
    d = world(tmp_path)
    d.n("p1", "property", "Acme.Lib::Calc::Total", "src/Lib/Calc.cs", 4)
    d.e("m4", "p1", "references", 5, 0.95, "exact-match", "c.Total")
    res = run(d, tmp_path)
    assert [e["confidence"] for e in res.edges.values() if e["rel"] == "CALLS"] == [0.7]


def test_endpoints_that_are_not_nodes_are_counted_not_emitted(tmp_path):
    d = world(tmp_path)
    d.n("k1", "constant", "Acme.Lib::Calc::K", "src/Lib/Calc.cs", 4)
    d.e("m4", "k1", "references", 5, 0.9, "exact-match", "K")
    d.e("f2", "ns1", "imports", 1, 0.9, "exact-match", "Acme.Lib")
    res = run(d, tmp_path)
    assert res.stats["skipped_edges"] == {"references: endpoint not mapped": 1, "imports: endpoint not mapped": 1}
    assert not [e for e in res.edges.values() if e["rel"] in ("USES_TYPE", "IMPORTS")]


# ---------------- JavaScript ----------------
def js_world(tmp_path):
    d = Db()
    f1 = d.n("jf1", "file", "web/a.js", "web/a.js", 1, "javascript")
    f2 = d.n("jf2", "file", "web/b.js", "web/b.js", 1, "javascript")
    cls = d.n("jc", "class", "Widget", "web/a.js", 1, "javascript")
    render = d.n("jm", "method", "Widget::render", "web/a.js", 2, "javascript")
    total = d.n("jt", "function", "total", "web/a.js", 5, "javascript")
    init_a = d.n("ja", "function", "init", "web/a.js", 9, "javascript")
    init_b = d.n("jb", "function", "init", "web/b.js", 1, "javascript")
    for child, parent in ((cls, f1), (render, cls), (total, f1), (init_a, f1), (init_b, f2)):
        d.e(parent, child, "contains")
    return d


def test_javascript_nodes_ids_and_edges(tmp_path):
    d = js_world(tmp_path)
    d.e("jm", "jt", "calls", 3, 0.9, "exact-match", "total")                # same file
    d.e("jm", "jb", "calls", 4, 0.9, "exact-match", "init")                 # other file, by name only
    d.e("jt", "jb", "calls", 6, 0.9, "import", "init")                      # other file, through an import
    d.e("jf1", "jf2", "imports", 1, 0.9, "import", "./b")
    res = run(d, tmp_path, projects=ProjectData())
    assert {"js:w/web/a.js:Widget", "js:w/web/a.js:Widget.render", "js:w/web/a.js:total", "js:w/web/a.js:init", "js:w/web/b.js:init"} <= set(res.nodes)
    assert res.nodes["js:w/web/a.js:Widget"]["label"] == "JsClass" and res.nodes["js:w/web/a.js:Widget.render"]["label"] == "JsFunction"
    c = edges(res, "CALLS")
    assert c[("js:w/web/a.js:Widget.render", "js:w/web/a.js:total")]["confidence"] == 0.9
    assert c[("js:w/web/a.js:Widget.render", "js:w/web/b.js:init")]["confidence"] == 0.5                  # name only across files: capped
    assert c[("js:w/web/a.js:total", "js:w/web/b.js:init")]["confidence"] == 0.9                          # through an import: kept
    assert edges(res, "IMPORTS") == {("file:w/web/a.js", "file:w/web/b.js"): edges(res, "IMPORTS")[("file:w/web/a.js", "file:w/web/b.js")]}
    assert res.stats["js_name_only_capped"] == 1


def test_javascript_duplicate_names_in_one_file_are_disambiguated(tmp_path):
    d = js_world(tmp_path)
    d.n("jx", "function", "init", "web/a.js", 20, "javascript")
    res = run(d, tmp_path, projects=ProjectData())
    assert {"js:w/web/a.js:init", "js:w/web/a.js:init#L20"} <= set(res.nodes)


# ---------------- unresolved references ----------------
def test_failed_references_are_listed_only_when_they_can_be_followed_up(tmp_path):
    d = world(tmp_path)
    d.u("m4", "Console.WriteLine", "calls", 5, "src/App/Program.cs")                # framework: no such method name in the repo
    d.u("m4", "x.Helper", "calls", 6, "src/App/Program.cs")                          # no method named Helper either
    d.u("c2", "BaseFromElsewhere", "extends", 3, "src/App/Program.cs")               # a base type that is not in the repository
    d.u("c2", "IThing", "implements", 3, "src/App/Program.cs")
    d.u("m4", "System", "imports", 1, "src/App/Program.cs")                          # imports are never listed
    d.u("m4", "x.Add", "calls", 5, "src/App/Program.cs")                             # `Add` exists 4 times: ambiguous, not listed
    d.n("m6", "method", "Acme.Lib::Calc::Unique", "src/Lib/Calc.cs", 4)
    d.u("m4", "obj.Unique", "calls", 7, "src/App/Program.cs")                        # exactly one method has this name
    res = run(d, tmp_path)
    got = sorted((u["kind"], u["text"]) for u in res.unresolved.values())
    assert got == [("call_with_unique_candidate", "obj.Unique"), ("unresolved_extends", "BaseFromElsewhere"), ("unresolved_implements", "IThing")]
    assert res.stats["failed_refs"]["total"]["csharp/calls"] == 4 and res.stats["failed_refs"]["unique_candidate"] == {"csharp": 1}


# ---------------- project data ----------------
def write_project_edges(path: Path, rows):
    path.mkdir(parents=True, exist_ok=True)
    (path / "edges.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_project_data_membership_assemblies_and_transitive_reachability(tmp_path):
    P = lambda n: f"project:w/{n}.csproj"
    rows = [{"rel": "MEMBER_OF_PROJECT", "from": "file:w/a/A.cs", "to": P("a")}, {"rel": "MEMBER_OF_PROJECT", "from": "file:w/a/A.cs", "to": P("a2")},
            {"rel": "MEMBER_OF_PROJECT", "from": "file:w/b/B.cs", "to": P("b")}, {"rel": "MEMBER_OF_PROJECT", "from": "file:w/c/C.cs", "to": P("c")},
            {"rel": "MEMBER_OF_PROJECT", "from": "file:other/z.cs", "to": P("z")},
            {"rel": "BUILDS", "from": P("a"), "to": "assembly:a"}, {"rel": "BUILDS", "from": P("b"), "to": "assembly:b"},
            {"rel": "BUILDS", "from": P("c"), "to": "assembly:c"}, {"rel": "BUILDS", "from": P("a2"), "to": "assembly:a2"},
            {"rel": "REFERENCES_PROJECT", "from": P("a"), "to": P("b")}, {"rel": "REFERENCES_PROJECT", "from": P("b"), "to": P("c")},
            {"rel": "REFERENCES_ASSEMBLY", "from": P("c"), "to": "assembly:system.data"}]
    write_project_edges(tmp_path / "pb", rows)
    pd = load_project_data(tmp_path / "pb", "w")
    assert pd.available and pd.multi_member_files == 1 and "z.cs" not in pd.members
    assert pd.primary_project("a/A.cs") == P("a") and pd.assembly_of("a/A.cs") == "a"
    assert pd.supports("a/A.cs", "c/C.cs") is True                       # a -> b -> c
    assert pd.supports("c/C.cs", "a/A.cs") is False
    assert pd.supports("a/A.cs", "a/A.cs") is True and pd.supports("a/A.cs", "nowhere.cs") is None
    assert "system.data" in pd.reachable_assemblies(P("a"))               # a binary reference of a referenced project


def test_missing_project_data_is_not_an_error(tmp_path):
    assert not load_project_data(None, "w").available and not load_project_data(tmp_path / "absent", "w").available


# ---------------- reading the database ----------------
def test_reader_reports_an_incompatible_database_by_name(tmp_path):
    import sqlite3
    p = tmp_path / "bad.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE nodes (id TEXT)")
    con.commit()
    con.close()
    with pytest.raises(CodegraphDbError, match="does not look like a codegraph database"):
        read_db(p)
    with pytest.raises(CodegraphDbError):
        read_db(tmp_path / "absent.db")


def test_reader_never_modifies_the_database(tmp_path):
    p = world(tmp_path).write(tmp_path / "x.db")
    before = p.read_bytes()
    read_db(p)
    assert p.read_bytes() == before


def test_the_output_is_valid_against_the_schema(tmp_path):
    """Every record the mapper emits passes the same validation the assembler applies."""
    from legacy_graph import records
    from legacy_graph.schema_def import load_schema
    schema = load_schema()
    d = world(tmp_path)
    d.e("m4", "m1", "calls", 5, 0.9, "instance-method", "c.Add")
    d.e("c2", "c1", "extends", 3, 0.7, "exact-match", "Calc")
    res = run(d, tmp_path)
    for n in res.nodes.values():
        assert records.validate_node(n, schema, {"w"}) == [], n
    for e in res.edges.values():
        assert records.validate_edge(e, schema, {"w"}) == [], e


# ---------------- facts read from source text ----------------
SVC_SRC = ("using IBatisNet.DataMapper;\nnamespace Acme.Svc\n{\n    public class AccountService\n    {\n"
           "        [WebMethod]\n        public Account Get(int id)\n        {\n            return mapper.QueryForObject(\"Account.GetAccount\", id);\n        }\n"
           "        public void Plain() { mapper.Update(\"Account.Save\", null); }\n"
           "        [OperationContract]\n        public int Add(int a) { return a; }\n    }\n}\n")


def svc_world(tmp_path: Path):
    p = tmp_path / "stage" / "src/Svc/AccountService.cs"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(SVC_SRC)
    d = Db()
    f = d.n("f1", "file", "src/Svc/AccountService.cs", "src/Svc/AccountService.cs", 1)
    ns = d.n("ns", "namespace", "Acme.Svc", "src/Svc/AccountService.cs", 2)
    t = d.n("c1", "class", "Acme.Svc::AccountService", "src/Svc/AccountService.cs", 4, end=14)
    get = d.n("m1", "method", "Acme.Svc::AccountService::Get", "src/Svc/AccountService.cs", 7, end=10)
    plain = d.n("m2", "method", "Acme.Svc::AccountService::Plain", "src/Svc/AccountService.cs", 11, end=11)
    add = d.n("m3", "method", "Acme.Svc::AccountService::Add", "src/Svc/AccountService.cs", 13, end=13)
    for child, parent in ((ns, f), (t, ns), (get, t), (plain, t), (add, t)):
        d.e(parent, child, "contains")
    return d


def test_ibatis_call_sites_are_attributed_to_the_enclosing_method(tmp_path):
    res = run(svc_world(tmp_path), tmp_path)
    calls = sorted((u["from"], u["text"], u["line"], u["api"]) for u in res.unresolved.values() if u["kind"] == "ibatis_call")
    assert calls == [("dotnet:_:Acme.Svc.AccountService.Get(int)", "Account.GetAccount", 9, "QueryForObject"),
                     ("dotnet:_:Acme.Svc.AccountService.Plain()", "Account.Save", 11, "Update")]
    assert res.stats["ibatis_call_sites"] == 2


def test_web_methods_and_operation_contracts_become_service_operations(tmp_path):
    res = run(svc_world(tmp_path), tmp_path)
    ops = {k: v["props"] for k, v in res.nodes.items() if v["label"] == "ServiceOperation"}
    assert ops == {"svc:Acme.Svc.AccountService:Get": {"name": "Get", "contract": "Acme.Svc.AccountService", "kind": "asmx", "language": "csharp"},
                   "svc:Acme.Svc.AccountService:Add": {"name": "Add", "contract": "Acme.Svc.AccountService", "kind": "wcf", "language": "csharp"}}
    rows = {(e["from"], e["to"]) for e in res.edges.values() if e["rel"] == "EXPOSES"}
    assert rows == {("dotnet:_:Acme.Svc.AccountService.Get(int)", "svc:Acme.Svc.AccountService:Get"),
                    ("dotnet:_:Acme.Svc.AccountService.Add(int)", "svc:Acme.Svc.AccountService:Add")}
