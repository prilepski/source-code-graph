"""Verification gates (design doc section 10): run after the database is built; any problem fails the build."""
from __future__ import annotations

from pathlib import Path

from . import APPLICATION_ID, SCHEMA_VERSION
from .loader import LoadStats, content_hash, open_readonly


def verify_database(path: Path, expected: LoadStats) -> list[str]:
    """Return a list of problems (empty = all gates passed)."""
    problems: list[str] = []
    con = open_readonly(path)                       # also checks application_id and schema version
    try:
        r = con.execute("PRAGMA integrity_check").fetchall()
        if r != [("ok",)]:
            problems.append(f"integrity_check: {r[:3]}")
        fk = con.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            problems.append(f"foreign_key_check: {len(fk)} violation(s), first {fk[0]}")
        for table, want in (("nodes", expected.nodes), ("edges", expected.edges), ("files", expected.files),
                            ("unresolved", expected.unresolved), ("errors", expected.errors)):
            got = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if got != want:
                problems.append(f"{table}: {got} rows in the database, {want} assembled")
        if con.execute("SELECT COUNT(*) FROM nodes_fts").fetchone()[0] != expected.nodes:
            problems.append("nodes_fts does not index every node")
        stored = dict(con.execute("SELECT key, value FROM meta").fetchall())
        actual = content_hash(con)
        if stored.get("content_hash") != actual or expected.content_hash != actual:
            problems.append("content hash does not match the stored value (the file changed after loading)")
        if con.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID or con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            problems.append("application_id or user_version is wrong")
    finally:
        con.close()
    return problems
