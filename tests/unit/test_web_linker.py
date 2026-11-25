"""The web linker on hand-built graphs: Inherits, custom controls, event handlers, @model, the MVC controller convention, child actions."""
from __future__ import annotations

from legacy_graph.assemble import Assembled
from legacy_graph.linkers import run_linkers, web
from legacy_graph.schema_def import load_schema

PAGE = "file:r/Web/Default.aspx"


def node(nid, label, name, file=None, **props):
    return {"type": "node", "id": nid, "label": label, "props": {"name": name, **props}, "file": file, "line": None, "origin": "first-party", "producer": "t@1"}


def unres(src, text, kind, **extra):
    return {"from": src, "text": text, "kind": kind, "file": "r/Web/Default.aspx", "line": 2, "producer": "t@1", **extra}


def edge(rel, a, b):
    return {"rel": rel, "from": a, "to": b, "evidence_class": "structural", "confidence": 1.0, "producer": "t@1", "file": None, "line": None, "snippet": None,
            "model": None, "prompt_version": None}


def graph():
    d = Assembled()
    d.nodes = [
        node(PAGE, "File", "Default.aspx", path="Web/Default.aspx"),
        node("file:r/Web/Views/Home/Index.cshtml", "File", "Index.cshtml", path="Web/Views/Home/Index.cshtml"),
        node("project:r/Web/Web.csproj", "Project", "Web"),
        node("project:r/Lib/Lib.csproj", "Project", "Lib"),
        node("dotnet:web:Acme.Web.DefaultPage", "DotnetType", "DefaultPage", file="r/Web/Default.aspx.cs", fqn="Acme.Web.DefaultPage"),
        node("dotnet:web:Acme.Web.PageBase", "DotnetType", "PageBase", file="r/Web/PageBase.cs", fqn="Acme.Web.PageBase"),
        node("dotnet:web:Acme.Web.DefaultPage.Save_Click(object,EventArgs)", "DotnetMethod", "Save_Click", fqn="Acme.Web.DefaultPage.Save_Click"),
        node("dotnet:web:Acme.Web.PageBase.Reset_Click(object,EventArgs)", "DotnetMethod", "Reset_Click", fqn="Acme.Web.PageBase.Reset_Click"),
        node("dotnet:web:Acme.Web.PageBase.Twice(object)", "DotnetMethod", "Twice", fqn="Acme.Web.PageBase.Twice"),
        node("dotnet:web:Acme.Web.PageBase.Twice(int)", "DotnetMethod", "Twice", fqn="Acme.Web.PageBase.Twice"),
        node("dotnet:web:Acme.Controls.Fancy", "DotnetType", "Fancy", fqn="Acme.Controls.Fancy"),
        node("dotnet:web:Acme.Web.Models.HomeModel", "DotnetType", "HomeModel", fqn="Acme.Web.Models.HomeModel"),
        node("dotnet:web:Acme.Web.Controllers.HomeController", "DotnetType", "HomeController", fqn="Acme.Web.Controllers.HomeController"),
        node("dotnet:web:Acme.Web.Controllers.HomeController.Index()", "DotnetMethod", "Index", fqn="Acme.Web.Controllers.HomeController.Index"),
        node("dotnet:web:Acme.Web.Controllers.HomeController.Menu()", "DotnetMethod", "Menu", fqn="Acme.Web.Controllers.HomeController.Menu"),
        node("dotnet:web:Acme.Web.Controllers.HomeController.Menu(int)", "DotnetMethod", "Menu", fqn="Acme.Web.Controllers.HomeController.Menu"),
        node("dotnet:web:Acme.Web.Controllers.NavController", "DotnetType", "NavController", fqn="Acme.Web.Controllers.NavController"),
        node("dotnet:web:Acme.Web.Controllers.NavController.Render()", "DotnetMethod", "Render", fqn="Acme.Web.Controllers.NavController.Render"),
        # the same type name in two assemblies
        node("dotnet:a:Dup.Thing", "DotnetType", "Thing", file="r/A/Thing.cs", fqn="Dup.Thing"),
        node("dotnet:b:Dup.Thing", "DotnetType", "Thing", file="r/B/Thing.cs", fqn="Dup.Thing"),
    ]
    d.edges = [
        edge("MEMBER_OF_PROJECT", PAGE, "project:r/Web/Web.csproj"),
        edge("MEMBER_OF_PROJECT", "file:r/Web/Views/Home/Index.cshtml", "project:r/Web/Web.csproj"),
        edge("MEMBER_OF_PROJECT", "dotnet:web:Acme.Web.Controllers.HomeController", "project:r/Web/Web.csproj"),
        edge("MEMBER_OF_PROJECT", "dotnet:web:Acme.Web.Controllers.NavController", "project:r/Web/Web.csproj"),
        edge("MEMBER_OF_PROJECT", "dotnet:a:Dup.Thing", "project:r/Web/Web.csproj"),
        edge("MEMBER_OF_PROJECT", "dotnet:b:Dup.Thing", "project:r/Lib/Lib.csproj"),
        edge("CONTAINS", "dotnet:web:Acme.Web.DefaultPage", "dotnet:web:Acme.Web.DefaultPage.Save_Click(object,EventArgs)"),
        edge("CONTAINS", "dotnet:web:Acme.Web.PageBase", "dotnet:web:Acme.Web.PageBase.Reset_Click(object,EventArgs)"),
        edge("CONTAINS", "dotnet:web:Acme.Web.PageBase", "dotnet:web:Acme.Web.PageBase.Twice(object)"),
        edge("CONTAINS", "dotnet:web:Acme.Web.PageBase", "dotnet:web:Acme.Web.PageBase.Twice(int)"),
        edge("INHERITS", "dotnet:web:Acme.Web.DefaultPage", "dotnet:web:Acme.Web.PageBase"),
        edge("CONTAINS", "dotnet:web:Acme.Web.Controllers.HomeController", "dotnet:web:Acme.Web.Controllers.HomeController.Index()"),
        edge("CONTAINS", "dotnet:web:Acme.Web.Controllers.HomeController", "dotnet:web:Acme.Web.Controllers.HomeController.Menu()"),
        edge("CONTAINS", "dotnet:web:Acme.Web.Controllers.HomeController", "dotnet:web:Acme.Web.Controllers.HomeController.Menu(int)"),
        edge("CONTAINS", "dotnet:web:Acme.Web.Controllers.NavController", "dotnet:web:Acme.Web.Controllers.NavController.Render()"),
    ]
    return d


