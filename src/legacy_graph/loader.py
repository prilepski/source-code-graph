"""Build the SQLite database from assembled records (design doc sections 4.3 and 6.3).

* Integer surrogate keys; the canonical ID lives in `nodes.key` (Phase 0 spike: text keys made the database 6.8x larger).
* Small integer lookup tables for labels, relationship types, evidence classes, origins, producers, repos, solutions, models.
* Rows are inserted in sorted order, so identical input gives an identical logical database and content hash.
* Built in a temporary file and moved into place atomically; the old database is replaced only by a complete new one.
* Opened read-only by consumers; only this module writes.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import APPLICATION_ID, SCHEMA_VERSION, __version__
from .assemble import Assembled
from .schema_def import Schema

LOOKUPS = ("labels", "rel_types", "evidence_classes", "origins", "producers", "repos", "solutions", "models")
HASHED_TABLES = (*LOOKUPS, "files", "nodes", "edges", "unresolved", "errors")

DDL = """
CREATE TABLE labels(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE rel_types(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE evidence_classes(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE origins(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE producers(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE repos(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE solutions(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE models(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);

CREATE TABLE files(
  id INTEGER PRIMARY KEY, repo_id INTEGER REFERENCES repos(id), path TEXT NOT NULL UNIQUE,   -- '<repo>/<repo-relative path>'
  origin_id INTEGER REFERENCES origins(id), size INTEGER, sha256 TEXT, ext TEXT);

CREATE TABLE nodes(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE,                                          -- key = canonical ID
  label_id INTEGER NOT NULL REFERENCES labels(id), name TEXT NOT NULL,
  repo_id INTEGER REFERENCES repos(id), solution_id INTEGER REFERENCES solutions(id),
  file_id INTEGER REFERENCES files(id), line INTEGER,
  origin_id INTEGER NOT NULL REFERENCES origins(id), producer_id INTEGER NOT NULL REFERENCES producers(id),
  props TEXT NOT NULL);                                                                      -- JSON, without 'name'

CREATE TABLE edges(
  src INTEGER NOT NULL REFERENCES nodes(id), dst INTEGER NOT NULL REFERENCES nodes(id),
  rel_id INTEGER NOT NULL REFERENCES rel_types(id), evidence_class_id INTEGER NOT NULL REFERENCES evidence_classes(id),
  confidence REAL NOT NULL, file_id INTEGER REFERENCES files(id), line INTEGER, snippet TEXT,
  producer_id INTEGER NOT NULL REFERENCES producers(id), model_id INTEGER REFERENCES models(id), prompt_version TEXT);

CREATE TABLE unresolved(
  id INTEGER PRIMARY KEY, src INTEGER REFERENCES nodes(id), ref_text TEXT, kind TEXT,
  file_id INTEGER REFERENCES files(id), line INTEGER, producer_id INTEGER REFERENCES producers(id));

CREATE TABLE errors(
  id INTEGER PRIMARY KEY, file_id INTEGER REFERENCES files(id), line INTEGER, message TEXT,
  producer_id INTEGER REFERENCES producers(id));

CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

INDEXES = """
CREATE INDEX ix_edges_src ON edges(src, rel_id);
CREATE INDEX ix_edges_dst ON edges(dst, rel_id);
CREATE INDEX ix_nodes_label ON nodes(label_id);
CREATE INDEX ix_nodes_repo_solution ON nodes(repo_id, solution_id);
"""

VIEWS = """
CREATE VIEW v_nodes AS
  SELECT n.id, n.key, l.name AS label, n.name, r.name AS repo, s.name AS solution, f.path AS file, n.line,
         o.name AS origin, p.name AS producer, n.props
  FROM nodes n JOIN labels l ON l.id = n.label_id JOIN origins o ON o.id = n.origin_id JOIN producers p ON p.id = n.producer_id
  LEFT JOIN repos r ON r.id = n.repo_id LEFT JOIN solutions s ON s.id = n.solution_id LEFT JOIN files f ON f.id = n.file_id;

CREATE VIEW v_edges_named AS
  SELECT a.key AS src_key, a.name AS src_name, t.name AS rel, b.key AS dst_key, b.name AS dst_name,
         c.name AS evidence_class, e.confidence, f.path AS file, e.line, e.snippet, p.name AS producer,
         m.name AS model, e.prompt_version
  FROM edges e JOIN nodes a ON a.id = e.src JOIN nodes b ON b.id = e.dst JOIN rel_types t ON t.id = e.rel_id
  JOIN evidence_classes c ON c.id = e.evidence_class_id JOIN producers p ON p.id = e.producer_id
  LEFT JOIN files f ON f.id = e.file_id LEFT JOIN models m ON m.id = e.model_id;
"""


class LoadError(RuntimeError):
    pass


@dataclass
class LoadStats:
    nodes: int
    edges: int
    files: int
    unresolved: int
    errors: int
    content_hash: str
    size_bytes: int


def check_fts5() -> None:
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
    except sqlite3.OperationalError as e:
        raise LoadError(f"this Python's SQLite ({sqlite3.sqlite_version}) was built without FTS5, which legacy-graph needs: {e}") from e
    finally:
        con.close()


def content_hash(con: sqlite3.Connection) -> str:
    """SHA-256 over every data table in a fixed order. Excludes `meta` (timestamps, tool versions)."""
    h = hashlib.sha256()
    for t in HASHED_TABLES:
        h.update(f"[{t}]\n".encode())
        for row in con.execute(f"SELECT * FROM {t} ORDER BY rowid"):
            h.update(json.dumps(row, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
            h.update(b"\n")
    return h.hexdigest()


def _lookup(con: sqlite3.Connection, table: str, names) -> dict[str, int]:
    ordered = sorted({n for n in names if n})
    con.executemany(f"INSERT INTO {table}(id, name) VALUES (?, ?)", list(enumerate(ordered, 1)))
    return {n: i for i, n in enumerate(ordered, 1)}


def _split_file(path: str | None) -> tuple[str, str] | None:
    return tuple(path.split("/", 1)) if path and "/" in path else None            # (repo, relative path)


def build_database(path: Path, data: Assembled, schema: Schema, repos: list[str], meta: dict | None = None) -> LoadStats:
    check_fts5()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    for stale in (tmp, tmp.with_name(tmp.name + "-journal")):
        if stale.exists():
            stale.unlink()
    con = sqlite3.connect(tmp)
    try:
        con.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY; PRAGMA foreign_keys=OFF;")
        con.executescript(DDL)

        # ---- lookup tables (ids assigned in sorted order: deterministic)
        label_ids = _lookup(con, "labels", schema.labels)
        rel_ids = _lookup(con, "rel_types", schema.rels)
        ev_ids = _lookup(con, "evidence_classes", schema.evidence_classes)
        origin_ids = _lookup(con, "origins", schema.origins)
        producers = {n["producer"] for n in data.nodes} | {e["producer"] for e in data.edges}
        producers |= {str(r.get("producer")) for r in data.errors + data.unresolved if r.get("producer")}
        prod_ids = _lookup(con, "producers", producers)
        repo_ids = _lookup(con, "repos", repos)
        sol_ids = _lookup(con, "solutions", {n["props"].get("solution") for n in data.nodes if isinstance(n["props"].get("solution"), str)})
        model_ids = _lookup(con, "models", {e["model"] for e in data.edges})

        # ---- files: File nodes give details; any other referenced path gets a bare row
        paths: dict[str, dict] = {}
        for n in data.nodes:
            if n["label"] == "File" and _split_file(n.get("file")):
                p = n["props"]
                paths[n["file"]] = {"size": p.get("size"), "sha256": p.get("sha256"), "ext": p.get("ext"), "origin": n["origin"]}
        referenced = [n.get("file") for n in data.nodes] + [e.get("file") for e in data.edges]
        referenced += [r.get("file") for r in data.errors + data.unresolved]
        for f in referenced:
            if isinstance(f, str) and _split_file(f):
                paths.setdefault(f, {})
        file_ids: dict[str, int] = {}
        rows = []
        for i, f in enumerate(sorted(paths), 1):
            file_ids[f] = i
            d = paths[f]
            rows.append((i, repo_ids.get(f.split("/", 1)[0]), f, origin_ids.get(d.get("origin")), d.get("size"), d.get("sha256"), d.get("ext")))
        con.executemany("INSERT INTO files VALUES (?,?,?,?,?,?,?)", rows)

        # ---- nodes (sorted by canonical key; surrogate id = position)
        node_ids: dict[str, int] = {}
        rows = []
        for i, n in enumerate(data.nodes, 1):
            node_ids[n["id"]] = i
            props = {k: v for k, v in n["props"].items() if k != "name"}
            sol = props.get("solution")
            repo = n["file"].split("/", 1)[0] if _split_file(n.get("file")) else props.get("repo")
            if n["label"] == "Repository":
                repo = n["props"]["name"]
            rows.append((i, n["id"], label_ids[n["label"]], n["props"]["name"], repo_ids.get(repo),
                         sol_ids.get(sol) if isinstance(sol, str) else None, file_ids.get(n.get("file")), n.get("line"),
                         origin_ids[n["origin"]], prod_ids[n["producer"]], json.dumps(props, sort_keys=True, ensure_ascii=False)))
        con.executemany("INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)

        # ---- edges (already sorted)
        con.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            (node_ids[e["from"]], node_ids[e["to"]], rel_ids[e["rel"]], ev_ids[e["evidence_class"]], e["confidence"],
             file_ids.get(e["file"]), e["line"], e["snippet"], prod_ids[e["producer"]], model_ids.get(e["model"]),
             e["prompt_version"]) for e in data.edges))

        con.executemany("INSERT INTO unresolved(src, ref_text, kind, file_id, line, producer_id) VALUES (?,?,?,?,?,?)", (
            (node_ids.get(r.get("from")), r.get("text"), r.get("kind"), file_ids.get(r.get("file")), r.get("line"),
             prod_ids.get(str(r.get("producer")))) for r in data.unresolved))
        con.executemany("INSERT INTO errors(file_id, line, message, producer_id) VALUES (?,?,?,?)", (
            (file_ids.get(r.get("file")), r.get("line"), r.get("message"), prod_ids.get(str(r.get("producer")))) for r in data.errors))

        con.executescript(INDEXES + VIEWS)
        con.executescript("""
            CREATE VIRTUAL TABLE nodes_fts USING fts5(name, key, content='nodes', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
            INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild');""")

        digest = content_hash(con)
        info = {"schema_version": str(SCHEMA_VERSION), "tool_version": __version__, "content_hash": digest,
                "nodes": str(len(data.nodes)), "edges": str(len(data.edges)), "repos": json.dumps(repos)}
        info.update({k: str(v) for k, v in (meta or {}).items()})
        con.executemany("INSERT INTO meta VALUES (?,?)", sorted(info.items()))
        con.execute(f"PRAGMA application_id={APPLICATION_ID}")
        con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        con.commit()
    except Exception:
        con.close()
        if tmp.exists():
            tmp.unlink()
        raise
    con.close()
    os.replace(tmp, path)
    return LoadStats(len(data.nodes), len(data.edges), len(file_ids), len(data.unresolved), len(data.errors), digest, path.stat().st_size)


def open_readonly(path: Path) -> sqlite3.Connection:
    """Open a built database read-only, refusing files that are not ours or have an unsupported schema version."""
    uri = path.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    app, ver = con.execute("PRAGMA application_id").fetchone()[0], con.execute("PRAGMA user_version").fetchone()[0]
    if app != APPLICATION_ID:
        con.close()
        raise LoadError(f"{path} is not a legacy-graph database (application_id {app:#x})")
    if ver != SCHEMA_VERSION:
        con.close()
        raise LoadError(f"{path} has schema version {ver}; this tool supports version {SCHEMA_VERSION}")
    return con
