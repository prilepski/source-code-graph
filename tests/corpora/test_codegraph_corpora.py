"""The codegraph adapter on a real, license-gated corpus (Dnn.Platform: C#, VB.NET, JavaScript). Needs codegraph installed.

Assertions are floors and ratios (the shared corpus tree grows as other technologies are fetched) plus facts checked by hand on the pinned
commit. Accuracy is measured separately on a reviewed sample (tests/codegraph-eval, designs/codegraph-accuracy.md).
"""
from __future__ import annotations

import json

import pytest

import fetch
from legacy_graph import config, orchestrator

pytestmark = pytest.mark.codegraph


NEEDED = ("csharp_dotnet", "vbnet", "javascript")         # the three file sets of Dnn.Platform this adapter reads; the tree is shared and additive


@pytest.fixture(scope="module")
def dnn(tmp_path_factory):
    for tech in NEEDED:                                    # a clean checkout has only what was fetched: never rely on an earlier test
        c = fetch.fetch_technology(tech)
    tmp = tmp_path_factory.mktemp("cg-dnn")
    cfg = tmp / "config.json"
    cfg.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out"), "keep_intermediate": True},
                               "repositories": [{"name": "dnn", "path": str(c.path)}],
                               "adapters": [{"builtin": "project-build"}, {"builtin": "codegraph"}]}), encoding="utf-8")
    before = sorted(p.name for p in c.path.iterdir())
    res = orchestrator.run_build(config.load_config(cfg))
    st = json.loads((tmp / "out" / "work" / "adapters" / "codegraph" / "dnn" / "stats.json").read_text(encoding="utf-8"))
    return {"res": res, "stats": st, "corpus": c, "top_before": before}


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["csharp_dotnet"])
def test_scale_and_nothing_rejected(tech, dnn, corpus_verdict):
    st, res = dnn["stats"], dnn["res"]
    assert res.assembled.rejections == [] and res.assembled.prop_conflicts == 0
    assert st["staged"] >= 4000 and st["files_indexed"] == st["staged"] and st["files_not_indexed"] == 0       # incl. first-party code in `Build/`
    assert st["nodes"] >= 40000 and st["edges"] >= 100000
    # vendor and minified code stay out; Phase 8's library directories and banners classify most of what was only "minified" before (100 -> 16) as vendor (540 -> 634)
    assert st["vendor_left_out"] > 500 and st["vendor_left_out"] + st["minified_js_left_out"] >= 640
    assert st["codegraph_version"] == st["pinned_version"]


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["csharp_dotnet"])
def test_overload_signatures_are_read_from_the_source(tech, dnn, corpus_verdict):
    sig = dnn["stats"]["mapped"]["signatures"]
    assert sig["read"] / (sig["read"] + sig["unreadable"]) >= 0.98                          # measured 99.3%
    assert dnn["stats"]["mapped"]["id_collisions"] < 0.05 * dnn["stats"]["mapped"]["nodes"]["DotnetMethod"]


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["csharp_dotnet"])
def test_project_references_catch_name_resolution_mistakes(tech, dnn, corpus_verdict):
    ca = dnn["stats"]["mapped"]["cross_assembly"]
    assert ca["supported"] > 10000 and ca["dropped"] > 100
    assert ca["unsupported"] / (ca["supported"] + ca["unsupported"]) < 0.10                 # measured 1.5%; all 21 reviewed ones were wrong calls
    res = dnn["res"]
    from legacy_graph import loader
    con = loader.open_readonly(res.layout.db)
    try:
        listed = con.execute("SELECT COUNT(*) FROM unresolved WHERE kind='not_supported_by_project_references'").fetchone()[0]
        assert 100 < listed <= ca["dropped"]                                              # one row per (source method, call text); several edges can share one
    finally:
        con.close()


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["csharp_dotnet"])
def test_all_three_languages_and_the_relationship_kinds(tech, dnn, corpus_verdict):
    m = dnn["stats"]["mapped"]
    assert m["nodes"]["DotnetType"] > 3000 and m["nodes"]["DotnetMethod"] > 20000 and m["nodes"]["JsFunction"] > 2000 and m["nodes"]["JsClass"] > 20
    for rel in ("CALLS", "INSTANTIATES", "INHERITS", "IMPLEMENTS", "USES_TYPE", "IMPORTS"):
        assert m["edges"][rel] > 100, rel
    langs = set()
    from legacy_graph import loader
    con = loader.open_readonly(dnn["res"].layout.db)
    try:
        langs = {r[0] for r in con.execute("SELECT DISTINCT json_extract(props, '$.language') FROM nodes WHERE json_extract(props, '$.language') IS NOT NULL")}
    finally:
        con.close()
    assert {"csharp", "vb", "javascript"} <= langs


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["csharp_dotnet"])
def test_the_corpus_tree_is_not_modified(tech, dnn, corpus_verdict):
    c = dnn["corpus"]
    assert sorted(p.name for p in c.path.iterdir()) == dnn["top_before"] and not list(c.path.rglob(".codegraph"))


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["csharp_dotnet"])
def test_failed_references_are_accounted_for(tech, dnn, corpus_verdict):
    fr = dnn["stats"]["mapped"]["failed_refs"]
    assert fr["total"]["csharp/calls"] > 30000 and fr["total"]["vbnet/calls"] > 500                  # most are framework calls: never resolvable
    assert fr["type_level_listed"] > 1000 and fr["unique_candidate"]["csharp"] > 1000