def link(d):
    return run_linkers(d, load_schema(), {"r"}, True, linkers=[("web", web.link)])["web"]


def edges(d):
    return {(e["rel"], e["from"], e["to"]): e for e in d.edges if e["producer"] == "linker-web@1"}


def test_inherits_resolves_by_full_name_and_prefers_the_code_behind_file():
    d = graph()
    d.unresolved = [unres(PAGE, "Acme.Web.DefaultPage", "page_inherits", codebehind="Web/Default.aspx.cs")]
    st = link(d)
    e = edges(d)[("IMPORTS", PAGE, "dotnet:web:Acme.Web.DefaultPage")]
    assert e["confidence"] == 0.95 and e["evidence_class"] == "config" and e["snippet"] == 'Inherits="Acme.Web.DefaultPage"' and (e["file"], e["line"]) == ("r/Web/Default.aspx", 2)
    assert d.unresolved == [] and st["inherits_resolved"] == 1


def test_inherits_unique_name_and_case_insensitive():
    d = graph()
    d.unresolved = [unres(PAGE, "acme.web.defaultpage", "page_inherits")]
    link(d)
    assert edges(d)[("IMPORTS", PAGE, "dotnet:web:Acme.Web.DefaultPage")]["confidence"] == 0.9


def test_a_type_defined_in_two_assemblies_is_narrowed_by_project_or_left_ambiguous():
    d = graph()
    d.unresolved = [unres(PAGE, "Dup.Thing", "page_inherits")]
    link(d)
    assert edges(d)[("IMPORTS", PAGE, "dotnet:a:Dup.Thing")]["confidence"] == 0.85                       # same project as the page
    d = graph()
    d.edges = [e for e in d.edges if e["from"] != PAGE]                                                  # no project known for the page
    d.unresolved = [unres(PAGE, "Dup.Thing", "page_inherits")]
    st = link(d)
    assert not edges(d) and [u["kind"] for u in d.unresolved] == ["type_ambiguous"] and st["inherits_ambiguous"] == 1


