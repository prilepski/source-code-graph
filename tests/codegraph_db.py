"""Build a codegraph-shaped SQLite database for tests (the columns the adapter reads, with codegraph 1.6.2's names)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE nodes (id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, qualified_name TEXT NOT NULL, file_path TEXT NOT NULL,
  language TEXT NOT NULL, start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, start_column INTEGER NOT NULL DEFAULT 0,
  end_column INTEGER NOT NULL DEFAULT 0, docstring TEXT, signature TEXT, visibility TEXT, is_exported INTEGER DEFAULT 0,
  is_async INTEGER DEFAULT 0, is_static INTEGER DEFAULT 0, is_abstract INTEGER DEFAULT 0, decorators TEXT, type_parameters TEXT,
  return_type TEXT, updated_at INTEGER NOT NULL DEFAULT 0);
CREATE TABLE edges (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, target TEXT NOT NULL, kind TEXT NOT NULL, metadata TEXT,
  line INTEGER, col INTEGER, provenance TEXT DEFAULT NULL);
CREATE TABLE files (path TEXT PRIMARY KEY, content_hash TEXT NOT NULL DEFAULT '', language TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,
  modified_at INTEGER NOT NULL DEFAULT 0, indexed_at INTEGER NOT NULL DEFAULT 0, node_count INTEGER DEFAULT 0, errors TEXT,
  generated INTEGER NOT NULL DEFAULT 0);
CREATE TABLE unresolved_refs (id INTEGER PRIMARY KEY AUTOINCREMENT, from_node_id TEXT NOT NULL, reference_name TEXT NOT NULL,
  reference_kind TEXT NOT NULL, line INTEGER NOT NULL, col INTEGER NOT NULL DEFAULT 0, candidates TEXT, file_path TEXT NOT NULL DEFAULT '',
  language TEXT NOT NULL DEFAULT 'unknown', status TEXT NOT NULL DEFAULT 'pending', name_tail TEXT NOT NULL DEFAULT '');
CREATE TABLE project_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL DEFAULT 0);
"""


class Db:
    """Collects nodes and edges, then writes the database. `n(...)` returns the node id so edges can refer to it."""

    def __init__(self):
        self.nodes: list[tuple] = []
        self.edges: list[tuple] = []
        self.files: dict[str, str] = {}
        self.unresolved: list[tuple] = []

    def n(self, nid: str, kind: str, qualified: str, path: str, line: int, lang: str = "csharp", name: str | None = None, **kw) -> str:
        name = name or qualified.split("::")[-1]
        self.files.setdefault(path, lang)
        self.nodes.append((nid, kind, name, qualified, path, lang, line, kw.get("end", line + 3), kw.get("visibility"), int(kw.get("static", 0)),
                           int(kw.get("abstract", 0)), int(kw.get("async_", 0)), kw.get("return_type")))
        return nid

    def e(self, src: str, dst: str, kind: str, line: int | None = None, conf: float | None = None, by: str | None = None,
          ref: str | None = None, synth: str | None = None, provenance: str | None = None) -> None:
        meta = {}
        if conf is not None:
            meta["confidence"] = conf
        if by:
            meta["resolvedBy"] = by
        if ref:
            meta["refName"] = ref
        if synth:
            meta["synthesizedBy"] = synth
        self.edges.append((src, dst, kind, json.dumps(meta) if meta else None, line, provenance))

    def u(self, frm: str, name: str, kind: str, line: int, path: str, lang: str = "csharp", status: str = "failed") -> None:
        self.unresolved.append((frm, name, kind, line, path, lang, status))

    def write(self, path: Path, version: str = "1.6.2") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        con = sqlite3.connect(path)
        con.executescript(SCHEMA)
        con.executemany("INSERT INTO nodes(id, kind, name, qualified_name, file_path, language, start_line, end_line, visibility, is_static, "
                        "is_abstract, is_async, return_type) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", self.nodes)
        con.executemany("INSERT INTO edges(source, target, kind, metadata, line, provenance) VALUES (?,?,?,?,?,?)", self.edges)
        con.executemany("INSERT INTO files(path, language) VALUES (?,?)", self.files.items())
        con.executemany("INSERT INTO unresolved_refs(from_node_id, reference_name, reference_kind, line, file_path, language, status) "
                        "VALUES (?,?,?,?,?,?,?)", self.unresolved)
        con.execute("INSERT INTO project_metadata(key, value) VALUES ('indexed_with_version', ?)", (version,))
        con.commit()
        con.close()
        return path
