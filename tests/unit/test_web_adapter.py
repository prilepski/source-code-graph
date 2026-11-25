"""The web adapter on a small repository: Web Forms, Razor, HTML, style sheets; resolution rules; robustness."""
from __future__ import annotations

import time

import pytest

from legacy_graph.adapters import refs
from phase8_repo import run_adapter, write_repo

F = "file:r/"
S = "script:r/"

FILES = {
    "Web/Site.master": '''<%@ Master Language="C#" CodeBehind="Site.master.cs" Inherits="Acme.Web.SiteMaster" %>
<html><head>
<link rel="stylesheet" type="text/css" href="~/Content/site.css" />
<script type="text/javascript" src="<%= ResolveUrl("~/Scripts/app.js") %>"></script>
<script src="Scripts/jquery-1.9.1.min.js"></script>
<script src="//ajax.googleapis.com/ajax/libs/x.js"></script>
<script src="https://cdn.example.com/y.js"></script>
</head><body><asp:ContentPlaceHolder ID="main" runat="server"/></body></html>''',
    "Web/Site.master.cs": "namespace Acme.Web { public partial class SiteMaster {} }",
    "Web/Default.aspx": '''<%@ Page Language="C#" MasterPageFile="~/Site.master" AutoEventWireup="true" CodeBehind="Default.aspx.cs" Inherits="Acme.Web.DefaultPage" %>
<%@ Register Src="~/Controls/Menu.ascx" TagPrefix="uc" TagName="Menu" %>
<%@ Register Src="~/Controls/Menu.ascx" TagPrefix="cc" TagName="Menu" %>
<%@ Register TagPrefix="cc" Namespace="Acme.Controls" Assembly="Acme.Controls" %>
<%@ Register TagPrefix="cc" Namespace="Acme.Controls.More" Assembly="Acme.Controls" %>
<%-- <script src="commented.js"></script> --%>
<asp:Content ContentPlaceHolderID="main" runat="server">
  <uc:Menu ID="m" runat="server" />
  <cc:Menu ID="m2" runat="server" /><cc:menu ID="m3" runat="server" />
  <cc:Fancy ID="f" runat="server" />
  <asp:Button ID="b" runat="server" OnClick="Save_Click" OnClientClick="return confirm('x');" Text="Go" />
  <asp:Button ID="c" runat="server" OnClick="Inline_Click" />
  <asp:Button ID="d" runat="server" OnClick="<%# Handler %>" />
  <a href="Other.aspx?x=1">other</a> <a href="http://example.org/">ext</a> <a href="#top">top</a> <a href="<%= Url %>">dyn</a>
  <form action="Missing.aspx"></form>
  <script src="Scripts/<%= Version %>.js"></script>
  <script src="Scripts/gone.js"></script>
</asp:Content>
<script runat="server">
  protected void Inline_Click(object sender, EventArgs e) { }
</script>''',
    "Web/Default.aspx.cs": "namespace Acme.Web { public partial class DefaultPage {} }",
    "Web/Other.aspx": '<%@ PAGE inherits="System.Web.UI.Page" CODEFILE="Other.aspx.cs" %>\n<html></html>',
    "Web/Other.aspx.cs": "class Other {}",
    "Web/Controls/Menu.ascx": '<%@ Control Language="C#" Inherits="Acme.Web.Controls.MenuControl" %>\n<ul/>',
    "Web/Content/site.css": '''@import "base.css";
@import url(missing.css);
body { background: url("../img/bg.png") no-repeat; }
.x { background: url(data:image/png;base64,AAAA); behavior: url(rounded.htc); }
/* @import "commented.css"; */''',
    "Web/Content/base.css": "body{}",
    "Web/Content/rounded.htc": '<public:component><script src="../Scripts/app.js"></script></public:component>',
    "Web/img/bg.png": "x",
    "Web/Scripts/app.js": "var a;",
    "Web/Scripts/jquery-1.9.1.min.js": "/*! jQuery */",
    "Web/Views/Home/Index.cshtml": '''@model Acme.Web.Models.HomeModel
@using Acme.Web.Models
@* @Html.Partial("commented") *@
@{
    Layout = "~/Views/Shared/_Layout.cshtml";
    // Layout = "~/Views/Shared/_Other.cshtml";
}
<link href="@Url.Content("~/Content/site.css")" rel="stylesheet" />
<script src="@Scripts.Render("~/bundles/x")"></script>
@Html.Partial("_Item", Model)
@Html.Partial("_Shared")
@{ Html.RenderPartial("_Nope"); }
@Html.Partial(partialName)
@Html.Action("Menu", "Nav")
@Html.Action("Local")
''',
    "Web/Views/Home/_Item.cshtml": "<li>@Model</li>",
    "Web/Views/Shared/_Layout.cshtml": '<html>@RenderBody()<script src="~/Scripts/app.js"></script></html>',
    "Web/Views/Shared/_Shared.cshtml": "shared",
    "Web/Page.html": '''<!DOCTYPE html><html><head>
<!--#include file="inc/head.htm" -->
<!--#include virtual="/Web/inc/head.htm" -->
<link rel="icon" href="favicon.ico"><link rel="stylesheet" href="Content/site.css">
<style>@import "Content/base.css"; .a{background:url(img/bg.png)}</style>
<script
   src="Scripts/app.js"></script>
</head><body><a href="Default.aspx">d</a><a href="legacy/Old.asp">asp</a></body></html>''',
    "Web/inc/head.htm": "<meta>",
    "Web/legacy/Old.asp": "<% Response.Write 1 %>",
    "Web/Scripts/jquery.min.js": "/*! jQuery */ var x=1;",
    "Web/vendor/lib/page.html": '<script src="../../Scripts/app.js"></script>',
}