def test_a_tag_prefix_registered_for_two_namespaces_finds_the_control_in_either():
    d = graph()
    d.unresolved = [unres(PAGE, "Acme.Nope.Fancy", "page_control", name="Fancy", namespaces=["Acme.Nope", "Acme.Controls"]),
                    unres(PAGE, "Acme.Nope.Other", "page_control", name="Other", namespaces=["Acme.Nope", "Acme.Controls"])]
    link(d)
    assert ("IMPORTS", PAGE, "dotnet:web:Acme.Controls.Fancy") in edges(d)
    assert [(u["kind"], u["text"]) for u in d.unresolved] == [("type_not_found", "Acme.Nope.Other")]


def test_missing_type_is_relabelled():
    d = graph()
    d.unresolved = [unres(PAGE, "Not.There", "page_inherits")]
    link(d)
    assert [u["kind"] for u in d.unresolved] == ["type_not_found"]


def test_handlers_are_found_on_the_page_type_and_its_base_types():
    d = graph()
    d.unresolved = [unres(PAGE, "Acme.Web.DefaultPage", "page_inherits"), unres(PAGE, "Save_Click", "page_handler", event="onclick"),
                    unres(PAGE, "Reset_Click", "page_handler", event="onclick"), unres(PAGE, "Twice", "page_handler", event="onclick"),
                    unres(PAGE, "Gone", "page_handler", event="onclick")]
    link(d)
    e = edges(d)
    assert ("CALLS", PAGE, "dotnet:web:Acme.Web.DefaultPage.Save_Click(object,EventArgs)") in e
    assert ("CALLS", PAGE, "dotnet:web:Acme.Web.PageBase.Reset_Click(object,EventArgs)") in e              # declared on the base class
    assert e[("CALLS", PAGE, "dotnet:web:Acme.Web.DefaultPage.Save_Click(object,EventArgs)")]["snippet"] == 'onclick="Save_Click"'
    assert sorted((u["kind"], u["text"]) for u in d.unresolved) == [("handler_ambiguous", "Twice"), ("handler_not_found", "Gone")]


def test_handlers_need_the_pages_type():
    d = graph()
    d.unresolved = [unres(PAGE, "Save_Click", "page_handler", event="onclick")]
    link(d)
    assert [u["kind"] for u in d.unresolved] == ["page_type_unknown"]


def test_custom_controls_and_models():
    d = graph()
    v = "file:r/Web/Views/Home/Index.cshtml"
    d.unresolved = [unres(PAGE, "Acme.Controls.Fancy", "page_control"), unres(PAGE, "Acme.Controls.Missing", "page_control"),
                    unres(v, "HomeModel", "view_model", usings=["System", "Acme.Web.Models"]), unres(v, "Acme.Web.Models.HomeModel", "view_model", usings=[]),
                    unres(v, "Unknown", "view_model", usings=["Acme.Web.Models"]), unres(v, "Thing", "view_model", usings=["Dup"])]
    link(d)
    e = edges(d)
    assert ("IMPORTS", PAGE, "dotnet:web:Acme.Controls.Fancy") in e
    assert e[("IMPORTS", v, "dotnet:web:Acme.Web.Models.HomeModel")]["evidence_class"] == "regex"
    assert ("IMPORTS", v, "dotnet:a:Dup.Thing") in e                       # the view's project holds only one of the two
    assert sorted((u["kind"], u["text"]) for u in d.unresolved) == [("type_not_found", "Acme.Controls.Missing"), ("type_not_found", "Unknown")]


def test_view_to_controller_by_convention_only_when_the_controller_exists():
    d = graph()
    v = "file:r/Web/Views/Home/Index.cshtml"
    d.unresolved = [unres(v, "HomeController", "mvc_controller", controller="Home"), unres(v, "AccountController", "mvc_controller", controller="Account")]
    st = link(d)
    e = edges(d)[("IMPORTS", v, "dotnet:web:Acme.Web.Controllers.HomeController")]
    assert e["confidence"] == 0.7 and e["evidence_class"] == "regex" and "convention" in e["snippet"]      # same project: 0.7
    assert d.unresolved == [] and st["views_without_controller"] == 1


