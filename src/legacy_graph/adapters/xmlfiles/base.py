"""Record builder shared by the xml adapter's parts."""
from __future__ import annotations

import posixpath
import re
from pathlib import Path

from ... import ids
from ..textfile import decode

PRODUCER = "xml@1.0"


class Builder:
    producer = PRODUCER                                 # subclasses (other adapters) name themselves here

    def __init__(self, repo: str, root: Path, paths: list[str], origins: dict[str, str], known_files: bool, producer: str | None = None):
        self.repo, self.root, self.origins = repo, root, origins
        if producer is not None:                        # other adapters (web, generators, pipeline) reuse this builder under their own name
            self.producer = producer
        self.known_files = known_files                  # origins came from the classifier: File nodes exist for exactly those paths
        self.paths = paths
        self.lower = {p.lower(): p for p in paths}
        self.nodes: dict[str, dict] = {}
        self.edges: dict[tuple, dict] = {}
        self.errors: list[dict] = []
        self.unresolved: list[dict] = []
        self.stats: dict[str, int] = {}

    def count(self, key: str, n: int = 1) -> None:
        self.stats[key] = self.stats.get(key, 0) + n

    def q(self, path: str) -> str:
        """Evidence paths are `<repo>/<path>`."""
        return f"{self.repo}/{path.replace(chr(92), '/')}"

    def node(self, nid: str, label: str, name: str, props: dict | None = None, file: str | None = None, line: int | None = None) -> bool:
        """False when the id was already taken (the first definition wins)."""
        if nid in self.nodes:
            return False
        rec = {"type": "node", "id": nid, "label": label, "props": {"name": name, **(props or {})}, "producer": self.producer}
        if file:
            rec["file"] = self.q(file)
            origin = self.origins.get(file)
            if origin and origin != "first-party":
                rec["origin"] = origin
        if line:
            rec["line"] = line
        self.nodes[nid] = rec
        return True

    def edge(self, rel: str, frm: str, to: str, evidence_class: str, confidence: float, file: str | None = None,
             line: int | None = None, snippet: str | None = None) -> None:
        key = (rel, frm, to)
        old = self.edges.get(key)
        if old is not None and old["confidence"] >= confidence:
            return
        ev = {}
        if file:
            ev["file"] = self.q(file)
        if line:
            ev["line"] = line
        if snippet:
            ev["snippet"] = snippet[:300]
        rec = {"type": "edge", "rel": rel, "from": frm, "to": to, "evidence_class": evidence_class, "confidence": confidence,
               "producer": self.producer}
        if ev:
            rec["evidence"] = ev
        self.edges[key] = rec

    def unres(self, frm: str, text: str, kind: str, file: str, line: int | None, **extra) -> None:
        rec = {"from": frm, "text": text, "kind": kind, "file": self.q(file), "producer": self.producer, **extra}
        if line:
            rec["line"] = line
        self.unresolved.append(rec)

    def error(self, path: str, message: str, line: int | None = None) -> None:
        rec = {"producer": self.producer, "file": self.q(path), "message": message}
        if line:
            rec["line"] = line
        self.errors.append(rec)

    def read(self, path: str) -> str | None:
        try:
            return decode((self.root / path).read_bytes())
        except OSError as e:
            self.error(path, f"cannot read: {e.strerror or e}")
            return None

    def contain(self, path: str, node_id: str) -> None:
        """File CONTAINS node, only for files the classifier made nodes of (an edge to a missing File would be dangling)."""
        if not self.known_files or path in self.origins:
            self.edge("CONTAINS", ids.file_id(self.repo, path), node_id, "structural", 1.0)

    def find(self, base_dir: str, ref: str) -> str | None:
        """A repository file named by a relative reference (case-insensitive, either slash), else None."""
        ref = ref.strip().replace("\\", "/")
        if not ref or "://" in ref or ref.startswith("/") or ":" in ref.split("/")[0]:
            return None
        joined = posixpath.normpath(posixpath.join(base_dir, ref)) if base_dir else posixpath.normpath(ref)
        if joined.startswith(".."):
            return None
        return self.lower.get(joined.lower())

    def find_suffix(self, ref: str) -> list[str]:
        """Repository files whose path ends with the reference (resources are named from an assembly or project root)."""
        ref = ref.strip().replace("\\", "/").lstrip("/").lower()
        ref = ref[2:] if ref.startswith("./") else ref
        if not ref:
            return []
        return sorted(p for low, p in self.lower.items() if low == ref or low.endswith("/" + ref))


def xml_bytes(text: str) -> bytes:
    """Decoded text back to UTF-8 bytes for the parser; an XML declaration naming another encoding is dropped (the text is already decoded)."""
    return re.sub(r'^(\s*<\?xml[^>]*?)\s+encoding\s*=\s*(?:"[^"]*"|\'[^\']*\')', r"\1", text.lstrip("\ufeff"), count=1).encode("utf-8")
