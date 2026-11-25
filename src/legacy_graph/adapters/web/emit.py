"""Turning a reference found in a page or a style sheet into an edge, an `unresolved` row or a count.

Every reference ends up in exactly one place: an edge (it resolved to one repository file), the external-host counts (an http(s) URL), an
`unresolved` row (`missing_file`, `unexpanded_variable`, `reference_ambiguous`) or an ignored count. Nothing is guessed.
"""
from __future__ import annotations

import posixpath
from collections import Counter

from ... import ids
from ..refs import Resolution, Resolver
from ..xmlfiles.base import Builder

SCRIPT_EXTS = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}        # `.vbs` belongs to the classic ASP adapter
MAX_SNIPPET = 200


class Emitter:
    def __init__(self, b: Builder, rs: Resolver):
        self.b, self.rs = b, rs
        self.hosts: Counter = Counter()
        self.missing_samples: list[str] = []

    def target_id(self, path: str) -> str:
        """The node a reference to `path` points at: a ScriptFile for JavaScript, otherwise the file's own File node."""
        if posixpath.splitext(path)[1].lower() in SCRIPT_EXTS:
            nid = ids.script_id(self.b.repo, path)
            if self.b.node(nid, "ScriptFile", posixpath.basename(path), {"path": path, "kind": "javascript"}, file=path, line=1):
                self.b.contain(path, nid)
            return nid
        return ids.file_id(self.b.repo, path)

    def ref(self, src: str, lines: list[str], ref: str, line: int, rel: str, kind: str, evidence_class: str = "parser", cap: float = 1.0,
            listed: bool = True, base_dir: str | None = None, roots: bool = True, resolution: Resolution | None = None) -> Resolution:
        """Resolve `ref` found at `line` of `src` and record the outcome. `kind` names the counter (script, stylesheet, include, link, ...)."""
        b = self.b
        r = resolution or self.rs.resolve(src, ref, base_dir, roots)
        b.count(f"refs_{kind}")
        if r.status == "found":
            if r.path == src:
                return r
            snippet = lines[line - 1].strip()[:MAX_SNIPPET] if 0 < line <= len(lines) else ref
            b.edge(rel, ids.file_id(b.repo, src), self.target_id(r.path), evidence_class, round(min(r.confidence, cap), 3), src, line, snippet)
            b.count(f"refs_{kind}_resolved")
            b.count("refs_resolved")
        elif r.status == "external":
            b.count(f"refs_{kind}_external")
            b.count("refs_external")
            self.hosts[r.host or "?"] += 1
        elif r.status == "ignored":
            b.count("refs_ignored")
        else:
            reason = {"dynamic": "unexpanded_variable", "missing": "missing_file", "ambiguous": "reference_ambiguous"}[r.status]
            b.count(f"refs_{r.status}")
            if r.status == "missing" and len(self.missing_samples) < 20:
                self.missing_samples.append(f"{src}:{line} {ref}")
            if listed:
                b.unres(ids.file_id(b.repo, src), ref, reason, src, line)
        return r
