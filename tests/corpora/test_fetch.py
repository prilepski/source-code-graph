"""Tests for the corpus fetcher. Offline: a local git repository stands in for the remote."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

import fetch as f
import license_gate as g


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


@pytest.fixture
def origin(tmp_path):
    """A local repo with a few files; configured to allow partial fetch by SHA."""
    r = tmp_path / "origin"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "uploadpack.allowFilter", "true")
    git(r, "config", "uploadpack.allowAnySHA1InWant", "true")
    files = {"db/a.sql": "select 1", "db/b.SQL": "select 2", "db/sub/c.sql": "select 3", "web/x.cs": "class X {}",
             "web/y.txt": "no", "LICENSE": "MIT"}
    for p, c in files.items():
        (r / p).parent.mkdir(parents=True, exist_ok=True)
        (r / p).write_text(c)
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    return r.as_uri(), git(r, "rev-parse", "HEAD")


def test_select_files_by_subpath_and_extension():
    paths = ["db/a.sql", "db/b.SQL", "db/sub/c.sql", "web/x.cs", "dbx/z.sql", "web/y.txt"]
    assert f.select_files(paths, ["db"], [".sql"]) == ["db/a.sql", "db/b.SQL", "db/sub/c.sql"]   # not dbx/, case-insens.
    assert f.select_files(paths, [], [".cs", ".txt"]) == ["web/x.cs", "web/y.txt"]
    assert f.select_files(paths, ["db/sub/"], []) == ["db/sub/c.sql"]


def test_check_counts():
    f.check_counts({".sql": 3}, {".sql": 3})
    with pytest.raises(f.CorpusError, match="fewer files"):
        f.check_counts({".sql": 2}, {".sql": 3}, "t")


def test_fetch_repo_materialises_only_selected_files(origin, tmp_path):
    url, sha = origin
    dest = tmp_path / "work"
    sel = f.fetch_repo(url, sha, dest, ["db"], [".sql"])
    assert sel == ["db/a.sql", "db/b.SQL", "db/sub/c.sql"]
    assert (dest / "db/a.sql").read_text() == "select 1"
    assert not (dest / "web/x.cs").exists() and not (dest / "LICENSE").exists()
    assert (dest / ".corpus-ref").read_text() == sha


def test_fetch_repo_is_idempotent_and_additive(origin, tmp_path):
    url, sha = origin
    dest = tmp_path / "work"
    f.fetch_repo(url, sha, dest, ["db"], [".sql"])
    (dest / "db/a.sql").write_text("local edit")           # existing files are not overwritten on re-fetch
    f.fetch_repo(url, sha, dest, ["db"], [".sql"])
    assert (dest / "db/a.sql").read_text() == "local edit"
    f.fetch_repo(url, sha, dest, ["web"], [".cs"])         # second technology adds its files to the shared tree
    assert (dest / "web/x.cs").exists() and (dest / "db/sub/c.sql").exists()


def test_fetch_repo_unknown_sha_fails(origin, tmp_path):
    url, _ = origin
    with pytest.raises(f.CorpusError):
        f.fetch_repo(url, "0" * 40, tmp_path / "work", [], [".sql"])


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges on Windows")
def test_symlinks_are_not_followed(tmp_path):
    r = tmp_path / "o"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "uploadpack.allowFilter", "true")
    git(r, "config", "uploadpack.allowAnySHA1InWant", "true")
    secret = tmp_path / "secret.sql"
    secret.write_text("TOP SECRET")
    (r / "link.sql").symlink_to(secret)
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "x")
    dest = tmp_path / "work"
    f.fetch_repo(r.as_uri(), git(r, "rev-parse", "HEAD"), dest, [], [".sql"])
    link = dest / "link.sql"
    assert not link.is_symlink()
    assert link.read_text() != "TOP SECRET"                 # a plain file holding the link target path


def entry_for(url, sha, **over):
    repo = {"url": url, "ref": sha, "license": "MIT", "subpaths": ["db"], "expected_min_files": {".sql": 3}}
    repo.update(over)
    return {"id": "t", "file_types": [".sql"], "repo": repo}


def allowed(url, sha):
    return {"status": "allowed", "repo": url, "ref": sha, "reason": "ok"}


def test_fetch_corpus_happy_path(origin, tmp_path):
    url, sha = origin
    c = f.fetch_corpus(entry_for(url, sha), allowed(url, sha), root=tmp_path / "repos")
    assert c.counts == {".sql": 3} and len(c.files) == 3
    assert all(p.is_file() for p in c.abs_files())


def test_fetch_corpus_refuses_dropped_license(origin, tmp_path):
    url, sha = origin
    v = {"status": "dropped", "repo": url, "ref": sha, "reason": "license not in allowlist: GPL"}
    with pytest.raises(f.LicenseError, match="dropped"):
        f.fetch_corpus(entry_for(url, sha), v, root=tmp_path / "repos")
    assert not (tmp_path / "repos").exists()                 # nothing was downloaded


def test_fetch_corpus_refuses_verdict_for_other_ref(origin, tmp_path):
    url, sha = origin
    v = allowed(url, "f" * 40)
    with pytest.raises(f.LicenseError, match="different repo/ref"):
        f.fetch_corpus(entry_for(url, sha), v, root=tmp_path / "repos")


def test_fetch_corpus_fails_when_too_few_files(origin, tmp_path):
    url, sha = origin
    with pytest.raises(f.CorpusError, match="fewer files"):
        f.fetch_corpus(entry_for(url, sha, expected_min_files={".sql": 10}), allowed(url, sha), root=tmp_path / "repos")


def test_fetch_corpus_without_repo_is_an_error():
    with pytest.raises(f.CorpusError, match="fixtures only"):
        f.fetch_corpus({"id": "x", "file_types": [], "repo": None}, {"status": "no-repo"})


# ---- live: small real corpora, gated by the real license gate (network unless cached) ----
@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["codegen_t4", "xslt"])
def test_live_fetch_of_small_corpora(tech, corpus_verdict):
    c = f.fetch_technology(tech)
    assert c.files and all(p.is_file() for p in c.abs_files())
    assert sum(c.counts.values()) >= 1


@pytest.mark.parametrize("url", [
    "file:///C:/Users/runner/AppData/Local/Temp/pytest-0/origin",
    "https://example.com/some/very/long/path/" + "x" * 200,
])
def test_directory_names_are_safe_on_every_filesystem(url):
    name = f._safe_name(url)
    assert len(name) <= 60 and all(c.isalnum() or c in "._-" for c in name)
    assert f._safe_name(url) == name                                  # stable
    assert f._safe_name(url + "/other") != name                       # distinct URLs do not collide


def test_github_urls_keep_their_readable_names():
    assert f._safe_name("https://github.com/microsoft/sql-server-samples") == "microsoft__sql-server-samples"
