"""File classification: first-party / vendor / generated / demo (design doc sections 1.2 and 7, first-pass stage).

Misclassified vendor or generated code distorts both the graph and agent retrieval, so every file gets an origin and a reason.
Binary files (a NUL byte in the first 4 KB, unless the file is UTF-16 or UTF-32 text) are counted but get no node.
"""
from __future__ import annotations

import fnmatch
import os
import posixpath
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from pathlib import Path, PurePosixPath

import yaml

from . import ids
from .adapters.textfile import head_as_utf8
from .cache import HashCache
from .config import ClassifyCfg, RepoCfg

PRODUCER = "classifier@1.0"
SNIFF_BYTES = 4096


@dataclass(frozen=True)
class FileInfo:
    repo: str
    path: str            # repo-relative, forward slashes
    size: int
    sha256: str
    origin: str
    reason: str

    @property
    def ext(self) -> str:
        return PurePosixPath(self.path).suffix.lower()


@lru_cache(maxsize=1)
def default_rules() -> dict:
    return yaml.safe_load(resources.files("legacy_graph").joinpath("rules", "classify.yaml").read_text(encoding="utf-8"))


class Classifier:
    def __init__(self, cfg: ClassifyCfg | None = None, rules: dict | None = None):
        self.cfg = cfg or ClassifyCfg()
        self.r = rules or default_rules()
        self._vendor_dirs = {d.lower() for d in self.r["vendor"]["dir_names"]}
        self._vendor_globs = [g.lower() for g in self.r["vendor"]["name_globs"]]
        self._vendor_dir_globs = [g.lower() for g in self.r["vendor"].get("dir_globs", [])]
        self._vendor_markers = [m.lower() for m in self.r["vendor"].get("header_markers", [])]
        self._vendor_hdr_ext = {e.lower() for e in self.r["vendor"].get("header_extensions", [])}
        self._vendor_hdr_bytes = int(self.r["vendor"].get("header_bytes", 1024))
        self._gen_globs = [g.lower() for g in self.r["generated"]["name_globs"]]
        self._markers = [m.lower() for m in self.r["generated"]["header_markers"]]
        self._hdr_ext = {e.lower() for e in self.r["generated"]["header_extensions"]}
        self._hdr_bytes = int(self.r["generated"]["header_bytes"])
        self._demo_dirs = {d.lower() for d in self.r["demo"]["dir_names"]}

    @staticmethod
    def _match(name: str, globs: list[str]) -> str | None:
        return next((g for g in globs if fnmatch.fnmatchcase(name, g)), None)

    def classify(self, path: str, head: bytes = b"") -> tuple[str, str]:
        """Return (origin, reason) for a repo-relative forward-slash path and the first bytes of the file."""
        low = path.lower()
        name = low.rsplit("/", 1)[-1]
        dirs = low.split("/")[:-1]
        for rule in self.cfg.rules:
            if fnmatch.fnmatchcase(low, rule["path_glob"].lower()):
                return rule["origin"], rule.get("reason") or f"config rule {rule['path_glob']}"
        d = next((x for x in dirs if x in self._vendor_dirs), None)
        if d:
            return "vendor", f"directory '{d}'"
        for d in dirs:
            g = self._match(d, self._vendor_dir_globs)
            if g:
                return "vendor", f"directory '{d}' matches {g}"
        g = self._match(name, self._vendor_globs)
        if g:
            return "vendor", f"file name matches {g}"
        if head and os.path.splitext(name)[1] in self._vendor_hdr_ext:
            top = head[: self._vendor_hdr_bytes].decode("utf-8", "ignore").lstrip("\ufeff \t\r\n").lower()
            banner = ""
            if top.startswith("/*"):                                           # the banner is the comment that opens the file, not a mention further down
                banner = top[: top.find("*/") + 2] if "*/" in top else top
            elif top.startswith("//") and not top.startswith("///"):          # `// CodeMirror, copyright (c) by Marijn Haverbeke`: the run of `//` lines at the top
                run = []
                for ln in top.split("\n")[:8]:
                    if not ln.lstrip().startswith("//") or ln.lstrip().startswith("///"):
                        break
                    run.append(ln)
                banner = "\n".join(run)
            m = next((m for m in self._vendor_markers if m in banner), None) if banner else None
            if m:
                return "vendor", f"header names the library '{m.strip()}'"
        g = self._match(name, self._gen_globs)
        if g:
            return "generated", f"file name matches {g}"
        if head and os.path.splitext(name)[1] in self._hdr_ext:
            text = head[: self._hdr_bytes].decode("utf-8", "ignore").lower()
            m = next((m for m in self._markers if m in text), None)
            if m:
                return "generated", f"header contains '{m}'"
        d = next((x for x in dirs if x in self._demo_dirs), None)
        if d:
            return "demo", f"directory '{d}'"
        return "first-party", "default"