@pytest.fixture(scope="module")
def res(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("web")
    repo = write_repo(tmp / "repo", FILES)
    return run_adapter("web", repo, tmp / "out")


def test_web_forms_directives_and_code_behind(res):
    page = F + "Web/Default.aspx"
    assert ("IMPORTS", page, F + "Web/Default.aspx.cs") in res.edge_set()
    assert ("INCLUDES", page, F + "Web/Site.master") in res.edge_set()                  # `~/Site.master`, resolved from the page's ancestor
    assert ("INCLUDES", page, F + "Web/Controls/Menu.ascx") in res.edge_set()           # Register Src
    assert ("IMPORTS", F + "Web/Site.master", F + "Web/Site.master.cs") in res.edge_set()
    assert ("IMPORTS", F + "Web/Other.aspx", F + "Web/Other.aspx.cs") in res.edge_set()    # upper-case attribute names, CodeFile
    e = res.edge("INCLUDES", page, F + "Web/Site.master")
    assert e["evidence_class"] == "regex" and e["evidence"]["line"] == 1 and "MasterPageFile" in e["evidence"]["snippet"]


def test_inherits_becomes_a_linker_record_and_framework_bases_do_not(res):
    inh = [(u["from"], u["text"], u.get("codebehind")) for u in res.unresolved if u["kind"] == "page_inherits"]
    assert (F + "Web/Default.aspx", "Acme.Web.DefaultPage", "Web/Default.aspx.cs") in inh
    assert (F + "Web/Site.master", "Acme.Web.SiteMaster", "Web/Site.master.cs") in inh
    assert (F + "Web/Controls/Menu.ascx", "Acme.Web.Controls.MenuControl", "") in inh
    assert not any(t == "System.Web.UI.Page" for _, t, _ in inh) and res.stats["inherits_framework"] == 1


def test_server_controls_and_handlers(res):
    recs = {(u["kind"], u["text"]) for u in res.unresolved if u["from"] == F + "Web/Default.aspx"}
    assert ("page_handler", "Save_Click") in recs                       # OnClick; OnClientClick is JavaScript
    assert ("page_control", "Acme.Controls.Fancy") in recs               # custom control through <%@ Register Namespace %>
    rec = next(u for u in res.unresolved if u["kind"] == "page_control")
    assert rec["name"] == "Fancy" and rec["namespaces"] == ["Acme.Controls", "Acme.Controls.More"]      # a prefix may be registered for several namespaces
    assert not any(t == "Inline_Click" for _, t in recs)                 # defined in the page's own <script runat="server">
    assert res.stats["handlers_inline"] == 1 and res.stats["handlers_not_a_name"] == 1
    assert not any(k == "page_control" and t.startswith("uc") for k, t in recs)
    assert not any(k == "page_control" and t.endswith(".Menu") for k, t in recs)         # `<cc:Menu>` is the user control registered with Src, although `cc` also names namespaces


def test_scripts_stylesheets_and_links(res):
    master = F + "Web/Site.master"
    assert ("IMPORTS", master, F + "Web/Content/site.css") in res.edge_set()
    assert ("IMPORTS", master, S + "Web/Scripts/app.js") in res.edge_set()          # ResolveUrl("~/Scripts/app.js")
    assert ("IMPORTS", master, S + "Web/Scripts/jquery-1.9.1.min.js") in res.edge_set()
    assert res.node(S + "Web/Scripts/app.js")["label"] == "ScriptFile"
    assert res.node(S + "Web/Scripts/jquery-1.9.1.min.js")["origin"] == "vendor"           # the target keeps its own origin
    assert ("CONTAINS", F + "Web/Scripts/app.js", S + "Web/Scripts/app.js") in res.edge_set()
    page = F + "Web/Default.aspx"
    assert ("CALLS", page, F + "Web/Other.aspx") in res.edge_set()                      # `Other.aspx?x=1`: the query is cut
    assert ("IMPORTS", page, S + "Web/Scripts/gone.js") not in res.edge_set()
    assert not any(t == "commented.js" for _, t in res.kinds())                         # server comments are blank
    assert res.stats["external_hosts"] == {"ajax.googleapis.com": 1, "cdn.example.com": 1}


def test_missing_dynamic_and_external_are_counted_not_guessed(res):
    k = res.kinds()
    assert ("missing_file", "Scripts/gone.js") in k
    assert ("unexpanded_variable", "Scripts/<%= Version %>.js") in k
    assert ("missing_file", "Missing.aspx") not in k                                   # a form action that is not a file is only counted
    assert res.stats["links_unresolved"] >= 1 and res.stats["links_external"] == 1
    assert all(u["kind"] in {"missing_file", "unexpanded_variable", "reference_ambiguous", "page_inherits", "page_control", "page_handler",
                             "view_model", "mvc_controller", "mvc_action"} for u in res.unresolved)


def test_css_imports_urls_and_comments(res):
    css = F + "Web/Content/site.css"
    assert ("IMPORTS", css, F + "Web/Content/base.css") in res.edge_set()
    assert ("IMPORTS", css, F + "Web/img/bg.png") in res.edge_set()
    assert ("IMPORTS", css, F + "Web/Content/rounded.htc") in res.edge_set()
    k = res.kinds()
    assert ("missing_file", "missing.css") in k                                          # a missing @import is listed
    assert not any("commented.css" in t or t.startswith("data:") for _, t in k)
    assert res.edge("IMPORTS", css, F + "Web/Content/base.css")["evidence"]["line"] == 1
    assert res.edge("IMPORTS", css, F + "Web/img/bg.png")["evidence"]["line"] == 3


def test_htc_and_html_pages(res):
    assert ("IMPORTS", F + "Web/Content/rounded.htc", S + "Web/Scripts/app.js") in res.edge_set()
    page = F + "Web/Page.html"
    assert {("INCLUDES", page, F + "Web/inc/head.htm"), ("IMPORTS", page, F + "Web/Content/site.css"), ("IMPORTS", page, S + "Web/Scripts/app.js"),
            ("CALLS", page, F + "Web/Default.aspx"), ("CALLS", page, F + "Web/legacy/Old.asp"),
            ("IMPORTS", page, F + "Web/Content/base.css"), ("IMPORTS", page, F + "Web/img/bg.png")} <= res.edge_set()    # last two: the <style> block
    assert res.edge("IMPORTS", page, S + "Web/Scripts/app.js")["evidence"]["line"] == 7        # the attribute's own line of a multi-line tag
    assert res.edge("INCLUDES", page, F + "Web/inc/head.htm")["evidence"]["line"] == 2


def test_razor_views(res):
    v = F + "Web/Views/Home/Index.cshtml"
    assert ("INCLUDES", v, F + "Web/Views/Shared/_Layout.cshtml") in res.edge_set()          # not the commented-out Layout line
    assert ("INCLUDES", v, F + "Web/Views/Home/_Item.cshtml") in res.edge_set()              # controller folder first
    assert ("INCLUDES", v, F + "Web/Views/Shared/_Shared.cshtml") in res.edge_set()          # then Shared
    assert ("IMPORTS", v, F + "Web/Content/site.css") in res.edge_set()                     # @Url.Content("~/...")
    assert not any(e["to"].endswith("commented.cshtml") for e in res.edges)
    k = {(u["kind"], u["text"]): u for u in res.unresolved if u["from"] == v}
    assert ("missing_file", "_Nope") in k and ("unexpanded_variable", "partialName") in k
    assert k[("view_model", "Acme.Web.Models.HomeModel")]["usings"] == ["Acme.Web.Models"]
    assert ("mvc_action", "NavController.Menu") in k and ("mvc_action", "HomeController.Local") in k   # the view's own folder when no controller is named
    assert ("mvc_controller", "HomeController") in k
    assert res.stats["bundle_references"] == 1


def test_vendor_files_are_not_read_unless_asked(res, tmp_path):
    assert res.stats["vendor_files_skipped"] == 1                                        # vendor/lib/page.html; jquery*.min.js is a script, never read anyway
    assert not any(e.get("evidence", {}).get("file") == "r/Web/vendor/lib/page.html" for e in res.edges)
    repo = write_repo(tmp_path / "repo", FILES)
    with_vendor = run_adapter("web", repo, tmp_path / "out2", include_vendor=True)
    assert any(e.get("evidence", {}).get("file") == "r/Web/vendor/lib/page.html" for e in with_vendor.edges)
    assert len(with_vendor.edges) > len(res.edges)


def test_output_is_deterministic(tmp_path):
    repo = write_repo(tmp_path / "repo", FILES)
    a = run_adapter("web", repo, tmp_path / "o1")
    b = run_adapter("web", repo, tmp_path / "o2")
    for n in ("nodes", "edges", "unresolved", "errors"):
        assert (a.out / f"{n}.jsonl").read_bytes() == (b.out / f"{n}.jsonl").read_bytes()


# ---------------------------------------------------------------- resolution rules
def test_root_relative_uses_the_project_directory(tmp_path):
    files = {
        "App/App.csproj": '<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003"><ItemGroup><Content Include="Pages\\a.aspx" /></ItemGroup></Project>',
        "App/Pages/a.aspx": '<script src="~/Scripts/x.js"></script><script src="/Scripts/y.js"></script>',
        "App/Scripts/x.js": "1", "App/Scripts/y.js": "1",
        "Other/Scripts/x.js": "2",                                       # another site's file of the same name: the project decides
    }
    repo = write_repo(tmp_path / "repo", files)
    r = run_adapter("web", repo, tmp_path / "out", project_build_first=True)
    assert ("IMPORTS", F + "App/Pages/a.aspx", S + "App/Scripts/x.js") in r.edge_set()
    assert r.edge("IMPORTS", F + "App/Pages/a.aspx", S + "App/Scripts/x.js")["confidence"] == 0.95
    assert r.edge("IMPORTS", F + "App/Pages/a.aspx", S + "App/Scripts/y.js")["confidence"] == 0.85         # `/x` is a little less certain than `~/x`


def test_root_relative_without_a_project_is_unique_or_not_at_all(tmp_path):
    files = {
        "site1/Pages/a.aspx": '<script src="~/Scripts/x.js"></script><script src="~/Scripts/only.js"></script><script src="~/Lib/z.js"></script>',
        "site1/Scripts/x.js": "1", "site1/Pages/Scripts/x.js": "2",      # two ancestors of the page have it: ambiguous
        "elsewhere/Scripts/only.js": "3",                                 # unique by suffix: accepted, at a lower confidence
        "a/Lib/z.js": "4", "b/Lib/z.js": "5",                             # two candidates, none an ancestor: ambiguous
    }
    repo = write_repo(tmp_path / "repo", files)
    r = run_adapter("web", repo, tmp_path / "out")
    page = F + "site1/Pages/a.aspx"
    assert not any(e["from"] == page and e["to"].endswith(("x.js", "z.js")) for e in r.edges)
    assert ("reference_ambiguous", "~/Scripts/x.js") in r.kinds() and ("reference_ambiguous", "~/Lib/z.js") in r.kinds()
    assert r.edge("IMPORTS", page, S + "elsewhere/Scripts/only.js")["confidence"] == refs.CONF_SUFFIX


def test_case_insensitive_paths_and_backslashes(tmp_path):
    files = {"w/Index.HTM": '<script src="SCRIPTS\\App.JS"></script><link href="css/SITE.css" rel=stylesheet>', "w/scripts/app.js": "1", "w/CSS/site.css": "x"}
    r = run_adapter("web", write_repo(tmp_path / "repo", files), tmp_path / "out")
    assert {("IMPORTS", F + "w/Index.HTM", S + "w/scripts/app.js"), ("IMPORTS", F + "w/Index.HTM", F + "w/CSS/site.css")} <= r.edge_set()


def test_scss_and_less_import_completion(tmp_path):
    files = {
        "s/main.scss": '@import "vars", "mixins/base";\n@use "sass:math";\n@import "theme";\n// @import "nope";\n@import "~lib/x";',
        "s/_vars.scss": "$a: 1;", "s/mixins/_base.scss": "", "s/theme.scss": "", "s/_theme.scss": "",
        "s/m.less": '@import (reference) "lib/mixins";\n@import "@{theme}/x";\nbody { background: url(img.png); }',
        "s/lib/mixins.less": "", "s/img.png": "x",
    }
    r = run_adapter("web", write_repo(tmp_path / "repo", files), tmp_path / "out")
    assert {("IMPORTS", F + "s/main.scss", F + "s/_vars.scss"), ("IMPORTS", F + "s/main.scss", F + "s/mixins/_base.scss"),
            ("IMPORTS", F + "s/m.less", F + "s/lib/mixins.less"), ("IMPORTS", F + "s/m.less", F + "s/img.png")} <= r.edge_set()
    k = r.kinds()
    assert ("reference_ambiguous", "theme") in k                          # theme.scss and _theme.scss: the compiler would refuse, we do not pick
    assert ("unexpanded_variable", "@{theme}/x") in k
    assert not any(t in ("nope", "sass:math") for _, t in k)


# ---------------------------------------------------------------- robustness
def test_crlf_bom_and_cp1252(tmp_path):
    body = '<%@ Page CodeBehind="A.aspx.cs" Inherits="N.A" %>\r\n<html>\r\n<script src="x.js"></script>\r\n<!-- caf\xe9 -->\r\n</html>'
    files = {
        "d/A.aspx": b"\xef\xbb\xbf" + body.encode("utf-8"),
        "d/B.aspx": body.replace("A.aspx.cs", "B.aspx.cs").replace("N.A", "N.B").encode("cp1252"),
        "d/D.aspx": body.replace("\r\n", "\r").replace("A.aspx.cs", "D.aspx.cs").encode("utf-8"),            # old Mac line endings
        "d/A.aspx.cs": "", "d/B.aspx.cs": "", "d/D.aspx.cs": "", "d/x.js": "",
    }
    r = run_adapter("web", write_repo(tmp_path / "repo", files), tmp_path / "out")
    assert r.errors == []
    for p in "ABD":
        assert ("IMPORTS", F + f"d/{p}.aspx", S + "d/x.js") in r.edge_set(), p
        assert r.edge("IMPORTS", F + f"d/{p}.aspx", S + "d/x.js")["evidence"]["line"] == 3, p
        assert ("IMPORTS", F + f"d/{p}.aspx", F + f"d/{p}.aspx.cs") in r.edge_set(), p


def test_hostile_and_malformed_input_never_crashes_or_hangs(tmp_path):
    files = {
        "h/unclosed.html": "<html><script src='a.js'" + "<a href=" * 5000,
        "h/junk.aspx": "<%@ Page " * 3000 + "<<<<>>>> <% %% >" * 1000,
        "h/binaryish.html": bytes(range(256)) * 200,
        "h/deep.html": "<div>" * 50000 + "<script src=ok.js></script>",
        "h/quotes.cshtml": "@model " + "A<" * 3000 + "\n@Html.Partial(" + '"' * 5000,
        "h/big.css": "@import " + '"a"' * 20000 + ";" + "url(" * 20000,
        "h/ok.js": "1",
    }
    t0 = time.time()
    r = run_adapter("web", write_repo(tmp_path / "repo", files), tmp_path / "out")
    assert time.time() - t0 < 60
    assert ("IMPORTS", F + "h/deep.html", S + "h/ok.js") in r.edge_set()


def test_oversized_file_is_an_error_record_not_a_parse(tmp_path, monkeypatch):
    from legacy_graph.adapters.web import adapter
    monkeypatch.setattr(adapter, "MAX_SOURCE_BYTES", 1000)
    r = run_adapter("web", write_repo(tmp_path / "repo", {"a/big.html": "<p>" * 2000, "a/small.html": "<p>"}), tmp_path / "out")
    assert [e["file"] for e in r.errors] == ["r/a/big.html"] and "larger" in r.errors[0]["message"]
    assert r.stats["oversized_files"] == 1


def test_a_directive_without_a_close_and_empty_files(tmp_path):
    r = run_adapter("web", write_repo(tmp_path / "repo", {"e/a.aspx": "<%@ Page Inherits='X.Y'", "e/b.aspx": "", "e/c.css": "", "e/d.cshtml": ""}), tmp_path / "out")
    assert r.errors == [] and r.edges == []


def test_a_parser_failure_is_an_error_record_and_the_run_goes_on(tmp_path, monkeypatch):
    from legacy_graph.adapters.web import markup
    real = markup.parse_tags

    def boom(text):
        if "BOOM" in text:
            raise AssertionError("simulated tokenizer failure")
        return real(text)

    monkeypatch.setattr(markup, "parse_tags", boom)
    files = {"e/bad.html": "<p>BOOM</p>", "e/good.html": '<script src="a.js"></script>', "e/a.js": "1"}
    r = run_adapter("web", write_repo(tmp_path / "repo", files), tmp_path / "out")
    assert [e["file"] for e in r.errors] == ["r/e/bad.html"] and r.errors[0]["message"].startswith("not parsed: AssertionError")
    assert r.stats["unparsed_files"] == 1 and ("IMPORTS", F + "e/good.html", S + "e/a.js") in r.edge_set()


@pytest.mark.parametrize("ref,status", [
    ("https://cdn.example.com/a.js", "external"), ("//cdn.example.com/a.js", "external"), ("mailto:a@b.c", "ignored"), ("javascript:void(0)", "ignored"),
    ("data:image/png;base64,AAAA", "ignored"), ("#top", "ignored"), ("", "ignored"), ("<%= Url %>/a.js", "dynamic"), ("@Model.Path", "dynamic"),
    ("$(Out)/a.js", "dynamic"), ("a.js?v=3#x", "found"), ("..\\x\\a.js", "missing"), ("C:\\x\\a.js", "missing"),
])
def test_resolver_outcomes(ref, status):
    rs = refs.Resolver(["p/a.js", "p/b.html"])
    assert rs.resolve("p/b.html", ref).status == status


def test_resolver_unwraps_a_lone_literal_but_not_an_expression():
    assert refs.unwrap_helper('<%= ResolveUrl("~/a.js") %>') == "~/a.js" and refs.unwrap_helper('@Url.Content("~/a.js")') == "~/a.js"
    assert refs.unwrap_helper('<%= ResolveUrl("~/" + x) %>') != "~/" and refs.unwrap_helper("~/a.js") == "~/a.js"
    assert refs.iter_directives("<%@ A x=1 %><%@ B %><%@ C", "<%@", "%>")[0] == [("A", " x=1 ", 5), ("B", " ", 17)]
    assert refs.iter_directives("<#@ a #>" * 5, "<#@", "#>", limit=2)[1] is True
