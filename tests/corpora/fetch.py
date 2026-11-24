"""Fetch license-approved open-source corpora at their pinned commit.

Only entries whose license-gate verdict is "allowed" can be fetched. The fetch is a partial,
shallow fetch of the pinned SHA followed by a checkout of only the files the technology needs
(subpaths + file types), so a 900 MB repository costs a few MB. Nothing from a corpus is ever
executed: git hooks are not copied by fetch, symlinks are checked out as plain files, and the
checkout is a plain file restore.

One work tree is shared per (repo, SHA); several technologies may add their files to it.
Override the cache location with the CORPORA_ROOT environment variable (useful for CI caching).
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import license_gate

REPOS_DIR_NAME = "repos"


class CorpusError(RuntimeError):
    pass


class LicenseError(CorpusError):
    pass


@dataclass
class Corpus:
    tech: str
    path: Path                      # work tree root (shared by all technologies using the repo)
    files: list[str] = field(default_factory=list)   # repo-relative paths selected for this technology
    counts: dict[str, int] = field(default_factory=dict)
    url: str = ""
    ref: str = ""

    def abs_files(self) -> list[Path]:
        return [self.path / f for f in self.files]


def corpora_root() -> Path:
    return Path(os.environ.get("CORPORA_ROOT") or license_gate.CACHE_DIR) / REPOS_DIR_NAME


def _git(dest: Path, *args: str, input: bytes | None = None, timeout: int = 900) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo")
    cmd = ["git", "-C", str(dest), "--literal-pathspecs", *args]
    p = subprocess.run(cmd, input=input, capture_output=True, timeout=timeout, env=env)
    if p.returncode != 0:
        raise CorpusError(f"git {' '.join(args[:2])} failed: {p.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return p


def select_files(all_paths: list[str], subpaths: list[str], file_types: list[str]) -> list[str]:
    """Paths inside any subpath (or anywhere if none) whose extension is in file_types (case-insensitive)."""
    exts = tuple(e.lower() for e in file_types)
    subs = tuple(s.strip("/") + "/" for s in subpaths)
    out = []
    for p in all_paths:
        if subs and not p.startswith(subs):
            continue
        if exts and not p.lower().endswith(exts):
            continue
        out.append(p)
    return sorted(out)


def count_by_ext(files: list[str], file_types: list[str]) -> dict[str, int]:
    return {e: sum(1 for f in files if f.lower().endswith(e.lower())) for e in file_types}


def check_counts(counts: dict[str, int], expected_min: dict[str, int], tech: str = "") -> None:
    short = {e: (counts.get(e, 0), n) for e, n in expected_min.items() if counts.get(e, 0) < n}
    if short:
        raise CorpusError(f"{tech}: fewer files than expected (found, expected at least): {short}")


def fetch_repo(url: str, sha: str, dest: Path, subpaths: list[str], file_types: list[str]) -> list[str]:
    """Idempotently materialise the selected files of `url` at `sha` under `dest`. Returns the selection."""
    dest.mkdir(parents=True, exist_ok=True)
    if not (dest / ".git").exists():
        _git(dest, "init", "-q")
        _git(dest, "config", "core.symlinks", "false")
        _git(dest, "config", "core.longpaths", "true")
        _git(dest, "config", "core.hooksPath", os.devnull)
        _git(dest, "remote", "add", "origin", url)
        _git(dest, "config", "remote.origin.promisor", "true")
        _git(dest, "config", "remote.origin.partialclonefilter", "blob:none")
    try:
        _git(dest, "cat-file", "-e", f"{sha}^{{commit}}")
    except CorpusError:
        _git(dest, "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", sha)
    listing = _git(dest, "ls-tree", "-r", "--name-only", "-z", sha).stdout.decode("utf-8", "replace")
    selected = select_files([p for p in listing.split("\0") if p], subpaths, file_types)
    missing = [p for p in selected if not (dest / p).is_file()]
    if missing:
        spec = "\0".join(missing).encode("utf-8") + b"\0"
        _git(dest, "restore", f"--source={sha}", "--worktree", "--pathspec-from-file=-", "--pathspec-file-nul", input=spec)
    (dest / ".corpus-ref").write_text(sha)
    return selected


def fetch_corpus(entry: dict, verdict: dict, root: Path | None = None) -> Corpus:
    """Fetch the corpus for one technology entry. Requires an 'allowed' license verdict for the same ref."""
    repo = entry.get("repo")
    if not repo:
        raise CorpusError(f"{entry['id']}: no open-source corpus (fixtures only)")
    if verdict.get("status") != "allowed":
        raise LicenseError(f"{entry['id']}: license gate verdict is '{verdict.get('status')}': {verdict.get('reason')}")
    if verdict.get("ref") != repo["ref"] or verdict.get("repo") != repo["url"]:
        raise LicenseError(f"{entry['id']}: verdict was issued for a different repo/ref than the entry")
    owner_repo = repo["url"].rstrip("/").split("github.com/")[-1].replace("/", "__")
    dest = (root or corpora_root()) / f"{owner_repo}__{repo['ref']}"
    selected = fetch_repo(repo["url"], repo["ref"], dest, repo.get("subpaths", []), entry["file_types"])
    counts = count_by_ext(selected, entry["file_types"])
    check_counts(counts, repo.get("expected_min_files", {}), entry["id"])
    return Corpus(entry["id"], dest, selected, counts, repo["url"], repo["ref"])


def fetch_technology(tech_id: str, config_path=None, offline: bool = False) -> Corpus:
    """Convenience: gate the license (cache-first), then fetch."""
    cfg = license_gate.load_config(config_path)
    entry = next(t for t in cfg["technologies"] if t["id"] == tech_id)
    verdict = license_gate.check_entry(entry, cfg.get("license_policy", {}), offline=offline)
    return fetch_corpus(entry, verdict)