def walk_repo(root: Path, exclude: list[Path] | None = None, ignore_dirs: set[str] | None = None,
              ignore_globs: tuple[str, ...] = ()) -> Iterator[tuple[Path, str]]:
    """Yield (absolute path, repo-relative forward-slash path), sorted, skipping VCS dirs, excluded paths (the output
    directory) and ignore globs. Symlinks are not followed."""
    root = Path(root)
    skip = {Path(os.path.normpath(e)).resolve() for e in (exclude or [])}
    ignore_dirs = {d.lower() for d in (ignore_dirs or set())}
    globs = [g.lower() for g in ignore_globs]
    for cur, dirnames, filenames in os.walk(root, followlinks=False):
        curp = Path(cur)
        dirnames[:] = sorted(d for d in dirnames
                             if d.lower() not in ignore_dirs and (curp / d).resolve() not in skip)
        for fn in sorted(filenames):
            ap = curp / fn
            if ap.is_symlink():
                continue
            rel = ap.relative_to(root).as_posix()
            if any(fnmatch.fnmatchcase(rel.lower(), g) for g in globs):
                continue
            yield ap, rel


@dataclass
class ClassificationResult:
    files: list[FileInfo]
    binary_skipped: int
    unreadable: list[str]
    cache_hits: int = 0
    cache_misses: int = 0

    def summary(self) -> dict:
        by_origin = Counter(f.origin for f in self.files)
        by_ext: dict[str, Counter] = {}
        reasons: dict[str, Counter] = {}
        for f in self.files:
            by_ext.setdefault(f.ext or "(none)", Counter())[f.origin] += 1
            reasons.setdefault(f.origin, Counter())[f.reason] += 1
        top = sorted(by_ext.items(), key=lambda kv: -sum(kv[1].values()))[:25]
        return {
            "files": len(self.files),
            "binary_skipped": self.binary_skipped,
            "unreadable": len(self.unreadable),
            "by_origin": dict(sorted(by_origin.items())),
            "top_extensions": {e: dict(sorted(c.items())) for e, c in top},
            "reasons": {o: dict(c.most_common(10)) for o, c in sorted(reasons.items())},
        }


def classify_repo(repo: RepoCfg, cfg: ClassifyCfg | None = None, exclude: list[Path] | None = None,
                  cache: HashCache | None = None, classifier: Classifier | None = None) -> ClassificationResult:
    clf = classifier or Classifier(cfg)
    cache = cache or HashCache(None)
    h0, m0 = cache.hits, cache.misses
    files: list[FileInfo] = []
    binary, bad = 0, []
    rules = clf.r
    for ap, rel in walk_repo(repo.path, exclude, set(rules["ignore_dirs"]), (cfg.ignore_globs if cfg else ())):
        try:
            with open(ap, "rb") as f:
                head = f.read(SNIFF_BYTES)
            if b"\0" in head:
                as_utf8 = head_as_utf8(head)                 # UTF-16 and UTF-32 text is full of NUL bytes and is not binary
                if as_utf8 is None:
                    binary += 1
                    continue
                head = as_utf8
            digest = cache.sha256(f"{repo.name}/{rel}", ap)
            size = ap.stat().st_size
        except OSError as e:
            bad.append(f"{rel}: {e.strerror or e}")
            continue
        origin, reason = clf.classify(rel, head)
        files.append(FileInfo(repo.name, rel, size, digest, origin, reason))
    files = _demo_pages_of_vendor_scripts(files)
    return ClassificationResult(files, binary, bad, cache.hits - h0, cache.misses - m0)


def _demo_pages_of_vendor_scripts(files: list[FileInfo]) -> list[FileInfo]:
    """An `.html` page in a directory whose scripts are all vendor (and there is at least one) is the documentation or demo page of a vendored library
    (CodeMirror's `mode/<language>/index.html`): vendor too. Measured on Dnn.Platform: those pages were 66% of the web edges that survived the file rules."""
    scripts: dict[str, list[bool]] = {}
    for f in files:
        if f.ext == ".js":
            scripts.setdefault(posixpath.dirname(f.path), []).append(f.origin == "vendor")
    out = []
    for f in files:
        d = posixpath.dirname(f.path)
        if f.origin == "first-party" and f.ext in (".html", ".htm") and scripts.get(d) and all(scripts[d]):
            f = FileInfo(f.repo, f.path, f.size, f.sha256, "vendor", "page in a directory whose scripts are all vendor")
        out.append(f)
    return out


def to_records(repo: RepoCfg, result: ClassificationResult) -> tuple[list[dict], list[dict]]:
    """Repository node, one File node per file, and Repository -CONTAINS-> File structural edges."""
    rid = ids.repo_id(repo.name)
    nodes = [{"type": "node", "id": rid, "label": "Repository", "props": {"name": repo.name, "ref": repo.ref or ""},
              "origin": "first-party", "producer": PRODUCER}]
    edges = []
    for f in result.files:
        fid = ids.file_id(repo.name, f.path)
        nodes.append({"type": "node", "id": fid, "label": "File", "file": f"{repo.name}/{f.path}", "origin": f.origin,
                      "props": {"name": PurePosixPath(f.path).name, "path": f.path, "ext": f.ext, "size": f.size,
                                "sha256": f.sha256, "origin_reason": f.reason},
                      "producer": PRODUCER})
        edges.append({"type": "edge", "rel": "CONTAINS", "from": rid, "to": fid, "evidence_class": "structural",
                      "confidence": 1.0, "producer": PRODUCER})
    return nodes, edges
