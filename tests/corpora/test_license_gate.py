"""Tests for the license gate itself (offline, no network) plus one live wiring test."""
from __future__ import annotations

import json
import re

import pytest

import license_gate as g

MIT = ("MIT License\n\nCopyright (c) 2020 Someone\n\nPermission is hereby granted, free of charge, to any person "
       "obtaining a copy of this software, to deal in the Software without restriction, including without limitation "
       "the rights to use, copy, modify, merge, publish, distribute, sublicense")
BSD3 = ("Redistribution and use in source and binary forms, with or without modification, are permitted provided "
        "that the following conditions are met: ... Neither the name of the copyright holder nor the names of its "
        "contributors may be used to endorse")
BSD2 = "Redistribution and use in source and binary forms, with or without modification, are permitted provided that"
APACHE = "Apache License\nVersion 2.0, January 2004\nhttp://www.apache.org/licenses/"
GPL3 = ("GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007 ... "
        "use the GNU Lesser General Public License instead of this License")
LGPL = "GNU LESSER GENERAL PUBLIC LICENSE\nVersion 2.1, February 1999 ... GNU General Public License"
MPL = "Mozilla Public License Version 2.0\n1. Definitions"
UNLIC = "This is free and unencumbered software released into the public domain."


@pytest.mark.parametrize("text,expected", [
    (MIT, ["MIT"]), (BSD3, ["BSD-3-Clause"]), (BSD2, ["BSD-2-Clause"]), (APACHE, ["Apache-2.0"]),
    (GPL3, ["GPL"]), (LGPL, ["LGPL"]), (MPL, ["MPL"]), (UNLIC, ["Unlicense"]),
    ("All rights reserved. Do not copy.", []), ("", []),
])
def test_classify(text, expected):
    assert g.classify(text) == expected


POLICY = {"allowed_licenses": g.DEFAULT_ALLOWED}
SHA = "a" * 40


def entry(**repo_overrides):
    repo = {"url": "https://github.com/owner/name", "ref": SHA, "license": "MIT", "subpaths": []}
    repo.update(repo_overrides)
    return {"id": "t", "repo": repo}


def fake(files_by_dir):
    """Fetcher returning canned license files per subpath ('' = repo root)."""
    def fetcher(owner, repo, sha, subpath=""):
        return [{"path": p, "detected": g.classify(t), "head": t[:60]} for p, t in files_by_dir.get(subpath, [])]
    return fetcher


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "CACHE_DIR", tmp_path / "cache")


def check(e, files, **kw):
    return g.check_entry(e, POLICY, fetcher=fake(files), **kw)


def test_allows_permissive_license():
    v = check(entry(), {"": [("LICENSE", MIT)]})
    assert v["status"] == "allowed" and v["detected"] == ["MIT"]


@pytest.mark.parametrize("text,declared", [(GPL3, "GPL"), (LGPL, "LGPL"), (MPL, "MPL")])
def test_drops_restrictive_licenses(text, declared):
    v = check(entry(license=declared), {"": [("LICENSE", text)]})
    assert v["status"] == "dropped" and "allowlist" in v["reason"]


def test_drops_when_no_license_file():
    v = check(entry(), {"": []})
    assert v["status"] == "dropped" and "no license file" in v["reason"]


def test_drops_unrecognised_license_text():
    v = check(entry(), {"": [("LICENSE", "Custom terms. All rights reserved.")]})
    assert v["status"] == "dropped" and "unrecognised" in v["reason"]


@pytest.mark.parametrize("ref", [None, "", "main", "abc123", "g" * 40])
def test_drops_unpinned_ref(ref):
    v = check(entry(ref=ref), {"": [("LICENSE", MIT)]})
    assert v["status"] == "dropped" and "pinned" in v["reason"]


def test_drops_when_declared_license_differs_from_detected():
    v = check(entry(license="Apache-2.0"), {"": [("LICENSE", MIT)]})
    assert v["status"] == "dropped" and "does not match" in v["reason"]


