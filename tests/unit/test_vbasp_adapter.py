"""The vb6-asp adapter on small repositories: pages, includes, classes, scopes, VB6 projects and ProgIDs, per-file robustness."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from legacy_graph.adapters.vbasp import adapter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import vbasp_repo  # noqa: E402


def build(tmp_path: Path, files: dict[str, str], name: str = "r", **kw):
    repo = vbasp_repo.write_repo(tmp_path / "repo", files, **kw)
    out = tmp_path / "out"
    stats = adapter.run(name, repo, out)
    rd = lambda n: [json.loads(x) for x in (out / n).read_text(encoding="utf-8").splitlines()]
    return Result(stats, {n["id"]: n for n in rd("nodes.jsonl")}, rd("edges.jsonl"), rd("unresolved.jsonl"), rd("errors.jsonl"), out)


class Result:
    def __init__(self, stats, nodes, edges, unres, errors, out):
        self.stats, self.nodes, self.edges, self.unres, self.errors, self.out = stats, nodes, edges, unres, errors, out

    def rel(self, rel):
        return {(e["from"], e["to"]): e for e in self.edges if e["rel"] == rel}

    def kinds(self, kind):
        return sorted((u["from"], u["text"]) for u in self.unres if u["kind"] == kind)


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    return build(tmp_path_factory.mktemp("shop"), vbasp_repo.FILES, "shop")


def test_pages_includes_and_the_role_a_file_plays(shop):
    assert shop.nodes["asp:shop/web/default.asp"]["label"] == "AspPage"
    assert shop.nodes["aspinc:shop/web/inc/db.asp"]["label"] == "AspInclude" and shop.nodes["aspinc:shop/web/inc/util.asp"]["label"] == "AspInclude"
    assert shop.nodes["asp:shop/web/submit.asp"]["props"]["language"] == "vbscript"
    assert shop.stats["asp_pages"] == 4 and shop.stats["asp_includes"] == 2


def test_includes_by_file_by_virtual_suffix_and_what_is_missing(shop):
    inc = shop.rel("INCLUDES")
    e = inc[("asp:shop/web/default.asp", "aspinc:shop/web/inc/db.asp")]
    assert (e["evidence_class"], e["confidence"], e["evidence"]["line"]) == ("parser", 1.0, 2)
    v = inc[("asp:shop/web/default.asp", "aspinc:shop/web/inc/util.asp")]
    assert (v["evidence_class"], v["confidence"]) == ("regex", 0.9)                     # `/inc/util.asp` found by suffix: one match
    assert ("asp:shop/web/submit.asp", "aspinc:shop/web/inc/util.asp") in inc
    assert shop.kinds("missing_include") == [("asp:shop/web/default.asp", "inc/missing.asp")]


def test_createobject_literals_become_com_nodes_and_late_binding_is_listed(shop):
    assert shop.nodes["com:acme.orders"]["label"] == "ComComponent" and shop.nodes["com:scripting.dictionary"]["props"]["system"] is True
    inst = shop.rel("INSTANTIATES")
    assert inst[("asp:shop/web/default.asp", "com:acme.orders")]["evidence_class"] == "parser"
    assert ("asp:shop/web/default.asp", "com:persits.upload") in inst and "system" not in shop.nodes["com:persits.upload"]["props"]
    assert shop.kinds("late_bound_createobject") == [("asp:shop/web/default.asp", "prog")]
    assert shop.stats["createobject_late_bound"] == 1 and shop.stats["createobject_literal"] == 5


def test_com_records_are_left_for_the_linker(shop):
    assert ("asp:shop/web/default.asp", "Acme.Orders") in shop.kinds("com_instantiate")
    calls = sorted((u["text"], u["method"]) for u in shop.unres if u["kind"] == "com_member_call")
    assert calls == [("Acme.Orders", "cancel"), ("Acme.Orders", "place")]


def test_vb6_progid_rule_and_exposes(shop):
    cls = shop.nodes["vb6:shop/vb/Orders.vbp:Orders"]
    assert cls["label"] == "Vb6Class" and cls["props"]["progid"] == "Acme.Orders" and cls["props"]["typename"] == "Acme.Orders"
    e = shop.rel("EXPOSES")[("vb6:shop/vb/Orders.vbp:Orders", "com:acme.orders")]
    assert (e["evidence_class"], e["confidence"]) == ("config", 1.0)
    cust = shop.nodes["vb6:shop/vb/Orders.vbp:Customer"]["props"]
    assert cust["exposed"] is True and cust["creatable"] is False and "progid" not in cust and cust["typename"] == "Acme.Customer"
    assert shop.nodes["vb6:shop/vb/Orders.vbp:Util"]["label"] == "Vb6Module"
    assert shop.stats["vb6_progids_exposed"] == 1 and shop.stats["vb6_public_not_creatable_classes"] == 1


def test_procedures_inside_the_include_chain_and_classes(shop):
    calls = shop.rel("CALLS")
    helper = "vbproc:shop/web/inc/db.asp:Helper"
    assert calls[("asp:shop/web/default.asp", helper)]["confidence"] == 0.8                          # defined in another file of the chain
    assert calls[(helper, "vbproc:shop/web/inc/util.asp:log")]["confidence"] == 0.8                  # resolved in the scope of the page that has both
    assert calls[("asp:shop/web/default.asp", "vbproc:shop/web/inc/db.asp:cls_db.Execute")]["evidence"]["snippet"] == "db.execute (cls_db)"
    assert shop.rel("INSTANTIATES")[("aspinc:shop/web/inc/db.asp", "vbs:shop/web/inc/db.asp:cls_db")]["confidence"] == 0.9
    assert shop.nodes["vbs:shop/web/inc/db.asp:cls_db"]["label"] == "VbsClass"
    assert shop.nodes["vbproc:shop/web/inc/db.asp:cls_db.Execute"]["props"]["class"] == "cls_db"


def test_vb6_calls_within_a_project(shop):
    calls = shop.rel("CALLS")
    place = "vbproc:shop/vb/Orders.vbp:Orders.Place"
    assert calls[(place, "vbproc:shop/vb/Orders.vbp:Orders.Audit")]["confidence"] == 0.9            # a private Sub of the same class
    assert calls[(place, "vbproc:shop/vb/Orders.vbp:Customer.Touch")]["confidence"] == 0.8          # through `Dim c As Customer` / `Set c = New Customer`
    assert calls[(place, "vbproc:shop/vb/Orders.vbp:Util.Log")]["confidence"] == 0.8                # a Public Sub of a module of the project
    assert shop.rel("INSTANTIATES")[(place, "vb6:shop/vb/Orders.vbp:Customer")]["confidence"] == 0.9


def test_page_references_resolve_only_literals_that_exist(shop):
    calls = shop.rel("CALLS")
    page = "asp:shop/web/default.asp"
    assert {t for (f, t) in calls if f == page and t.startswith("asp:")} == {"asp:shop/web/thanks.asp", "asp:shop/web/other.asp", "asp:shop/web/submit.asp"}
    assert calls[(page, "asp:shop/web/thanks.asp")]["evidence"]["snippet"] == 'Response.Redirect "thanks.asp?ok=1"'
    imp = shop.rel("IMPORTS")
    assert {t for (f, t) in imp if f == page} == {"file:shop/web/js/app.js", "file:shop/js/shared.js"}
    assert shop.stats["page_refs_built_at_run_time"] == 2 and shop.stats["page_refs_external"] == 1


def test_sql_records_come_with_how_they_were_found(shop):
    sql = sorted((u["from"].split(":", 1)[1], u["kind"], u["text"], u["via"]) for u in shop.unres if u["kind"].startswith("sql_"))
    assert sql == [("shop/vb/Orders.vbp:Customer.Touch", "sql_read", "dbo.Customers", "literal"),
                   ("shop/vb/Orders.vbp:Orders.Audit", "sql_write", "dbo.Orders", "literal"),
                   ("shop/vb/Orders.vbp:Orders.Place", "sql_exec", "dbo.usp_PlaceOrder", "literal"),
                   ("shop/web/default.asp", "sql_read", "dbo.Customers", "literal")]


def test_nothing_is_invalid_and_every_edge_has_evidence(shop):
    assert shop.errors == []
    for e in shop.edges:
        assert e["evidence_class"] in ("parser", "regex", "config", "structural") and 0 < e["confidence"] <= 1 and e["producer"] == "vb6-asp@1.0"
        if e["evidence_class"] != "structural":
            assert e["evidence"]["file"].startswith("shop/") and e["evidence"]["line"] >= 1


# ---- includes

def test_virtual_includes_never_guess(tmp_path):
    files = {
        "site/a/page.asp": '<!--#include virtual="/shared/h.inc"--><!--#include virtual="/common/x.inc"--><!--#include virtual="/nowhere.inc"-->\n',
        "shared/h.inc": "<% Sub H : End Sub %>", "other/site/shared/h.inc": "<% Sub H2 : End Sub %>",    # two matches; only one is above site/a/
        "a/common/x.inc": "", "b/common/x.inc": "",                                                      # two matches, neither above the page
    }
    r = build(tmp_path, files)
    inc = r.rel("INCLUDES")
    assert [(t, e["confidence"]) for (f, t), e in inc.items()] == [("aspinc:r/shared/h.inc", 0.8)]
    assert r.kinds("include_ambiguous") == [("asp:r/site/a/page.asp", "/common/x.inc")]
    assert r.kinds("missing_include") == [("asp:r/site/a/page.asp", "/nowhere.inc")]


def test_includes_built_at_run_time_are_listed_and_cycles_are_survived(tmp_path):
    files = {"a.asp": '<!--#include file="b.asp"--><!--#include file="<%=dir%>/x.asp"--><% Sub A : B : End Sub %>',
             "b.asp": '<!--#include file="a.asp"--><% Sub B : A : End Sub %>'}
    r = build(tmp_path, files)
    assert r.kinds("unexpanded_include") == [("aspinc:r/a.asp", "<%=dir%>/x.asp")]
    assert set(r.rel("INCLUDES")) == {("aspinc:r/a.asp", "aspinc:r/b.asp"), ("aspinc:r/b.asp", "aspinc:r/a.asp")}
    assert r.rel("CALLS")[("vbproc:r/a.asp:A", "vbproc:r/b.asp:B")] and r.rel("CALLS")[("vbproc:r/b.asp:B", "vbproc:r/a.asp:A")]


def test_include_paths_are_case_insensitive_and_may_climb(tmp_path):
    files = {"Web/Page.asp": '<!-- #INCLUDE FILE="..\\COMMON\\Lib.ASP" -->', "common/lib.asp": "<% Sub X : End Sub %>"}
    r = build(tmp_path, files)
    assert ("asp:r/Web/Page.asp", "aspinc:r/common/lib.asp") in r.rel("INCLUDES")


def test_a_file_that_is_included_is_an_include_even_with_an_asp_extension_and_inc_files_always_are(tmp_path):
    r = build(tmp_path, {"a.asp": '<!--#include file="b.asp"-->', "b.asp": "", "c.inc": "<% x = 1 %>", "d.asp": ""})
    assert {k: v["label"] for k, v in r.nodes.items() if k.startswith("asp")} == {
        "asp:r/a.asp": "AspPage", "aspinc:r/b.asp": "AspInclude", "aspinc:r/c.inc": "AspInclude", "asp:r/d.asp": "AspPage"}


def test_an_included_file_that_also_serves_requests_is_a_page(tmp_path):
    files = {"index.asp": '<!--#include file="default.asp"-->', "default.asp": "<html></html>", "other.asp": '<form action="default.asp"></form>',
             "lib.asp": "<% x = 1 %>", "use.asp": '<!--#include file="lib.asp"--><% Response.Redirect "elsewhere.asp" %>'}
    r = build(tmp_path, files)
    roles = {k: v["label"] for k, v in r.nodes.items() if k.startswith("asp")}
    assert roles["asp:r/default.asp"] == "AspPage" and roles["aspinc:r/lib.asp"] == "AspInclude"      # default.asp is posted to; lib.asp only included
    assert ("asp:r/index.asp", "asp:r/default.asp") in r.rel("INCLUDES")


# ---- scopes

def test_a_call_resolves_in_the_scope_of_every_page_that_includes_it_and_conflicts_are_ambiguous(tmp_path):
    files = {"p1.asp": '<!--#include file="lib.asp"--><!--#include file="one.asp"-->', "p2.asp": '<!--#include file="lib.asp"--><!--#include file="two.asp"-->',
             "lib.asp": "<% Sub Run : Foo : Same : End Sub %>", "one.asp": "<% Sub Foo : End Sub\nSub Same : End Sub %>", "two.asp": "<% Sub Foo : End Sub %>"}
    r = build(tmp_path, files)
    assert r.kinds("call_ambiguous") == [("vbproc:r/lib.asp:Run", "Foo")]                         # Foo means one.asp's in p1 and two.asp's in p2
    assert ("vbproc:r/lib.asp:Run", "vbproc:r/one.asp:Same") in r.rel("CALLS")                    # Same exists only in p1's scope: nobody disagrees
    assert not any(t.endswith(":Foo") for (f, t) in r.rel("CALLS"))


def test_a_declared_local_or_a_parameter_shadows_a_procedure_and_a_name_is_not_a_call_when_assigned(tmp_path):
    code = "<% Sub Target : End Sub\nSub A(Target)\n Target\nEnd Sub\nSub B\n Dim target\n target = 1\nEnd Sub\nSub C\n target = 2\nEnd Sub\nSub D\n Target\nEnd Sub %>"
    r = build(tmp_path, {"a.asp": code})
    callers = sorted(f.rsplit(":", 1)[1] for (f, t) in r.rel("CALLS") if t.endswith(":Target"))
    assert callers == ["D"]


def test_class_members_hide_globals_and_private_fields_hide_both(tmp_path):
    code = ("<% Sub Go : End Sub\nSub Hide : End Sub\nClass K\n Private Hide\n Public Sub Go : End Sub\n Public Sub Run\n  Go\n  Hide\n End Sub\nEnd Class %>")
    r = build(tmp_path, {"a.asp": code})
    calls = r.rel("CALLS")
    assert ("vbproc:r/a.asp:K.Run", "vbproc:r/a.asp:K.Go") in calls and ("vbproc:r/a.asp:K.Run", "vbproc:r/a.asp:Go") not in calls
    assert not any(f == "vbproc:r/a.asp:K.Run" and t == "vbproc:r/a.asp:Hide" for (f, t) in calls)


def test_receivers_are_typed_only_when_every_assignment_agrees(tmp_path):
    code = ("<% Class A : Public Sub Go : End Sub : End Class\nClass B : Public Sub Go : End Sub : End Class\n"
            "Set x = New A\nx.Go\nSet y = New A\nSet y = New B\ny.Go\nSet z = New A\nSet z = GetIt()\nz.Go %>")
    r = build(tmp_path, {"a.asp": code})
    targets = {t for (f, t) in r.rel("CALLS") if f == "asp:r/a.asp"}
    assert targets == {"vbproc:r/a.asp:A.Go"}                                      # y is A and B, z is A and unknown: neither is guessed
    assert r.stats["receivers_untyped_or_mixed"] == 2


def test_a_class_name_defined_twice_in_a_scope_is_ambiguous(tmp_path):
    files = {"p.asp": '<!--#include file="i.asp"--><% Class K : End Class\nSet a = New K %>', "i.asp": "<% Class K : End Class %>"}
    r = build(tmp_path, files)
    assert r.kinds("class_ambiguous") == [("asp:r/p.asp", "K")] and not r.rel("INSTANTIATES")


def test_a_new_of_a_class_nobody_defines_is_listed_unless_it_is_a_builtin(tmp_path):
    r = build(tmp_path, {"a.asp": "<% Set a = New Ghost\nSet b = New RegExp %>"})
    assert r.kinds("class_not_found") == [("asp:r/a.asp", "Ghost")]


def test_jscript_pages_are_not_read_as_vbscript_but_their_html_is(tmp_path):
    r = build(tmp_path, {"a.asp": '<%@ Language=JScript %><% function f() { return 1; } %><form action="b.asp"></form>', "b.asp": ""})
    assert not [n for n in r.nodes.values() if n["label"] == "VbProcedure"] and r.stats["jscript_files"] == 1
    assert ("asp:r/a.asp", "asp:r/b.asp") in r.rel("CALLS")


def test_global_asa_objects_instantiate_their_progid(tmp_path):
    r = build(tmp_path, {"global.asa": '<object runat="server" scope="session" id="o" progid="Acme.Counter"></object>\n<script runat="server" language="vbscript">Sub Session_OnStart : End Sub</script>'})
    assert ("asp:r/global.asa", "com:acme.counter") in r.rel("INSTANTIATES") and r.nodes["asp:r/global.asa"]["props"]["kind"] == "global.asa"


def test_vbs_files_are_script_files_with_procedures_and_object_creation(tmp_path):
    r = build(tmp_path, {"tools/run.vbs": 'Set sh = WScript.CreateObject("WScript.Shell")\nSub Main\n Helper\nEnd Sub\nSub Helper\nEnd Sub\n'})
    assert r.nodes["script:r/tools/run.vbs"]["label"] == "ScriptFile"
    assert ("vbproc:r/tools/run.vbs:Main", "vbproc:r/tools/run.vbs:Helper") in r.rel("CALLS")
    assert ("script:r/tools/run.vbs", "com:wscript.shell") in r.rel("INSTANTIATES")


def test_vendor_files_that_are_included_are_nodes_but_are_not_read(tmp_path):
    repo = vbasp_repo.write_repo(tmp_path / "repo", {"a.asp": '<!--#include file="lib/v.asp"--><% Foo %>', "lib/v.asp": "<% Sub Foo : End Sub %>"})
    ff = tmp_path / "files.jsonl"
    ff.write_text("\n".join(json.dumps({"label": "File", "props": {"path": p}, "origin": o}) for p, o in (("a.asp", "first-party"), ("lib/v.asp", "vendor"))) + "\n", encoding="utf-8")
    adapter.run("r", repo, tmp_path / "out", ff)
    nodes = {json.loads(x)["id"]: json.loads(x) for x in (tmp_path / "out" / "nodes.jsonl").read_text(encoding="utf-8").splitlines()}
    assert nodes["aspinc:r/lib/v.asp"]["props"]["parsed"] is False and nodes["aspinc:r/lib/v.asp"]["origin"] == "vendor"
    assert not [k for k in nodes if k.startswith("vbproc:")]


# ---- VB6 projects and ProgIDs

def cls(name, creatable=True, exposed=True, body=""):
    return (f'VERSION 1.0 CLASS\nBEGIN\nEND\nAttribute VB_Name = "{name}"\nAttribute VB_Creatable = {creatable}\nAttribute VB_Exposed = {exposed}\n{body}')


def test_progid_is_project_name_dot_class_for_creatable_classes_of_activex_projects_only(tmp_path):
    files = {
        "dll/Lib.vbp": 'Type=OleDll\nName="Lib"\nClass=A; A.cls\nClass=B; B.cls\nClass=C; C.cls\n', "dll/A.cls": cls("A"), "dll/B.cls": cls("B", creatable=False),
        "dll/C.cls": cls("C", exposed=False, creatable=False),
        "exe/App.vbp": 'Type=Exe\nName="App"\nClass=D; D.cls\n', "exe/D.cls": cls("D"),
        "ocx/NoName.vbp": 'Type=OleExe\nClass=E; E.cls\n', "ocx/E.cls": cls("E"),
    }
    r = build(tmp_path, files)
    props = {k.rsplit(":", 1)[1]: v["props"] for k, v in r.nodes.items() if v["label"] == "Vb6Class"}
    assert props["A"]["progid"] == "Lib.A" and props["B"].get("progid") is None and props["B"]["typename"] == "Lib.B"
    assert "typename" not in props["C"] and "progid" not in props["D"] and "typename" not in props["D"]          # not public / not an ActiveX project
    assert "progid" not in props["E"] and r.kinds("vb6_project_name_missing") == [("vb6:r/ocx/NoName.vbp:E", "E")]
    assert set(r.rel("EXPOSES")) == {("vb6:r/dll/Lib.vbp:A", "com:lib.a")}


def test_a_class_in_two_projects_is_two_nodes_and_a_file_in_none_is_its_own_project(tmp_path):
    files = {"p1/P.vbp": 'Type=OleDll\nName="P"\nClass=A; ..\\src\\A.cls\n', "p2/P.vbp": 'Type=OleDll\nName="P"\nClass=A; ..\\src\\A.cls\n',
             "src/A.cls": cls("A"), "src/Orphan.cls": cls("Orphan", True, True, "Public Sub X\nEnd Sub\n")}
    r = build(tmp_path, files)
    assert {k for k in r.nodes if k.startswith("vb6:")} == {"vb6:r/p1/P.vbp:A", "vb6:r/p2/P.vbp:A", "vb6:r/src/Orphan.cls:Orphan"}
    assert r.stats["vb6_files_without_project"] == 1 and "project" not in r.nodes["vb6:r/src/Orphan.cls:Orphan"]["props"]
    assert "vbproc:r/src/Orphan.cls:Orphan.X" in r.nodes


def test_qualified_library_types_resolve_through_the_project_references(tmp_path):
    files = {"lib/Lib.vbp": 'Type=OleDll\nName="Lib"\nClass=Svc; Svc.cls\n', "lib/Svc.cls": cls("Svc", True, True, "Public Sub Go\nEnd Sub\n"),
             "app/App.vbp": 'Type=Exe\nName="App"\nReference=*\\A..\\lib\\Lib.vbp\nClass=Main; Main.cls\n',
             "app/Main.cls": cls("Main", False, False, "Public Sub Run\n Dim s As Lib.Svc\n Set s = New Lib.Svc\n s.Go\nEnd Sub\n")}
    r = build(tmp_path, files)
    assert ("vbproc:r/app/App.vbp:Main.Run", "vb6:r/lib/Lib.vbp:Svc") in r.rel("INSTANTIATES")
    assert ("vbproc:r/app/App.vbp:Main.Run", "vbproc:r/lib/Lib.vbp:Svc.Go") in r.rel("CALLS")
    assert not [u for u in r.unres if u["kind"] in ("com_instantiate", "com_member_call")]


def test_implements_resolves_in_the_project(tmp_path):
    files = {"p/P.vbp": 'Type=OleDll\nName="P"\nClass=IThing; IThing.cls\nClass=Thing; Thing.cls\n', "p/IThing.cls": cls("IThing"),
             "p/Thing.cls": cls("Thing", True, True, "Implements IThing\nImplements IUnknownElsewhere\n")}
    r = build(tmp_path, files)
    assert ("vb6:r/p/P.vbp:Thing", "vb6:r/p/P.vbp:IThing") in r.rel("IMPLEMENTS") and r.stats["implements_of_other_libraries"] == 1


def test_predeclared_classes_declared_return_types_and_global_namespace_members(tmp_path):
    """VBCorLib's idioms: `TimeSpan.FromSeconds` (VB_PredeclaredId), `Cor.NewX` where `Cor` is `Property Get Cor() As Constructors` of a
    GlobalNameSpace class, and a GlobalNameSpace member called without its receiver."""
    def c(name, body, extra=""):
        return cls(name, True, True, extra + body).replace("Attribute VB_Creatable", "Attribute VB_PredeclaredId = " + ("True" if name == "TimeSpan" else "False") +
                                                           "\nAttribute VB_GlobalNameSpace = " + ("True" if name == "Statics" else "False") + "\nAttribute VB_Creatable")
    files = {"p/P.vbp": 'Type=OleDll\nName="P"\nClass=TimeSpan; TimeSpan.cls\nClass=Constructors; Constructors.cls\nClass=Statics; Statics.cls\nClass=User; User.cls\n',
             "p/TimeSpan.cls": c("TimeSpan", "Public Function FromSeconds(ByVal s As Double) As TimeSpan\nEnd Function\n"),
             "p/Constructors.cls": c("Constructors", "Public Function NewThing() As Long\nEnd Function\n"),
             "p/Statics.cls": c("Statics", "Public Property Get Cor() As Constructors\nEnd Property\nPublic Sub Helper()\nEnd Sub\n"),
             "p/User.cls": c("User", "Public Sub Go()\n Dim t As TimeSpan\n Set t = TimeSpan.FromSeconds(1)\n x = Cor.NewThing()\n Helper\nEnd Sub\n")}
    r = build(tmp_path, files)
    targets = {t for (f, t) in r.rel("CALLS") if f == "vbproc:r/p/P.vbp:User.Go"}
    assert targets == {"vbproc:r/p/P.vbp:TimeSpan.FromSeconds", "vbproc:r/p/P.vbp:Constructors.NewThing", "vbproc:r/p/P.vbp:Statics.Helper", "vbproc:r/p/P.vbp:Statics.Cor"}
    assert r.rel("CALLS")[("vbproc:r/p/P.vbp:User.Go", "vbproc:r/p/P.vbp:Statics.Helper")]["confidence"] == 0.7              # unqualified global member


def test_private_module_procedures_are_not_visible_to_other_modules(tmp_path):
    files = {"p/P.vbp": 'Type=OleDll\nName="P"\nModule=M; M.bas\nClass=C; C.cls\n',
             "p/M.bas": 'Attribute VB_Name = "M"\nPublic Sub Pub\nEnd Sub\nPrivate Sub Priv\nEnd Sub\n', "p/C.cls": cls("C", True, True, "Public Sub Go\n Pub\n Priv\n M.Pub\nEnd Sub\n")}
    r = build(tmp_path, files)
    assert {t for (f, t) in r.rel("CALLS") if f.endswith("C.Go")} == {"vbproc:r/p/P.vbp:M.Pub"}


# ---- robustness and invariance

def graph(r: Result):
    return (sorted(json.dumps(n, sort_keys=True) for n in r.nodes.values()), sorted(json.dumps(e, sort_keys=True) for e in r.edges),
            sorted(json.dumps(u, sort_keys=True) for u in r.unres))


def test_output_is_deterministic(tmp_path):
    a = build(tmp_path / "1", vbasp_repo.FILES, "shop")
    b = build(tmp_path / "2", vbasp_repo.FILES, "shop")
    for name in ("nodes.jsonl", "edges.jsonl", "unresolved.jsonl", "errors.jsonl", "stats.json"):
        assert (a.out / name).read_bytes() == (b.out / name).read_bytes(), name


def test_crlf_and_a_bom_change_nothing(tmp_path):
    base = graph(build(tmp_path / "lf", vbasp_repo.FILES, "shop"))
    assert graph(build(tmp_path / "crlf", vbasp_repo.FILES, "shop", crlf=True)) == base
    assert graph(build(tmp_path / "bom", vbasp_repo.FILES, "shop", bom=True)) == base
    assert graph(build(tmp_path / "both", vbasp_repo.FILES, "shop", crlf=True, bom=True)) == base


def test_a_windows_ansi_file_is_read(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.asp").write_bytes('<% \' Caf\xe9\nSet o = CreateObject("Acme.Caf\xe9")\n %>'.encode("cp1252"))
    adapter.run("r", repo, tmp_path / "out")
    nodes = [json.loads(x) for x in (tmp_path / "out" / "nodes.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(n["id"] == "com:acme.café" for n in nodes)


def test_a_utf16_file_with_a_bom_is_read(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.asp").write_bytes(('<!-- #include file="b.asp" --><% Set o = CreateObject("Acme.Utf16") %>').encode("utf-16"))
    (repo / "b.asp").write_bytes(b"")
    adapter.run("r", repo, tmp_path / "out")
    edges = [json.loads(x) for x in (tmp_path / "out" / "edges.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {(e["rel"], e["to"]) for e in edges if e["rel"] in ("INCLUDES", "INSTANTIATES")} == {("INCLUDES", "aspinc:r/b.asp"), ("INSTANTIATES", "com:acme.utf16")}


def test_vbscript_is_case_insensitive_everywhere(tmp_path):
    lower = '<% sub foo\nend sub\nset o = server.createobject("a.b")\no.go\nfoo %>'
    upper = '<% SUB FOO\nEND SUB\nSET O = SERVER.CREATEOBJECT("A.B")\nO.GO\nFOO %>'
    a, b = build(tmp_path / "a", {"p.asp": lower}), build(tmp_path / "b", {"p.asp": upper})
    assert {(f, t.replace("foo", "FOO")) for (f, t) in a.rel("CALLS")} == {(f, t.replace("foo", "FOO")) for (f, t) in b.rel("CALLS")}
    assert set(a.rel("INSTANTIATES")) == set(b.rel("INSTANTIATES")) and [(u["text"].casefold(), u.get("method")) for u in a.unres] == [(u["text"].casefold(), u.get("method")) for u in b.unres]


def test_truncated_and_scrambled_sources_never_raise_in_any_layer():
    """The reader is lexical and must survive anything a legacy repository holds: every prefix of the fixtures, and seeded character noise."""
    import random
    from legacy_graph.adapters.vbasp import aspsplit, vblex, vbparse
    rng = random.Random(7)
    texts = [t for t in vbasp_repo.FILES.values() if t.strip()]
    for text in texts:
        cuts = list(range(0, len(text), max(1, len(text) // 40))) + [len(text)]
        noisy = [text[:i] + "".join(rng.choice('"\'<%>_:()&.\n\r\t#=,') for _ in range(rng.randrange(1, 6))) + text[i:] for i in cuts[::3]]
        for src in [text[:i] for i in cuts] + noisy:
            vblex.tokenize(src)
            page = aspsplit.split(src)
            vbparse.parse_blocks([(b.text, b.line) for b in page.blocks], "asp")
            for kind in ("cls", "bas", "vbs"):
                vbparse.parse(src, kind)


def test_a_file_that_cannot_be_read_is_an_error_record_not_a_failure(tmp_path):
    repo = vbasp_repo.write_repo(tmp_path / "repo", {"a.asp": "<% x = 1 %>", "b.asp": "<% y = 1 %>"})
    ff = tmp_path / "files.jsonl"                       # the classifier lists a file that is gone
    ff.write_text("\n".join(json.dumps({"label": "File", "props": {"path": p}, "origin": "first-party"}) for p in ("a.asp", "b.asp", "gone.asp")) + "\n", encoding="utf-8")
    stats = adapter.run("r", repo, tmp_path / "out", ff)
    errs = [json.loads(x) for x in (tmp_path / "out" / "errors.jsonl").read_text(encoding="utf-8").splitlines()]
    assert stats["errors"] == 1 and errs[0]["file"] == "r/gone.asp"


def test_main_runs_as_a_module_and_writes_only_its_output_directory(tmp_path):
    import subprocess
    repo = vbasp_repo.write_repo(tmp_path / "repo", vbasp_repo.FILES)
    before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
    out = tmp_path / "out"
    p = subprocess.run([sys.executable, "-I", "-m", "legacy_graph.adapters.vbasp", "--repo-name", "shop", "--repo-path", str(repo), "--out", str(out)],
                       capture_output=True, text=True, cwd=repo)
    assert p.returncode == 0, p.stderr
    assert sorted(x.name for x in out.iterdir()) == ["edges.jsonl", "errors.jsonl", "nodes.jsonl", "stats.json", "unresolved.jsonl"]
    assert before == sorted(q.relative_to(repo).as_posix() for q in repo.rglob("*"))