def test_controller_convention_with_two_candidates_is_never_picked():
    d = graph()
    v = "file:r/Web/Views/Home/Index.cshtml"
    d.nodes.append(node("dotnet:lib:Other.HomeController", "DotnetType", "HomeController", fqn="Other.HomeController"))
    d.edges.append(edge("MEMBER_OF_PROJECT", "dotnet:lib:Other.HomeController", "project:r/Lib/Lib.csproj"))
    d.unresolved = [unres(v, "HomeController", "mvc_controller", controller="Home")]
    link(d)
    assert edges(d)[("IMPORTS", v, "dotnet:web:Acme.Web.Controllers.HomeController")]["confidence"] == 0.7        # one candidate shares the view's project
    d = graph()
    d.nodes.append(node("dotnet:lib:Other.HomeController", "DotnetType", "HomeController", fqn="Other.HomeController"))
    d.edges = [e for e in d.edges if e["from"] != v]                                                           # project of the view unknown
    d.unresolved = [unres(v, "HomeController", "mvc_controller", controller="Home")]
    link(d)
    assert not edges(d) and [u["kind"] for u in d.unresolved] == ["type_ambiguous"]


def test_a_controller_of_that_name_in_another_project_is_not_the_views_controller():
    d = graph()
    v = "file:r/Web/Views/Home/Index.cshtml"
    d.edges = [e for e in d.edges if e["from"] != "dotnet:web:Acme.Web.Controllers.HomeController"]
    d.edges.append(edge("MEMBER_OF_PROJECT", "dotnet:web:Acme.Web.Controllers.HomeController", "project:r/Lib/Lib.csproj"))
    d.unresolved = [unres(v, "HomeController", "mvc_controller", controller="Home")]
    st = link(d)
    assert not edges(d) and [u["kind"] for u in d.unresolved] == ["mvc_controller_other_project"] and st["views_controller_other_project"] == 1


def test_without_project_data_a_unique_controller_name_is_linked_at_a_lower_confidence():
    d = graph()
    v = "file:r/Web/Views/Home/Index.cshtml"
    d.edges = [e for e in d.edges if e["from"] not in (v, "dotnet:web:Acme.Web.Controllers.HomeController")]
    d.unresolved = [unres(v, "HomeController", "mvc_controller", controller="Home")]
    link(d)
    assert edges(d)[("IMPORTS", v, "dotnet:web:Acme.Web.Controllers.HomeController")]["confidence"] == 0.5


def test_child_actions():
    d = graph()
    v = "file:r/Web/Views/Home/Index.cshtml"
    d.unresolved = [unres(v, "NavController.Render", "mvc_action", controller="Nav", action="Render", area=""),
                    unres(v, "HomeController.Menu", "mvc_action", controller="Home", action="Menu", area=""),
                    unres(v, "HomeController.Gone", "mvc_action", controller="Home", action="Gone", area=""),
                    unres(v, "NopeController.X", "mvc_action", controller="Nope", action="X", area="")]
    link(d)
    e = edges(d)
    assert ("CALLS", v, "dotnet:web:Acme.Web.Controllers.NavController.Render()") in e
    assert e[("CALLS", v, "dotnet:web:Acme.Web.Controllers.HomeController")]["confidence"] == 0.6           # GET and POST overloads: the controller, not a method
    assert sorted((u["kind"], u["text"]) for u in d.unresolved) == [("mvc_action_not_found", "HomeController.Gone"), ("type_not_found", "NopeController.X")]


def test_records_from_unknown_nodes_and_other_kinds_are_left_alone():
    d = graph()
    d.unresolved = [unres("file:r/ghost.aspx", "A.B", "page_inherits"), unres(PAGE, "x", "sql_read"), unres(PAGE, "Acme.Web.DefaultPage", "unexpanded_variable")]
    link(d)
    assert len(d.unresolved) == 3 and not edges(d)