def test_drops_when_a_subpath_has_a_restrictive_license():
    v = check(entry(subpaths=["samples/x"]), {"": [("LICENSE", MIT)], "samples/x": [("LICENSE", GPL3)]})
    assert v["status"] == "dropped"


def test_drops_when_any_root_license_file_is_restrictive():
    v = check(entry(), {"": [("LICENSE", MIT), ("COPYING", GPL3)]})
    assert v["status"] == "dropped"


def test_unsupported_host_dropped():
    v = check(entry(url="https://gitlab.com/o/r"), {})
    assert v["status"] == "dropped" and "host" in v["reason"]


def test_no_repo_means_fixtures_only():
    v = g.check_entry({"id": "x", "repo": None}, POLICY)
    assert v["status"] == "no-repo"


def test_network_error_without_cache_fails_closed():
    def boom(*a, **k):
        raise g.NetworkError("down")
    v = g.check_entry(entry(), POLICY, fetcher=boom)
    assert v["status"] == "dropped" and "network error" in v["reason"]


def test_cached_license_text_used_offline_and_online():
    assert check(entry(), {"": [("LICENSE", MIT)]})["status"] == "allowed"   # populates cache
    v = g.check_entry(entry(), POLICY, offline=True)
    assert v["status"] == "allowed" and v["source"] == "cache"

    def must_not_be_called(*a, **k):
        raise AssertionError("network used although a cached result exists")
    v = g.check_entry(entry(), POLICY, fetcher=must_not_be_called)
    assert v["source"] == "cache"


def test_cache_is_reevaluated_against_current_policy():
    check(entry(), {"": [("LICENSE", MIT)]})                                  # cache MIT text
    strict = {"allowed_licenses": ["Apache-2.0"]}
    v = g.check_entry(entry(), strict, offline=True)
    assert v["status"] == "dropped" and "allowlist" in v["reason"]


def test_refresh_ignores_cache():
    check(entry(), {"": [("LICENSE", MIT)]})
    v = check(entry(), {"": [("LICENSE", GPL3)]}, refresh=True)               # license "changed"
    assert v["status"] == "dropped" and v["source"] == "network"


def test_cache_key_depends_on_subpaths():
    check(entry(subpaths=["a"]), {"": [("LICENSE", MIT)], "a": [("LICENSE", MIT)]})
    v = g.check_entry(entry(subpaths=["b"]), POLICY, offline=True)
    assert v["status"] == "dropped" and "unverifiable" in v["reason"]


def test_offline_without_cache_is_dropped():
    v = g.check_entry(entry(), POLICY, offline=True)
    assert v["status"] == "dropped" and "unverifiable" in v["reason"]


# ---- static sanity checks of the real corpora.json (no network) ----
def test_corpora_json_is_well_formed():
    cfg = g.load_config()
    ids = [t["id"] for t in cfg["technologies"]]
    assert len(ids) == len(set(ids))
    allowed = set(cfg["license_policy"]["allowed_licenses"])
    for t in cfg["technologies"]:
        r = t["repo"]
        if r is None:
            continue
        assert re.fullmatch(r"[0-9a-f]{40}", r["ref"]), f"{t['id']}: ref must be a pinned commit SHA"
        assert r["license"] in allowed, f"{t['id']}: declared license {r['license']} not in allowlist"
        assert g.parse_github(r["url"]), f"{t['id']}: only github.com URLs are supported"
        assert r["expected_min_files"], f"{t['id']}: expected_min_files missing"


# ---- live wiring test: runs the real gate through conftest (network unless --corpora-offline) ----
@pytest.mark.corpus
@pytest.mark.parametrize("tech", g.technology_ids())
def test_corpus_passed_license_gate(tech, corpus_verdict):
    assert corpus_verdict["status"] == "allowed"
    assert corpus_verdict["detected"]
