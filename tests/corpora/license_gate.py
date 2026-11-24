"""License gate for open-source test corpora.

Runs before any test that needs a third-party corpus. For every corpus entry in
corpora.json it:

  1. requires a pinned 40-hex commit SHA (a moving branch could change license);
  2. downloads the repository's license file(s) at that SHA (and in each listed
     subpath), without cloning the repository;
  3. classifies the license text and compares it with the license declared in
     corpora.json and with the allowlist in the policy section;
  4. marks the corpus "allowed" or "dropped" (fail closed: anything unknown,
     missing, mismatched or unverifiable is dropped).

Only entries with status "allowed" may be fetched or used by tests. Corpora are
read-only test inputs: never copy their content into committed fixtures, reports
or this repository.

CLI:  python license_gate.py [--config corpora.json] [--offline] [--strict]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE_DIR = HERE / ".cache"
LICENSE_FILENAMES = [
    "LICENSE", "LICENSE.md", "LICENSE.txt", "LICENSE.rst", "LICENSE-MIT", "LICENSE-APACHE",
    "LICENCE", "LICENCE.md", "LICENCE.txt", "COPYING", "COPYING.txt", "COPYING.md",
    "License", "License.md", "License.txt", "license", "license.md", "license.txt",
    "LICENSE.TXT", "LICENSE.MD", "LICENCE.TXT", "COPYING.TXT", "UNLICENSE", "UNLICENSE.txt",
]
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DEFAULT_ALLOWED = ["MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "Unlicense", "CC0-1.0", "Zlib"]


class NetworkError(RuntimeError):
    pass


# --------------------------------------------------------------------------- classification
def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def classify(text: str) -> list[str]:
    """Return SPDX-like ids detected in a license text. Empty list means unknown."""
    t = _norm(text)
    head = t[:600]
    found: list[str] = []
    # GNU family: decide from the title (the earliest GNU license name near the top), because the
    # GPL text mentions the LGPL and vice versa.
    gnu = {"AGPL": "gnu affero general public license", "LGPL": "gnu lesser general public license",
           "LGPL ": "gnu library general public license", "GPL": "gnu general public license"}
    pos = {k.strip(): t.find(v) for k, v in gnu.items() if 0 <= t.find(v) < 1500}
    if pos:
        found.append(min(pos, key=pos.get))
    if "mozilla public license" in head or ("mozilla public license" in t and "version 2.0" in t):
        found.append("MPL")
    if "eclipse public license" in head:
        found.append("EPL")
    if "microsoft public license" in t or "ms-pl" in head:
        found.append("MS-PL")
    if "apache license" in t and "version 2.0" in t:
        found.append("Apache-2.0")
    if "permission is hereby granted, free of charge" in t and "without limitation the rights" in t:
        found.append("MIT")
    if "redistribution and use in source and binary forms" in t:
        if "all advertising materials mentioning" in t:
            found.append("BSD-4-Clause")
        elif "neither the name" in t or "the names of" in t or "may not be used to endorse" in t:
            found.append("BSD-3-Clause")
        else:
            found.append("BSD-2-Clause")
    if "permission to use, copy, modify, and/or distribute this software for any purpose with or without fee" in t:
        found.append("ISC")
    if "this is free and unencumbered software released into the public domain" in t:
        found.append("Unlicense")
    if "cc0 1.0 universal" in t or "creative commons zero" in t:
        found.append("CC0-1.0")
    if "altered source versions must be plainly marked" in t:
        found.append("Zlib")
    return found


# --------------------------------------------------------------------------- network helpers
def _http_get(url: str, timeout: int = 20) -> str | None:
    """GET a text URL. Returns None on 404, raises NetworkError on any other failure."""
    req = urllib.request.Request(url, headers={"User-Agent": "corpora-license-gate"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise NetworkError(f"HTTP {e.code} for {url}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise NetworkError(f"{type(e).__name__} for {url}: {e}") from e


def parse_github(url: str) -> tuple[str, str] | None:
    m = re.match(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url or "")
    return (m.group(1), m.group(2)) if m else None


def resolve_ref(url: str, ref: str = "HEAD") -> str:
    """Curation helper (not used by the gate): resolve a ref to a commit SHA with git ls-remote."""
    out = subprocess.run(["git", "ls-remote", url, ref], capture_output=True, text=True, timeout=60)
    line = out.stdout.strip().splitlines()[0] if out.stdout.strip() else ""
    if out.returncode != 0 or not line:
        raise NetworkError(f"git ls-remote failed for {url} {ref}: {out.stderr.strip()[:120]}")
    return line.split()[0]


def fetch_license_files(owner: str, repo: str, sha: str, subpath: str = "") -> list[dict]:
    """Download every license-like file at the given directory of the pinned commit."""
    base = f"https://raw.githubusercontent.com/{owner}/{repo}/{sha}/"
    prefix = (subpath.strip("/") + "/") if subpath else ""
    with ThreadPoolExecutor(max_workers=8) as pool:   # ~30 candidate names, mostly 404s
        bodies = list(pool.map(lambda n: _http_get(base + prefix + n), LICENSE_FILENAMES))
    return [{"path": prefix + name, "detected": classify(body), "head": _norm(body)[:140]}
            for name, body in zip(LICENSE_FILENAMES, bodies) if body is not None]


# --------------------------------------------------------------------------- verdicts
def _cache_path(owner: str, repo: str, sha: str, subpaths: list[str]) -> Path:
    # A commit SHA is immutable, so the license text found at (repo, sha, subpaths) never changes.
    # The policy is re-applied to the cached text on every run.
    key = hashlib.sha1("|".join(sorted(subpaths)).encode()).hexdigest()[:8]
    return CACHE_DIR / "licenses" / f"{owner}__{repo}__{sha}__{key}.json"


def check_entry(tech: dict, policy: dict, offline: bool = False, fetcher=fetch_license_files,
                refresh: bool = False) -> dict:
    """Return a verdict dict for one technology entry. Never raises; fails closed.

    Cache first (immutable per pinned SHA); network only on a cache miss or when refresh=True;
    offline=True never uses the network."""
    repo_cfg = tech.get("repo")
    verdict = {"tech": tech["id"], "repo": (repo_cfg or {}).get("url"), "ref": (repo_cfg or {}).get("ref"),
               "declared": (repo_cfg or {}).get("license"), "detected": [], "files": [],
               "status": "dropped", "reason": "", "source": "none"}

    def drop(reason: str) -> dict:
        verdict["reason"] = reason
        return verdict

    if not repo_cfg:
        verdict["status"] = "no-repo"
        verdict["reason"] = "fixtures only (no open-source corpus for this technology)"
        return verdict
    gh = parse_github(repo_cfg.get("url", ""))
    if not gh:
        return drop("unsupported host (only https://github.com/<owner>/<repo> is supported)")
    owner, repo = gh
    sha = repo_cfg.get("ref") or ""
    if not SHA_RE.match(sha):
        return drop("ref is not a pinned 40-hex commit SHA")
    allowed = set(policy.get("allowed_licenses", DEFAULT_ALLOWED))

    subpaths = list(repo_cfg.get("subpaths", []))
    cache = _cache_path(owner, repo, sha, subpaths)
    files: list[dict] | None = None
    if cache.exists() and not refresh:
        files = json.loads(cache.read_text())
        verdict["source"] = "cache"
    elif not offline:
        try:
            files = list(fetcher(owner, repo, sha))
            for sub in subpaths:
                files += fetcher(owner, repo, sha, sub)
            verdict["source"] = "network"
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(files, indent=1))
        except NetworkError as e:
            verdict["reason"] = f"network error: {e}"
    if files is None:
        return drop(verdict["reason"] or "offline and no cached license text (unverifiable)")

    verdict["files"] = files
    if not files:
        return drop("no license file found at the pinned commit (all rights reserved by default)")
    detected: list[str] = []
    for f in files:
        if not f["detected"]:
            return drop(f"unrecognised license text in {f['path']}: '{f['head']}'")
        detected += f["detected"]
    verdict["detected"] = sorted(set(detected))
    bad = [d for d in verdict["detected"] if d not in allowed]
    if bad:
        return drop(f"license not in allowlist: {', '.join(bad)}")
    declared = verdict["declared"]
    if declared and declared not in verdict["detected"]:
        return drop(f"declared license {declared} does not match detected {verdict['detected']}")
    verdict["status"] = "allowed"
    verdict["reason"] = "ok"
    return verdict


def load_config(path: Path | str | None = None) -> dict:
    return json.loads(Path(path or HERE / "corpora.json").read_text())


def technology_ids(config_path: Path | str | None = None) -> list[str]:
    return [t["id"] for t in load_config(config_path)["technologies"]]


def run_gate(config_path: Path | str | None = None, offline: bool = False, fetcher=fetch_license_files,
             refresh: bool = False) -> dict:
    cfg = load_config(config_path)
    policy = cfg.get("license_policy", {})
    results = {t["id"]: check_entry(t, policy, offline=offline, fetcher=fetcher, refresh=refresh)
               for t in cfg["technologies"]}
    CACHE_DIR.mkdir(exist_ok=True)
    (CACHE_DIR / "license-report.json").write_text(json.dumps(results, indent=1))
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default=None)
    ap.add_argument("--offline", action="store_true", help="use cached license text only (no network)")
    ap.add_argument("--refresh", action="store_true", help="ignore the cache and re-download license text")
    ap.add_argument("--strict", action="store_true", help="exit 1 if any corpus is dropped")
    args = ap.parse_args(argv)
    results = run_gate(args.config, offline=args.offline, refresh=args.refresh)
    dropped = 0
    for tid, v in results.items():
        mark = {"allowed": "ALLOW", "dropped": "DROP ", "no-repo": "NONE "}[v["status"]]
        det = ",".join(v["detected"]) or "-"
        print(f"{mark} {tid:22s} {det:14s} {v['repo'] or '-'}  [{v['source']}] {'' if v['status']=='allowed' else v['reason']}")
        dropped += v["status"] == "dropped"
    return 1 if (args.strict and dropped) else 0


if __name__ == "__main__":
    sys.exit(main())
