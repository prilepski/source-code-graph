"""The classification review pack: evidence for the team that owns a repository."""
from __future__ import annotations

from pathlib import Path

import pytest

from legacy_graph import classifier, review
from legacy_graph.config import RepoCfg

FILES = {
    "src/App/Program.cs": "class Program {}\n",
    "src/App/Big.cs": "x" * 5000,
    "src/App/Bad.designer.cs": "// designer\n",
    "web/Scripts/jquery-1.4.2.js": "var a;\n",               # vendor by name (jquery*.js)
    "web/Scripts/foo-2.3.1.js": "var foo;\n",                # looks vendored, no rule: a suspect
    "web/Scripts/banner.js": "/*! SomeLib v1 | MIT License */\nvar x;\n",
    "web/Scripts/flat.js": "var a=1;" * 400,                 # one very long line: minified-looking
    "web/Scripts/own.js": "function own() {}\n",
    "packages/lib/x.cs": "class V {}\n",
    "samples/demo.asp": "<% x %>\n",
    "bin/Debug/App.pdb.txt": "committed build output\n",
}


@pytest.fixture
def repo(tmp_path):
    for rel, text in FILES.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return RepoCfg("r", tmp_path)


@pytest.fixture
def pack(repo):
    res = classifier.classify_repo(repo)
    return review.build_review("r", res, repo.path, user_rules=[{"origin": "vendor", "path_glob": "x/*"}])


def test_counts_by_origin_match_the_classifier(repo, pack):
    res = classifier.classify_repo(repo)
    assert pack["files"] == len(res.files) == len(FILES)
    assert pack["by_origin"]["vendor"]["files"] == 2
    assert pack["by_origin"]["generated"]["files"] == 1
    assert pack["by_origin"]["demo"]["files"] == 1


def test_suspects_name_the_reason(pack):
    got = {s["path"]: s["why"] for s in pack["suspects"]["listed"]}
    assert "version number in the file name" in got["web/Scripts/foo-2.3.1.js"]
    assert any("mit license" in w for w in got["web/Scripts/banner.js"])
    assert any("minified" in w for w in got["web/Scripts/flat.js"])
    assert "web/Scripts/own.js" not in got and "src/App/Program.cs" not in got
    assert "web/Scripts/jquery-1.4.2.js" not in got                 # already vendor: not a suspect


def test_most_suspicious_files_are_listed_first(pack):
    why = [len(s["why"]) for s in pack["suspects"]["listed"]]
    assert why == sorted(why, reverse=True)


def test_unused_rules_are_listed_and_used_ones_are_not(pack):
    vend = pack["unused_rules"]["vendor directory names"]
    assert "packages" not in vend and "node_modules" in vend
    assert "samples" not in pack["unused_rules"].get("demo directory names", [])
    assert "jquery*.js" not in pack["unused_rules"]["vendor file-name patterns"]


def test_largest_first_party_and_directories(pack):
    assert pack["largest_first_party"][0] == {"path": "src/App/Big.cs", "size": 5000}
    top = pack["top_dirs"][0]
    assert top["dir"] == "web/Scripts" and top["counts"]["first-party"] == 4


def test_build_output_directories_are_flagged(pack):
    assert pack["build_output_dirs"]["first_party_files"] == 1
    assert pack["build_output_dirs"]["examples"] == ["bin/Debug/App.pdb.txt"]


def test_samples_are_deterministic_and_bounded(repo):
    res = classifier.classify_repo(repo)
    a = review.build_review("r", res, repo.path)
    b = review.build_review("r", res, repo.path)
    assert a == b
    assert all(len(v) <= review.SAMPLE_PER_ORIGIN for v in a["samples"].values())


def test_render_has_every_section_and_the_questions(pack):
    text = review.render(pack)
    for h in ("## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6.", "## 7.", "## 8.", "## 9. Questions for the team"):
        assert h in text
    assert "`x/*` → vendor" in text                                  # user rules are shown
    assert "classification.ignore_globs" in text


def test_write_review_creates_the_page(repo, tmp_path):
    res = classifier.classify_repo(repo)
    out = tmp_path / "reports"
    out.mkdir()
    p = review.write_review(out, "r", res, repo.path)
    assert p.name == "classification-review-r.md" and p.read_text(encoding="utf-8").startswith("# Classification review: r")


def test_unreadable_header_does_not_break_the_review(repo):
    res = classifier.classify_repo(repo)
    (repo.path / "web/Scripts/own.js").unlink()                      # vanished after classification
    pack = review.build_review("r", res, repo.path)
    assert pack["files"] == len(FILES)
