"""ADO linker: SQL names found in VBScript and VB6 string literals -> the tables, views, procedures and functions the repository defines.

Consumes `sql_read`, `sql_write` and `sql_exec` records whose `from` is a piece of VBScript or VB6 code (a page, include, script,
procedure, class or module); the iBATIS linker handles the same kinds from statements. Resolution is the shared one in `sqlobjects.py`.

Record: from = the code unit, text = a dotted SQL name, file/line = the call that carries the SQL (`conn.Execute "..."`, `rs.Open`,
`cmd.CommandText = "..."`), extra `via`: `literal` (the argument is the string), `variable` (a variable that was assigned that text in the same
procedure or page) or `commandtext`. Confidence 0.8 for a literal or CommandText, 0.7 for a variable (the assignment may not be the one that
reaches the call). Evidence class `regex`: the name was read from a string by a lexical scan, not from a parsed statement.

A name with several possible targets is `sql_object_ambiguous`, one with none `sql_object_not_found`, as for iBATIS. A repository that does not
contain its database scripts (a classic ASP site on Access, say) therefore leaves every name unresolved, which is the truthful answer.
"""
from __future__ import annotations

from . import Context, Linked, edge
from .sqlobjects import index_sql, pick_sql

PRODUCER = "linker-adosql@1"
CODE_LABELS = {"VbProcedure", "AspPage", "AspInclude", "Vb6Class", "Vb6Module", "VbsClass", "ScriptFile"}
CONFIDENCE = {"literal": 0.8, "commandtext": 0.8, "variable": 0.7}


def link(ctx: Context) -> Linked:
    out = Linked()
    best: dict[tuple, dict] = {}
    index = None
    for i, rec in enumerate(ctx.data.unresolved):
        kind, src = rec.get("kind"), rec.get("from")
        if kind not in ("sql_read", "sql_write", "sql_exec") or src not in ctx.nodes or ctx.nodes[src]["label"] not in CODE_LABELS:
            continue
        if index is None:
            index = index_sql(ctx)
        status, tgt = pick_sql((rec.get("text") or "").strip().split("."), kind, rec.get("db"), index)
        if status == "ok":
            routine = tgt["label"] in ("StoredProcedure", "Function")
            rel = "EXECUTES" if routine else ("WRITES" if kind == "sql_write" else "READS")
            conf = CONFIDENCE.get(rec.get("via"), 0.7)
            e = edge(rel, src, tgt["id"], "regex", conf, PRODUCER, rec.get("file"), rec.get("line"), rec.get("text") or "")
            k = (rel, src, tgt["id"])
            if k not in best or conf > best[k]["confidence"]:
                best[k] = e
            out.consumed.add(i)
            out.stats["sql_resolved"] += 1
        elif status == "ambiguous":
            out.relabel[i] = "sql_object_ambiguous"
            out.stats["sql_ambiguous"] += 1
        else:
            out.relabel[i] = "sql_object_not_found"
            out.stats["sql_not_found"] += 1
    out.edges = sorted(best.values(), key=lambda e: (e["rel"], e["from"], e["to"]))
    return out
