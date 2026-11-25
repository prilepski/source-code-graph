"""Phase 8 exit gate: accuracy of the web, generators and pipeline adapters and of the web linker on real corpora (designs/web-generators-pipelines-accuracy.md).

Thresholds are PROPOSED values, to be confirmed by the project owner; the lower bound of the 95% Wilson interval is what is asserted. The labels were made by an AI
assistant and no human has reviewed them (tests/phase8-eval/gold/README.md).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phase8_gold as g  # noqa: E402

PRECISION_LOWER_BOUND = 0.90          # proposed; measured about 0.96 (web), 0.95 (generators), 0.93 (pipeline), 0.93 (web linker)
NAME_OF = {v: k for k, v in g.CORPORA.items()}
_RESULTS: dict = {}


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    return tmp_path_factory.mktemp("p8eval")


def result(tech: str, adapter: str, work: Path, include_vendor: bool = False) -> tuple[str, Path, dict]:
    name = NAME_OF[tech]
    key = (name, adapter, include_vendor)
    root = g.corpus(name)
    if key not in _RESULTS:
        _RESULTS[key] = g.run_adapter(adapter, name, root, work, include_vendor)
    return name, root, _RESULTS[key]


def sample(gold: dict, adapter: str, corpus: str) -> list[dict]:
    return [i for i in gold["adapters"][adapter] if i["corpus"] == corpus]


def check_sample(gold: dict, adapter: str, corpus: str, edges: list[dict]) -> None:
    have = {(e["from"], e["rel"], e["to"]): e["confidence"] for e in edges}
    items = sample(gold, adapter, corpus)
    lost = [(i["from"], i["rel"], i["to"]) for i in items if i["label"] == "TP" and have.get((i["from"], i["rel"], i["to"]), 0) < 0.5]
    wrong = [(i["from"], i["rel"], i["to"]) for i in items if i["label"] == "FP" and have.get((i["from"], i["rel"], i["to"]), 0) >= 0.5]
    assert lost == [] and wrong == [] and items, (lost, wrong)


def test_the_gold_file_is_well_formed():
    gold = g.load_gold()
    a = gold["adapters"]
    assert {k: len(v) for k, v in a.items()} == {"web": 89, "generators": 72, "pipeline": 53, "linker": 77}
    for k, items in a.items():
        keys = [(i["corpus"], i["from"], i["rel"], i["to"]) for i in items]
        assert len(set(keys)) == len(keys), k
    assert all(i["label"] == "TP" for k in ("web", "generators", "pipeline") for i in a[k])
    assert [i["label"] for i in a["linker"]].count("FP") == 1                      # the cross-project controller convention, removed
    assert gold["populations"]["web"] == {"orchard": 16, "dnn": 375} and gold["populations"]["linker"] == {"orchard": 527, "dnn": 302}


def test_wilson_lower_bounds_of_the_adjudicated_samples():
    a = g.load_gold()["adapters"]
    for k in ("web", "generators", "pipeline", "linker"):
        tp = sum(1 for i in a[k] if i["label"] == "TP")
        assert g.wilson(tp, len(a[k]))[0] >= PRECISION_LOWER_BOUND, k


# ----------------------------------------------------------------------------------------------------------------------------------- web
@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["aspnet_web_markup", "web_styling"])
def test_web_audit_sample_recall_and_vendor_noise(tech, corpus_verdict, work):
    name, root, res = result(tech, "web", work)
    a = g.audit_web(root, res["edges"])
    assert a["wrong"] == [], a["wrong"][:5]                                              # every edge cites a line that holds the file it points at
    assert res["errors"] == []
    check_sample(g.load_gold(), "web", name, g.real_edges(res["edges"]))
    rc = g.recall_web(root, res, name)
    # vendor files are not read: no edge cites one
    cited = {e["evidence"]["file"].split("/", 1)[1] for e in g.real_edges(res["edges"])}
    assert not [p for p in cited if res["origins"].get(p) == "vendor"]
    _, _, with_vendor = result(tech, "web", work, include_vendor=True)
    assert len(with_vendor["edges"]) > len(res["edges"])                                  # the vendor files would have added edges (Orchard 34, Dnn 4 from files, 1,100 from the library demo pages)
    if name == "orchard":
        assert a["edges"] == 16 and rc["import"] == [10, 10] and rc["razor_partial_literals"] == [5, 5] and rc["razor_layout_literals"] == [0, 0]
    else:
        assert a["edges"] == 375                                                           # 1,101 before the demo pages of vendored libraries became vendor
        assert rc["script"] == [10, 10] and rc["stylesheet"] == [1, 1] and rc["import"] == [47, 47]
        assert rc["codebehind"] == [136, 136] and rc["usercontrol"] == [3, 3]
        assert rc["inherits_directives"] == rc["inherits_records"] == 166                 # every Inherits directive became a record (or a framework base)
        assert rc["handler_attributes"][0] == rc["handler_attributes"][1]
        assert rc["missed_samples"] == []


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["web_styling"])
def test_dnn_hand_checked_facts(tech, corpus_verdict, work):
    _, _, res = result(tech, "web", work)
    es = {(e["from"], e["rel"], e["to"]): e for e in res["edges"]}
    page = "file:dnn/DNN Platform/Website/Default.aspx"
    e = es[(page, "IMPORTS", "file:dnn/DNN Platform/Website/Default.aspx.cs")]
    assert e["confidence"] == 0.95 and e["evidence"]["line"] == 1
    reg = es[("file:dnn/DNN Platform/Website/DesktopModules/Admin/Authentication/Login.ascx", "INCLUDES", "file:dnn/DNN Platform/Website/DesktopModules/Admin/Security/Password.ascx")]
    assert reg["evidence"]["line"] == 6 and reg["confidence"] == 0.95
    ss = es[("file:dnn/DNN Platform/Website/Portals/_default/Skins/_default/WebControlSkin/Default/Grid.Default.css", "IMPORTS",
             "file:dnn/DNN Platform/Website/Portals/_default/Skins/_default/WebControlSkin/Default/ComboBox.Default.css")]
    assert ss["evidence"]["line"] == 2                                                   # `@import url(ComboBox.Default.css);`
    assert any(r["kind"] == "page_inherits" and r["text"] == "DotNetNuke.Framework.DefaultPage" and r["codebehind"] == "DNN Platform/Website/Default.aspx.cs"
               for r in res["unresolved"])


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["aspnet_web_markup"])
def test_orchard_hand_checked_facts(tech, corpus_verdict, work):
    _, _, res = result(tech, "web", work)
    es = {(e["from"], e["rel"], e["to"]): e for e in res["edges"]}
    base = "file:orchard/src/Orchard.Web/Modules/"
    p = es[(base + "Orchard.MediaPicker/Views/Admin/Index.cshtml", "INCLUDES", base + "Orchard.MediaPicker/Views/Admin/Tab_Gallery.cshtml")]
    assert p["confidence"] == 0.9 and p["evidence"]["line"] == 47                        # the controller's folder holds it
    q = es[(base + "Orchard.Layouts/Views/Element/Edit.cshtml", "INCLUDES", base + "Orchard.Layouts/Views/ElementEditor.cshtml")]
    assert q["confidence"] == 0.7                                                       # only the Views root holds it: a modular-engine convention
    f = es[("file:orchard/src/Orchard.Specs/Hosting/Simple.Web/Simple/Page.aspx", "CALLS", "file:orchard/src/Orchard.Specs/Hosting/Simple.Web/Simple/Results.aspx")]
    assert f["evidence"]["line"] == 11 and f["confidence"] == 0.8                        # `<form action="<%=ResolveUrl("~/Simple/Results.aspx") %>">`
    kinds = {r["kind"] for r in res["unresolved"]}
    assert {"view_model", "mvc_controller"} <= kinds


# ----------------------------------------------------------------------------------------------------------------------------------- generators
@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["codegen_t4", "codegen_codesmith"])
def test_generators_audit_sample_and_recall(tech, corpus_verdict, work):
    name, root, res = result(tech, "generators", work)
    a = g.audit_generators(root, res["edges"])
    assert a["wrong"] == [], a["wrong"][:5]
    assert res["errors"] == []
    check_sample(g.load_gold(), "generators", name, g.real_edges(res["edges"]))
    rc = g.recall_generators(root, res)
    assert rc["templates_in_tree"] == rc["template_nodes"]
    assert rc["lastgenoutput_with_committed_output"][0] == rc["lastgenoutput_with_committed_output"][1] and rc["missed_samples"] == []
    if name == "ef6":
        assert rc["template_nodes"] == 13 and rc["lastgenoutput_with_committed_output"] == [17, 17]
        gen = {(e["from"], e["to"]): e for e in res["edges"] if e["rel"] == "GENERATES"}
        e = gen[("template:ef6/src/EntityFramework/Properties/Resources.tt", "file:ef6/src/EntityFramework/Properties/Resources.cs")]
        assert e["confidence"] == 0.95 and e["evidence_class"] == "config" and e["evidence"]["file"] == "ef6/src/EntityFramework/EntityFramework.InternalsVisibleTo.csproj"
        assert e["evidence"]["line"] == 57
        assert sum(1 for e in res["edges"] if e["rel"] == "GENERATES" and e["confidence"] == 0.9) == 94      # the entity files that hang under a template
    else:
        assert rc["template_nodes"] == 529
        assert res["stats"]["generates_csp"] == 6 and res["stats"]["refs_register"] == 703
        e = next(e for e in res["edges"] if e["rel"] == "GENERATES" and e["to"].endswith("CustomPropertiesSample/CustomPropertiesSample.cs"))
        assert e["confidence"] == 0.95 and e["evidence"]["file"].endswith("CustomPropertiesSample.csp") and e["evidence"]["line"] == 4


# ----------------------------------------------------------------------------------------------------------------------------------- pipeline
@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["automation_scripts", "tsql_ssdt"])
def test_pipeline_audit_sample_and_recall(tech, corpus_verdict, work):
    name, root, res = result(tech, "pipeline", work)
    a = g.audit_pipeline(root, res["edges"])
    assert a["wrong"] == [], a["wrong"][:5]
    check_sample(g.load_gold(), "pipeline", name, g.real_edges(res["edges"]))
    rc = g.recall_pipeline(root, res)
    found, linked = rc["script_invocations_that_exist"]
    assert found == linked and rc["missed_samples"] == []
    if name == "dbatools":
        assert a["edges"] == 44 and (found, linked) == (17, 17) and res["stats"]["pipelines_github_actions"] == 19 and res["stats"]["yaml_not_pipeline"] == 10
        assert res["errors"] == []
        # the workflows are full of `${{ secrets.X }}` and `env:` tokens: no key, no value and no `secrets.` expression reaches any output file
        import re
        blob = "".join(p.read_text(encoding="utf-8") for p in (work / name / "pipeline").iterdir() if p.is_file())
        assert "secrets." not in blob and not re.search(r"(?i)(password|passwd|token|api[_-]?key)\s*[:=]", blob)
    else:
        assert (found, linked) == (5, 5) and res["stats"].get("pipelines_azure_developer_cli") == 1


# ----------------------------------------------------------------------------------------------------------------------------------- linker (real codegraph)
@pytest.mark.codegraph
@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["aspnet_web_markup", "web_styling"])
def test_web_linker_on_orchard_and_dnn(tech, corpus_verdict, work):
    name = NAME_OF[tech]
    root = g.corpus(name)
    built = g.build_full(name, root, work)
    assert built.assembled.rejections == []
    edges = g.linked_edges(built)
    a = g.audit_linker(root, edges)
    assert a["wrong"] == [], a["wrong"][:5]                                               # sources the linker did not read agree with every edge
    gold = g.load_gold()
    have = {(e["from"], e["rel"], e["to"]): e["confidence"] for e in edges}
    items = sample(gold, "linker", name)
    assert [i for i in items if i["label"] == "TP" and have.get((i["from"], i["rel"], i["to"]), 0) < 0.5] == []
    assert [i for i in items if i["label"] == "FP" and have.get((i["from"], i["rel"], i["to"]), 0) >= 0.5] == []        # a wrong edge must stay gone
    st = built.coverage["linkers"]["web"]
    if name == "orchard":
        assert st["models_resolved"] >= 321 and st["models_not_found"] == 1                # @model types, 321 of 322
        assert st["views_controller_linked"] >= 204 and st["actions_resolved"] == 1
        assert a["by_kind"]["convention"] >= 204 and all(e["confidence"] == 0.7 for e in edges if (e["snippet"] or "").startswith("MVC convention"))
    else:
        assert st["inherits_resolved"] == 166 and st["handlers_resolved"] == 26 and st["controls_resolved"] == 110
        assert a["by_kind"]["inherits_with_code_behind"] == a["by_kind"]["inherits_declared_in_the_code_behind_file"] == 140
        assert "controls_not_found" not in st and "inherits_not_found" not in st           # recall: every Inherits and every custom control found its type
