"""`legacy-graph status --out DIR`: what is in a built output directory, read-only (design doc Phase 10, scheduled rebuilds).

It reads `manifest.json` and opens the database read-only to check that the two belong together (content hash, node and edge counts). It never
writes a file and never takes a lock a build would wait for (the database is opened and closed at once). A scheduled job compares `content_hash`
before and after a rebuild: it is a hash over the sorted rows of every data table, so it changes when the graph changes and not when only the
build time or the tool version string changes.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path, PurePosixPath

from .loader import LoadError, open_readonly

REQUIRED_COUNTS = ("nodes", "edges", "files", "unresolved", "parse_errors", "rejected")


class StatusError(RuntimeError):
    """The output directory has no usable build: missing, unreadable or inconsistent."""


def read_status(out_dir: Path | str) -> dict:
    root = Path(out_dir)
    if not root.is_dir():
        raise StatusError(f"no output directory at {root}")
    mpath = root / "manifest.json"
    if not mpath.is_file():
        raise StatusError(f"no manifest.json in {root}: nothing has been built here (run `legacy-graph build`)")
    try:
        m = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise StatusError(f"{mpath} is not readable JSON: {e}") from None
    try:
        counts = {k: int(m["counts"][k]) for k in REQUIRED_COUNTS}
        info = {"manifest_version": m["manifest_version"], "tool_version": m["tool"]["version"], "schema_version": m["schema_version"],
                "built_at": m["built_at"], "content_hash": m["db"]["content_hash"], "db_path": m["db"]["path"], "db_size_bytes": m["db"]["size_bytes"]}
        repos = [{"name": r["name"], "ref": r.get("ref"), "commit": r.get("commit")} for r in m["repositories"]]
    except (KeyError, TypeError, ValueError, AttributeError):
        raise StatusError(f"{mpath} is not a manifest written by legacy-graph (a required field is missing); rebuild") from None
    rel = PurePosixPath(str(info["db_path"]))
    if rel.is_absolute() or ".." in rel.parts:
        raise StatusError(f"{mpath} names a database outside the output directory ({info['db_path']!r}); refusing to open it")
    db = root.joinpath(*rel.parts)
    if not db.is_file():
        raise StatusError(f"the manifest names {info['db_path']} but that file is missing: the output directory is incomplete; rebuild")
    try:
        con = open_readonly(db)                                    # application_id and schema version
        try:
            stored = con.execute("SELECT value FROM meta WHERE key='content_hash'").fetchone()
            nodes = con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            edges = con.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        finally:
            con.close()
    except (LoadError, sqlite3.DatabaseError) as e:
        raise StatusError(f"{db} cannot be read as a legacy-graph database: {e}") from None
    if stored is None or stored[0] != info["content_hash"]:
        raise StatusError("the database and manifest.json do not belong together (different content hash): one of the files was replaced; rebuild")
    if (nodes, edges) != (counts["nodes"], counts["edges"]):
        raise StatusError(f"the database holds {nodes:,} nodes and {edges:,} edges but the manifest says {counts['nodes']:,} and {counts['edges']:,}; rebuild")
    return {"status": "ok", "output_dir": str(root.resolve()), **info, "counts": counts, "repositories": repos, "llm": m.get("llm")}


def render(st: dict) -> str:
    c = st["counts"]
    lines = [f"output: {st['output_dir']}", "status: ok", f"built_at: {st['built_at']}", f"tool_version: {st['tool_version']}",
             f"schema_version: {st['schema_version']}", f"nodes: {c['nodes']}", f"edges: {c['edges']}", f"files: {c['files']}",
             f"unresolved: {c['unresolved']}", f"parse_errors: {c['parse_errors']}", f"rejected: {c['rejected']}",
             f"database: {st['db_path']} ({st['db_size_bytes']} bytes)", f"content_hash: {st['content_hash']}"]
    for r in st["repositories"]:
        lines.append(f"repository {r['name']}: ref {r['ref'] or '-'}, commit {r['commit'] or '-'}")
    return "\n".join(lines)
