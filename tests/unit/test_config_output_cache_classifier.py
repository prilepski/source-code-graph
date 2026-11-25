"""Config validation, output directory guard, hash cache and file classifier."""
from __future__ import annotations

import json
import os
import sys

import pytest

from legacy_graph import classifier, config, output
from legacy_graph.cache import ContentCache, HashCache, sha256_file


# ---------------- config ----------------
def write_cfg(tmp_path, data, name="config.json"):
    p = tmp_path / name
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


@pytest.fixture
def repo_dir(tmp_path):
    r = tmp_path / "aqs-src"
    r.mkdir()
    return r


def good(tmp_path, repo_dir, **over):
    cfg = {"version": 1, "output": {"dir": "out"}, "repositories": [{"name": "aqs", "path": str(repo_dir)}]}
    cfg.update(over)
    return cfg


def errors_of(tmp_path, data):
    with pytest.raises(config.ConfigError) as ei:
        config.load_config(write_cfg(tmp_path, data))
    return ei.value.errors


def test_minimal_valid_config_and_defaults(tmp_path, repo_dir):
    c = config.load_config(write_cfg(tmp_path, good(tmp_path, repo_dir)))
    assert c.repositories[0].name == "aqs" and c.repositories[0].scopes == ("all",)
    assert c.output.dir == (tmp_path / "out") and c.output.include_snippets is True and c.output.keep_intermediate is False
    assert c.adapters == () and c.classification.rules == ()


def test_relative_paths_resolve_against_the_config_file_not_the_cwd(tmp_path, repo_dir, monkeypatch):
    sub = tmp_path / "cfgs"
    sub.mkdir()
    (sub / "src").mkdir()
    monkeypatch.chdir(tmp_path)
    data = good(tmp_path, repo_dir, output={"dir": "o"}, repositories=[{"name": "r", "path": "src"}])
    c = config.load_config(write_cfg(sub, data))
    assert c.output.dir == sub / "o" and c.repositories[0].path == sub / "src"


def test_env_vars_and_tilde_are_expanded(tmp_path, repo_dir, monkeypatch):
    monkeypatch.setenv("GRAPH_OUT", str(tmp_path / "from-env"))
    c = config.load_config(write_cfg(tmp_path, good(tmp_path, repo_dir, output={"dir": "${GRAPH_OUT}/x"})))
    assert c.output.dir == tmp_path / "from-env" / "x"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    c = config.load_config(write_cfg(tmp_path, good(tmp_path, repo_dir, output={"dir": "~/o"})))
    assert c.output.dir == tmp_path / "o"


def test_all_problems_are_reported_together_with_json_paths(tmp_path):
    errs = errors_of(tmp_path, {"version": 2, "bogus": 1, "output": {}, "repositories": [{"name": "Bad Name", "path": "/nope"}]})
    text = "\n".join(errs)
    for needle in ["$.version", "unknown key 'bogus'", "$.output.dir", "$.repositories[0].name", "$.repositories[0].path"]:
        assert needle in text, text


@pytest.mark.parametrize("mutate,needle", [
    (lambda d, r: d.update(repositories=[]), "$.repositories: required"),
    (lambda d, r: d.pop("output"), "$.output: required"),
    (lambda d, r: d["output"].update(include_snippets="yes"), "include_snippets: must be true or false"),
    (lambda d, r: d["output"].update(extra=1), "unknown key 'extra'"),
    (lambda d, r: d["repositories"].append({"name": "aqs", "path": str(r)}), "duplicate repository name"),
    (lambda d, r: d["repositories"][0].update(scopes=[]), "scopes: must be a non-empty list"),
    (lambda d, r: d.update(adapters=[{"name": "a"}]), "command: required"),
    (lambda d, r: d.update(adapters=[{"name": "a", "command": ["x", "{bogus}"]}]), "unknown placeholder"),
    (lambda d, r: d.update(adapters=[{"name": "a", "command": ["x"], "repos": ["zzz"]}]), "unknown repository 'zzz'"),
    (lambda d, r: d.update(adapters=[{"name": "a", "command": ["x"], "timeout_seconds": 0}]), "timeout_seconds"),
    (lambda d, r: d.update(adapters=[{"name": "a", "command": ["x"]}, {"name": "a", "command": ["y"]}]), "duplicate adapter"),
    (lambda d, r: d.update(classification={"rules": [{"origin": "weird", "path_glob": "*"}]}), "needs 'origin'"),
])
def test_config_validation(tmp_path, repo_dir, mutate, needle):
    d = good(tmp_path, repo_dir)
    mutate(d, repo_dir)
    assert any(needle in e for e in errors_of(tmp_path, d)), errors_of(tmp_path, d)


