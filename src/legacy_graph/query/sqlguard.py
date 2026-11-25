"""`read_sql`: the guarded escape hatch (design doc 9.3).

Defences, each independent of the others: a read-only connection (`mode=ro`, `query_only`), a SQLite authorizer that allows only SELECT
(reads of tables, built-in functions, recursive CTEs; no PRAGMA, ATTACH, DDL, DML), a single statement, a row limit, and a time limit
enforced by SQLite's progress handler.
"""
from __future__ import annotations

import sqlite3
import time

from .errors import QueryError

DEFAULT_ROWS, MAX_ROWS = 200, 2000
DEFAULT_TIMEOUT_MS, MAX_TIMEOUT_MS = 5000, 30000
# Authorizer action codes. Python 3.10 does not export all of them as module constants (3.11 added them), so fall back to SQLite's fixed values.
_SELECT, _READ, _FUNCTION, _RECURSIVE, _PRAGMA = (getattr(sqlite3, n, v) for n, v in (
    ("SQLITE_SELECT", 21), ("SQLITE_READ", 20), ("SQLITE_FUNCTION", 31), ("SQLITE_RECURSIVE", 33), ("SQLITE_PRAGMA", 19)))
# BEGIN/SAVEPOINT bookkeeping that a virtual table may issue on some builds while it reads; a user statement cannot start one (it must be a single SELECT/WITH).
_TRANSACTION, _SAVEPOINT = getattr(sqlite3, "SQLITE_TRANSACTION", 22), getattr(sqlite3, "SQLITE_SAVEPOINT", 32)
_ALLOWED = {_SELECT, _READ, _FUNCTION, _RECURSIVE, _TRANSACTION, _SAVEPOINT}
# Functions that would reach outside the database even though they are built in or loadable.
_DENIED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"}


def _authorizer(action, arg1, arg2, dbname, source):
    if action == _PRAGMA:                # FTS5 reads `data_version` while it runs a MATCH; nothing else
        return sqlite3.SQLITE_OK if arg1 == "data_version" and arg2 is None else sqlite3.SQLITE_DENY
    if action == _FUNCTION:
        return sqlite3.SQLITE_DENY if (arg2 or "").lower() in _DENIED_FUNCTIONS else sqlite3.SQLITE_OK
    return sqlite3.SQLITE_OK if action in _ALLOWED else sqlite3.SQLITE_DENY


def _connect_virtual_tables(con: sqlite3.Connection) -> None:
    """Open every virtual table (the FTS5 index) BEFORE the authorizer is installed. Some SQLite builds (the ones bundled with older Python
    releases) run statements of their own while a virtual table is first connected, and those would be refused by the authorizer ("vtable
    constructor failed"). Our own fixed statement runs here, unrestricted but harmless (it reads nothing); the table then stays connected for the
    life of the connection, so the guard itself is not loosened."""
    try:
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND sql LIKE 'CREATE VIRTUAL TABLE%'")]
        for n in names:
            con.execute(f'SELECT 1 FROM "{n.replace(chr(34), chr(34) * 2)}" LIMIT 0').fetchall()
    except sqlite3.Error:
        pass                                   # the user's query will report the real problem


def run_select(con: sqlite3.Connection, sql: str, params: list | None, limit: int, timeout_ms: int) -> dict:
    if not isinstance(sql, str) or not sql.strip():
        raise QueryError("sql must be a non-empty SELECT statement")
    if params is not None and not isinstance(params, list):
        raise QueryError("params must be a list of values")
    stripped = sql.strip().rstrip(";").lstrip("(").lstrip().lower()
    if not (stripped.startswith("select") or stripped.startswith("with")):
        raise QueryError("only SELECT statements (optionally starting with WITH) are allowed")
    limit = min(max(int(limit), 1), MAX_ROWS)
    deadline = time.monotonic() + min(max(int(timeout_ms), 100), MAX_TIMEOUT_MS) / 1000
    _connect_virtual_tables(con)
    con.set_authorizer(_authorizer)
    con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = con.execute(sql, params or [])
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(limit + 1)
    except sqlite3.OperationalError as e:
        msg = str(e)
        if "interrupted" in msg:
            raise QueryError(f"the query ran longer than {timeout_ms} ms and was stopped; narrow it or use the task tools") from None
        raise QueryError(f"SQL error: {msg}") from None
    except sqlite3.Error as e:                         # not authorized, syntax error, more than one statement, ...
        raise QueryError(f"SQL rejected: {e}") from None
    except sqlite3.Warning as e:                       # Python < 3.12 reports a second statement as a warning
        raise QueryError(f"only one statement is allowed: {e}") from None
    finally:
        con.set_progress_handler(None, 0)
        con.set_authorizer(None)
    truncated = len(rows) > limit
    rows = rows[:limit]
    return {"columns": cols, "rows": [[_cell(v) for v in r] for r in rows], "row_count": len(rows), "truncated": truncated}


def _cell(v):
    return v.hex() if isinstance(v, (bytes, bytearray)) else v
