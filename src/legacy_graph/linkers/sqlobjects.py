"""Resolving a dotted SQL name to the table, view, procedure or function the repository defines. Shared by every linker that reads SQL
names out of application code: the iBATIS linker (statements) and the ADO linker (VBScript and VB6 strings).

A name with a single possible target resolves; several is `ambiguous`; none is `missing`. Never picked at random.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from . import Context

SQL_LABELS = ("Table", "View", "StoredProcedure", "Function")
EXPECT = {"sql_read": ("Table", "View", "Function"), "sql_write": ("Table", "View"), "sql_exec": ("StoredProcedure", "Function")}


@dataclass
class SqlIndex:
    by_schema_name: dict[tuple[str, str], list[dict]]
    by_name: dict[str, list[dict]]


def index_sql(ctx: Context) -> SqlIndex:
    by_sn: dict[tuple[str, str], list[dict]] = defaultdict(list)
    by_n: dict[str, list[dict]] = defaultdict(list)
    for label in SQL_LABELS:
        for n in ctx.by_label.get(label, ()):
            p = n["props"]
            by_sn[((p.get("schema") or "dbo").casefold(), n["props"]["name"].casefold())].append(n)
            by_n[n["props"]["name"].casefold()].append(n)
    return SqlIndex(by_sn, by_n)


def pick_sql(parts: list[str], kind: str, db_hint: str | None, index: SqlIndex) -> tuple[str, dict | None]:
    """('ok', node) | ('ambiguous', None) | ('missing', None)"""
    parts = [p for p in parts if p != ""]
    if not parts:
        return "missing", None
    name = parts[-1].casefold()
    if len(parts) >= 2:
        cands = list(index.by_schema_name.get((parts[-2].casefold(), name), ()))
    else:
        cands = list(index.by_name.get(name, ()))
    if len(parts) == 3:
        cands = [c for c in cands if (c["props"].get("database") or "").casefold() == parts[0].casefold()]
    want = EXPECT.get(kind)
    if want:
        cands = [c for c in cands if c["label"] in want]          # strict: a "read" of a procedure name is a mislabel, not a link
    if len(cands) > 1 and db_hint:
        narrowed = [c for c in cands if (c["props"].get("database") or "").casefold() == db_hint.casefold()]
        if narrowed:
            cands = narrowed
    ids = {c["id"]: c for c in cands}
    if not ids:
        return "missing", None
    if len(ids) > 1:
        return "ambiguous", None
    return "ok", next(iter(ids.values()))