def test_adapter_placeholders_are_accepted(tmp_path, repo_dir):
    d = good(tmp_path, repo_dir, adapters=[{"name": "tsql", "command": ["python", "a.py", "--repo", "{repo_path}", "--out", "{out_dir}"], "repos": ["aqs"]}])
    c = config.load_config(write_cfg(tmp_path, d))
    assert c.adapters[0].repos == ("aqs",)


def test_repository_inside_output_dir_is_rejected_but_output_inside_repository_is_fine(tmp_path, repo_dir):
    inside = good(tmp_path, repo_dir, output={"dir": str(tmp_path)})                  # output dir contains the repo
    assert any("inside the output directory" in e for e in errors_of(tmp_path, inside))
    ok = good(tmp_path, repo_dir, output={"dir": str(repo_dir / "graph-out")})        # output dir inside the repo
    assert config.load_config(write_cfg(tmp_path, ok)).output.dir == repo_dir / "graph-out"


def test_same_directory_twice_is_rejected(tmp_path, repo_dir):
    d = good(tmp_path, repo_dir, repositories=[{"name": "a", "path": str(repo_dir)}, {"name": "b", "path": str(repo_dir)}])
    assert any("same directory" in e for e in errors_of(tmp_path, d))


def test_bad_json_and_missing_file_are_config_errors(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("{oops", encoding="utf-8")
    with pytest.raises(config.ConfigError, match="not valid JSON"):
        config.load_config(p)
    with pytest.raises(config.ConfigError, match="not found"):
        config.load_config(tmp_path / "missing.json")
    p.write_text("[]", encoding="utf-8")
    with pytest.raises(config.ConfigError, match="must be a JSON object"):
        config.load_config(p)


# ---------------- output ----------------
def test_prepare_creates_new_directory_with_marker(tmp_path):
    lay = output.prepare(tmp_path / "a" / "b")
    assert lay.marker.exists() and json.loads(lay.marker.read_text())["tool"] == "legacy-graph"
    assert lay.db == tmp_path / "a" / "b" / "db" / "codegraph.sqlite"


def test_prepare_accepts_empty_dir_and_our_own_dir_but_refuses_foreign_content(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    output.prepare(empty)
    output.prepare(empty)                                   # second run: marker present
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "precious.txt").write_text("keep me")
    with pytest.raises(output.OutputError, match="refusing to write into non-empty directory"):
        output.prepare(foreign)
    assert (foreign / "precious.txt").read_text() == "keep me" and not (foreign / output.MARKER).exists()


def test_prepare_rejects_a_file_path(tmp_path):
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(output.OutputError, match="not a directory"):
        output.prepare(f)


def test_clean_work_removes_intermediates_and_keeps_everything_else(tmp_path):
    lay = output.prepare(tmp_path / "o")
    for d in (lay.db_dir, lay.reports, lay.work, lay.viewer, lay.mcp, lay.cache):
        d.mkdir()
        (d / "f.txt").write_text("x")
    (lay.work / "classify").mkdir()
    (lay.work / "classify" / "n.jsonl").write_text("x")
    lay.manifest.write_text("{}")
    output.clean_work(lay)
    assert not (lay.work / "f.txt").exists() and not (lay.work / "classify").exists()     # intermediates are removed
    assert (lay.cache / "f.txt").exists()                                                  # the cache survives rebuilds
    # the previous graph stays until a new one is published: a build that fails must not have touched it
    assert (lay.db_dir / "f.txt").exists() and (lay.reports / "f.txt").exists() and lay.manifest.exists()
    assert (lay.viewer / "f.txt").exists() and (lay.mcp / "f.txt").exists() and lay.marker.exists()


def test_publish_file_and_dir_replace_the_old_content_in_place(tmp_path):
    new_db, old_db = tmp_path / "stage" / "new.sqlite", tmp_path / "db" / "codegraph.sqlite"
    new_db.parent.mkdir()
    old_db.parent.mkdir()
    new_db.write_text("new")
    old_db.write_text("old")
    output.publish_file(new_db, old_db, "database")
    assert old_db.read_text() == "new" and not new_db.exists()
    out_dir, stage_dir = tmp_path / "reports", tmp_path / "stage" / "reports"
    out_dir.mkdir()
    (out_dir / "stale.md").write_text("stale")
    stage_dir.mkdir()
    (stage_dir / "coverage.md").write_text("fresh")
    output.publish_dir(stage_dir, out_dir, "reports directory")
    assert sorted(p.name for p in out_dir.iterdir()) == ["coverage.md"] and not stage_dir.exists()


def test_publish_file_that_cannot_be_replaced_leaves_the_old_file_and_says_so(tmp_path, monkeypatch):
    src, dst = tmp_path / "new", tmp_path / "old"
    src.write_text("new")
    dst.write_text("old")
    monkeypatch.setattr(output.time, "sleep", lambda s: None)

    def locked(a, b):
        raise PermissionError(13, "The process cannot access the file because it is being used by another process")
    monkeypatch.setattr(output.os, "replace", locked)
    with pytest.raises(output.OutputError, match="previous database was left in place"):
        output.publish_file(src, dst, "database")
    assert dst.read_text() == "old" and src.read_text() == "new"


def test_atomic_write_leaves_no_temp_file(tmp_path):
    p = tmp_path / "x" / "m.json"
    output.atomic_write_text(p, "a\nb\n")
    assert p.read_bytes() == b"a\nb\n" and [x.name for x in p.parent.iterdir()] == ["m.json"]


# ---------------- caches ----------------
def test_hash_cache_hits_on_unchanged_files_and_rehashes_changed_ones(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("one")
    cache = HashCache(tmp_path / "hc.json")
    h1 = cache.sha256("r/a.txt", f)
    assert h1 == sha256_file(f) and (cache.hits, cache.misses) == (0, 1)
    cache.sha256("r/a.txt", f)
    assert (cache.hits, cache.misses) == (1, 1)
    cache.save()
    again = HashCache(tmp_path / "hc.json")                   # persisted across runs
    again.sha256("r/a.txt", f)
    assert (again.hits, again.misses) == (1, 0)
    f.write_text("changed!")
    assert again.sha256("r/a.txt", f) == sha256_file(f) and again.misses == 1


def test_damaged_hash_cache_is_ignored(tmp_path):
    (tmp_path / "hc.json").write_text("not json at all")
    f = tmp_path / "a"
    f.write_text("x")
    assert HashCache(tmp_path / "hc.json").sha256("k", f) == sha256_file(f)


def test_content_cache_roundtrip_and_key_sensitivity(tmp_path):
    c = ContentCache(tmp_path / "cc")
    k = c.key("tsql@1.0", "abc")
    assert c.get(k) is None
    c.put(k, b"result")
    assert c.get(k) == b"result"
    assert c.key("tsql@1.0", "abc") == k and c.key("tsql@1.1", "abc") != k and c.key("tsql@1.0ab", "c") != k


# ---------------- classifier ----------------
@pytest.mark.parametrize("path,head,origin", [
    ("src/Orders/OrderService.cs", b"class X{}", "first-party"),
    ("db/Orders/usp_Get.sql", b"CREATE PROCEDURE", "first-party"),
    ("Web/Scripts/jquery-1.4.2.min.js", b"", "vendor"),
    ("Web/Scripts/Site.min.css", b"", "vendor"),
    ("node_modules/x/index.js", b"", "vendor"),
    ("ThirdParty/lib/a.cs", b"", "vendor"),                  # case-insensitive directory match
    ("app/xulrunner/chrome/x.js", b"", "vendor"),
    ("src/Form1.Designer.cs", b"", "generated"),
    ("src/Reference.cs", b"", "generated"),
    ("src/Dal/Orders.cs", b"//------\n// <auto-generated>\n//   This code was generated by a tool.", "generated"),
    ("src/Dal/Hand.cs", b"// written by hand, mentions nothing special", "first-party"),
    ("samples/demo.asp", b"", "demo"),
    ("tools/Examples/x.ps1", b"", "demo"),
    ("a/b/c.bin.txt", b"", "first-party"),
])
def test_default_classification(path, head, origin):
    assert classifier.Classifier().classify(path, head)[0] == origin


def test_header_marker_only_counts_for_text_extensions_and_beyond_the_header_window_is_ignored():
    clf = classifier.Classifier()
    assert clf.classify("notes.txt", b"<auto-generated>")[0] == "first-party"
    assert clf.classify("a.cs", b"x" * 3000 + b"<auto-generated>")[0] == "first-party"


def test_vendor_beats_generated_and_user_rules_beat_everything():
    cfg = config.ClassifyCfg(rules=({"origin": "first-party", "path_glob": "vendor/ours/*", "reason": "we own this"},
                                    {"origin": "demo", "path_glob": "legacy/old-stuff/*"}))
    clf = classifier.Classifier(cfg)
    assert clf.classify("vendor/ours/a.cs") == ("first-party", "we own this")
    assert clf.classify("vendor/theirs/a.cs")[0] == "vendor"
    assert clf.classify("legacy/old-stuff/x.sql") == ("demo", "config rule legacy/old-stuff/*")
    assert classifier.Classifier().classify("vendor/x.designer.cs")[0] == "vendor"


def make_repo(root):
    files = {
        "src/A.cs": "class A {}",
        "src/A.Designer.cs": "// designer",
        "db/t.sql": "create table t (id int)",
        "Scripts/jquery.min.js": "(function(){})()",
        "samples/s.asp": "<% x %>",
        ".git/config": "[core]",
        "bin/app.exe": "MZ\0\0binary",
        "graph-out/db/old.sqlite": "previous output",
    }
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode("latin-1"))
    return root


def repo_cfg(root, name="aqs"):
    return config.RepoCfg(name, root)


def test_classify_repo_walks_labels_skips_vcs_binary_and_the_output_directory(tmp_path):
    root = make_repo(tmp_path / "r")
    res = classifier.classify_repo(repo_cfg(root), exclude=[root / "graph-out"])
    got = {f.path: f.origin for f in res.files}
    assert got == {"src/A.cs": "first-party", "src/A.Designer.cs": "generated", "db/t.sql": "first-party",
                   "Scripts/jquery.min.js": "vendor", "samples/s.asp": "demo"}
    assert res.binary_skipped == 1 and res.unreadable == []
    assert [f.path for f in res.files] == sorted(got)                       # deterministic order


def test_classify_repo_ignore_globs_and_hash_cache(tmp_path):
    root = make_repo(tmp_path / "r")
    cache = HashCache(tmp_path / "hc.json")
    cfg = config.ClassifyCfg(ignore_globs=("samples/*", "graph-out/*"))
    r1 = classifier.classify_repo(repo_cfg(root), cfg, cache=cache)
    assert "samples/s.asp" not in {f.path for f in r1.files} and r1.cache_misses == len(r1.files) and r1.cache_hits == 0
    r2 = classifier.classify_repo(repo_cfg(root), cfg, cache=cache)
    assert r2.cache_hits == len(r2.files) and r2.cache_misses == 0
    assert [f.sha256 for f in r1.files] == [f.sha256 for f in r2.files]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlinks_are_not_followed(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    (root / "real.cs").write_text("class X{}")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    os.symlink(outside, root / "link.txt")
    os.symlink(tmp_path, root / "dirlink")
    assert [f.path for f in classifier.classify_repo(repo_cfg(root)).files] == ["real.cs"]


def test_records_are_valid_and_carry_provenance(tmp_path):
    from legacy_graph import records, schema_def
    root = make_repo(tmp_path / "r")
    res = classifier.classify_repo(repo_cfg(root), exclude=[root / "graph-out"])
    nodes, edges = classifier.to_records(repo_cfg(root), res)
    s = schema_def.load_schema()
    assert nodes[0]["id"] == "repo:aqs" and len(nodes) == 1 + len(res.files) and len(edges) == len(res.files)
    assert all(records.validate_node(n, s, {"aqs"}) == [] for n in nodes)
    assert all(records.validate_edge(e, s, {"aqs"}) == [] for e in edges)
    f = next(n for n in nodes if n["id"] == "file:aqs/Scripts/jquery.min.js")
    assert f["origin"] == "vendor" and f["props"]["origin_reason"] == "file name matches *.min.*" and len(f["props"]["sha256"]) == 64
    assert f["file"] == "aqs/Scripts/jquery.min.js"


def test_summary_counts(tmp_path):
    root = make_repo(tmp_path / "r")
    s = classifier.classify_repo(repo_cfg(root), exclude=[root / "graph-out"]).summary()
    assert s["files"] == 5 and s["binary_skipped"] == 1
    assert s["by_origin"] == {"demo": 1, "first-party": 2, "generated": 1, "vendor": 1}
    assert s["top_extensions"][".cs"] == {"first-party": 1, "generated": 1}


# Gaps found by running the path rules over the 10,940 files of Dnn.Platform (a vendor-heavy .NET Framework code base).
@pytest.mark.parametrize("path,origin", [
    ("Website/Resources/Shared/scripts/slides.min.jquery.js", "vendor"),          # '.min' is not the last name segment
    ("Website/Resources/Shared/components/CodeEditor/lib/codemirror.js", "vendor"),
    ("EditBar/scripts/contrib/require.js", "vendor"),
    ("Web/external/charts/chart.js", "vendor"),
    ("Site/3rdParty/x/y.js", "vendor"),
    ("Website/Resources/Shared/scripts/dnn.jquery.js", "first-party"),            # first-party plugin that merely mentions jQuery
    ("Website/Resources/Shared/scripts/dnn.jquery.tooltip.js", "first-party"),
    ("Dnn.React.Common/src/DatePicker/timeZones.js", "first-party"),
    ("Admin/ClientSide/Sites.Web/src/_exportables/lib/SitesListView.js", "first-party"),   # a generic 'lib' folder is not vendor on its own
])
def test_rules_from_a_real_vendor_heavy_codebase(path, origin):
    assert classifier.Classifier().classify(path)[0] == origin


# Phase 8: gaps found by measuring how many web edges came from vendored files in Orchard (947 vendor files before) and Dnn.Platform (426 before).
@pytest.mark.parametrize("path,head,origin,reason", [
    ("src/Orchard.Web/Modules/Orchard.Templates/Scripts/codemirror/lib/codemirror.css", b"", "vendor", "directory 'codemirror'"),
    ("Modules/Orchard.Resources/Assets/Js/Bootstrap/modal.js", b"", "vendor", "directory 'bootstrap'"),
    ("Modules/Orchard.Resources/Styles/FontAwesome/all.css", b"", "vendor", "directory 'fontawesome'"),
    ("Modules/Orchard.Resources/Assets/Css/jQuery.Colorbox/colorbox.css", b"", "vendor", "directory 'jquery.colorbox' matches jquery.*"),
    ("Website/Resources/Shared/components/MonacoEditor/basic-languages/sql/sql.js", b"", "vendor", "directory 'monacoeditor'"),
    ("Website/Resources/Shared/components/SimpleMDE/simplemde.js", b"", "vendor", "directory 'simplemde'"),
    ("Scripts/app-min.js", b"", "vendor", "file name matches *-min.js"),
    ("Scripts/all.pack.js", b"", "vendor", "file name matches *.pack.js"),
    ("Scripts/js.cookie.js", b"/*! JavaScript Cookie v2.2.0 */\n", "first-party", "default"),                    # not on the list of banners
    ("Scripts/nprogress.js", b"/* NProgress, (c) 2013, 2014 Rico Sta. Cruz - http://ricostacruz.com/nprogress\n * @license MIT */", "vendor", "header names the library 'nprogress'"),
    ("Scripts/lib.js", b"/*! jQuery v1.9.1 | (c) 2005, 2012 jQuery Foundation */", "vendor", "header names the library 'jquery v'"),
    ("Scripts/lib.css", b"\xef\xbb\xbf  /*!\n * Bootstrap v3.3.7 (http://getbootstrap.com)\n */", "vendor", "header names the library 'bootstrap v'"),
    ("Scripts/mine.js", b"/* our own plugin, needs jQuery v1.9 */\nfunction a(){}", "vendor", "header names the library 'jquery v'"),   # still a banner mention: a known trade-off
    ("Scripts/cm-mode.js", b"// CodeMirror, copyright (c) by Marijn Haverbeke and others\n// Distributed under an MIT license\n(function(){})()", "vendor", "header names the library 'codemirror'"),
    ("Scripts/ours2.js", b"// our code\nvar a;\n// we use CodeMirror here\n", "first-party", "default"),                                 # a mention after the opening comment is not a banner
    ("Scripts/_references.js", b"/// <reference path=\"Lib/underscore.js\" />\n", "first-party", "default"),              # a line comment list is not a banner
    ("Scripts/ours.js", b"function a(){}\n/*! jQuery v1.9.1 */\n", "first-party", "default"),                                # the banner must open the file
    ("Scripts/gen.js", b"/*\n** NOTE: This file is generated by Gulp and should not be edited\n*/\n", "generated", "header contains 'file is generated by'"),
    ("Website/Resources/Shared/scripts/dnn.jquery.js", b"/* DNN jQuery plugins */", "first-party", "default"),                  # unchanged from Phase 4
])
def test_vendor_directories_and_banners_from_orchard_and_dnn(path, head, origin, reason):
    assert classifier.Classifier().classify(path, head) == (origin, reason)


def test_the_demo_page_of_a_vendored_library_is_vendor_too(tmp_path):
    """CodeMirror's `mode/<language>/index.html` sits next to vendor scripts only; an html page next to first-party scripts, or alone, stays first-party."""
    root = tmp_path / "r"
    files = {
        "lib/mode/clike/clike.js": "// CodeMirror, copyright (c) by Marijn Haverbeke and others\nfunction a(){}", "lib/mode/clike/index.html": "<html/>",
        "lib/mode/clike/test.htm": "<html/>", "lib/mode/clike/notes.txt": "x",
        "app/Scripts/site.js": "function mine(){}", "app/Scripts/page.html": "<html/>",
        "app/Scripts2/jquery.min.js": "x", "app/Scripts2/mine.js": "function m(){}", "app/Scripts2/page.html": "<html/>",
        "docs/index.html": "<html/>",
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode("utf-8"))
    got = {f.path: (f.origin, f.reason) for f in classifier.classify_repo(repo_cfg(root)).files}
    assert got["lib/mode/clike/index.html"] == ("vendor", "page in a directory whose scripts are all vendor")
    assert got["lib/mode/clike/test.htm"][0] == "vendor"
    assert got["lib/mode/clike/notes.txt"][0] == "first-party"                     # only html pages
    assert got["app/Scripts/page.html"][0] == "first-party" and got["app/Scripts2/page.html"][0] == "first-party"          # a first-party script is next to it
    assert got["docs/index.html"][0] == "first-party"                                # no scripts at all


def test_a_file_that_cannot_be_deleted_is_reported_not_a_traceback(tmp_path, monkeypatch):
    """Windows cannot delete a file that another program has open; the message must say so."""
    import shutil
    lay = output.prepare(tmp_path / "out")
    lay.reports.mkdir(parents=True, exist_ok=True)
    (lay.reports / "coverage.md").write_text("x")

    def locked(*a, **k):
        raise PermissionError(13, "The process cannot access the file because it is being used by another process")
    monkeypatch.setattr(shutil, "rmtree", locked)
    with pytest.raises(output.OutputError, match="open in another program"):
        output.rmtree(lay.reports)


def test_content_cache_survives_many_writers_storing_the_same_key_at_once(tmp_path):
    """Identical files make workers store the same key together (seen on a real corpus: a rename of a shared temp name failed)."""
    from concurrent.futures import ThreadPoolExecutor
    from legacy_graph.cache import ContentCache
    cache = ContentCache(tmp_path)
    key = cache.key("a")
    with ThreadPoolExecutor(16) as ex:
        list(ex.map(lambda i: cache.put(key, b"same"), range(200)))
    assert cache.get(key) == b"same" and [p for p in tmp_path.rglob("*.tmp")] == []


# ---- UTF-16 and UTF-32 text is not binary
def _write_files(tmp_path, files: dict[str, bytes]):
    from legacy_graph.config import RepoCfg
    for rel, data in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return RepoCfg(name="r", path=tmp_path)


def test_utf16_and_utf32_text_files_are_classified_and_real_binaries_are_still_skipped(tmp_path):
    from legacy_graph.classifier import classify_repo
    asp = '<%@ Language=VBScript %>\r\n<!--#include file="inc.asp"-->\r\n'
    repo = _write_files(tmp_path, {
        "web/le_bom.asp": b"\xff\xfe" + asp.encode("utf-16-le"),
        "web/be_bom.asp": b"\xfe\xff" + asp.encode("utf-16-be"),
        "web/le_nobom.bat": "@echo off\r\ncall build.bat\r\n".encode("utf-16-le"),
        "web/be_nobom.sql": "CREATE TABLE dbo.T (a int)\r\nGO\r\n".encode("utf-16-be"),
        "web/u32.ps1": b"\xff\xfe\x00\x00" + "Write-Host hi\r\n".encode("utf-32-le"),
        "bin/app.exe": b"MZ\x00\x00\x90\x00\x03\x00\x00\x00\x04\x00" * 40,
        "bin/both_parities.dat": bytes(range(256)) * 4,
        "bin/le_but_binary.dat": b"\x01\x00\x02\x00\x03\x00\x04\x00\x05\x00\x06\x00" * 100,
    })
    res = classify_repo(repo)
    assert sorted(f.path for f in res.files) == ["web/be_bom.asp", "web/be_nobom.sql", "web/le_bom.asp", "web/le_nobom.bat", "web/u32.ps1"]
    assert res.binary_skipped == 3


def test_header_markers_are_found_in_a_utf16_file(tmp_path):
    from legacy_graph.classifier import classify_repo
    text = "// <auto-generated>\r\n// This code was generated by a tool.\r\nclass A {}\r\n"
    repo = _write_files(tmp_path, {"src/A.cs": b"\xff\xfe" + text.encode("utf-16-le")})
    (f,) = classify_repo(repo).files
    assert f.origin == "generated" and "auto-generated" in f.reason


def test_decode_reads_every_wide_flavour_and_still_reads_ansi_and_utf8():
    from legacy_graph.adapters.textfile import decode
    t = "SELECT 1 -- café\r\n"
    assert decode(b"\xff\xfe" + t.encode("utf-16-le")) == t
    assert decode(b"\xfe\xff" + t.encode("utf-16-be")) == t
    assert decode(t.encode("utf-16-le")) == t and decode(t.encode("utf-16-be")) == t
    assert decode(b"\xff\xfe\x00\x00" + t.encode("utf-32-le")) == t
    assert decode(b"\xef\xbb\xbf" + t.encode("utf-8")) == t and decode(t.encode("utf-8")) == t
    assert decode("café".encode("cp1252")) == "café"
