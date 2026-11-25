"""iBATIS linker: caller code -> statement, statement -> SQL objects (and MAPS_TO), statement -> entity class.

Consumes these `unresolved` kinds (written by the codegraph and xml adapters):

  ibatis_call      from = caller method/function id, text = the statement id literal as written (`Account.GetAccount` or `GetAccount`)
  sql_read/write/exec
                   from = statement id, text = a dotted SQL name found in the statement body (or the procedure a `<procedure>` names);
                   optional extra keys: `db` (the database the statement's map is configured for), `declared` (true: the name is a
                   `<procedure>` element's text, not scanned from SQL)
  ibatis_type_ref  from = statement id, text = a fully qualified .NET type name (an alias already expanded)

Rules: a name with several possible targets is never picked (`*_ambiguous`); a name with none is relabelled so the reason is visible
(`ibatis_statement_not_found`, `sql_object_not_found`, `type_not_found`). Confidence: 0.9 for a namespace-qualified statement id,
0.8 for a bare id that exactly one statement has; 0.95 for a procedure a `<procedure>` names, 0.8 for a name scanned from SQL text.
"""
from __future__ import annotations

from collections import defaultdict

from . import Context, Linked, edge

PRODUCER = "linker-ibatis@1"
SQL_LABELS = ("Table", "View", "StoredProcedure", "Function")
EXPECT = {"sql_read": ("Table", "View", "Function"), "sql_write": ("Table", "View"), "sql_exec": ("StoredProcedure", "Function")}


def _ev(rec: dict) -> tuple[str | None, int | None]:
    return rec.get("file"), rec.get("line")


def _index_sql(ctx: Context):
    by_sn: dict[tuple[str, str], list[dict]] = defaultdict(list)
    by_n: dict[str, list[dict]] = defaultdict(list)
    for label in SQL_LABELS:
        for n in ctx.by_label.get(label, ()):
            p = n["props"]
            by_sn[((p.get("schema") or "dbo").casefold(), n["props"]["name"].casefold())].append(n)
            by_n[n["props"]["name"].casefold()].append(n)
    return by_sn, by_n


def _pick_sql(parts: list[str], kind: str, db_hint: str | None, by_sn, by_n) -> tuple[str, dict | None]:
    """('ok', node) | ('ambiguous', None) | ('missing', None)"""
    parts = [p for p in parts if p != ""]
    if not parts:
        return "missing", None
    name = parts[-1].casefold()
    if len(parts) >= 2:
        cands = list(by_sn.get((parts[-2].casefold(), name), ()))
    else:
        cands = list(by_n.get(name, ()))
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


def link(ctx: Context) -> Linked:
    out = Linked()
    best: dict[tuple, dict] = {}                               # (rel, from, to) -> the best edge found for that pair
    data = ctx.data
    # statements, by namespaced and bare id
    by_ns_id: dict[tuple[str, str], list[dict]] = defaultdict(list)
    by_id: dict[str, list[dict]] = defaultdict(list)
    for n in ctx.by_label.get("IbatisStatement", ()):
        p = n["props"]
        by_ns_id[((p.get("namespace") or "").casefold(), p["name"].casefold())].append(n)
        by_id[p["name"].casefold()].append(n)
    by_sn, by_n = _index_sql(ctx)
    types: dict[str, list[dict]] = defaultdict(list)
    simple: dict[str, list[dict]] = defaultdict(list)
    for n in ctx.by_label.get("DotnetType", ()):
        if n["props"].get("fqn"):
            types[n["props"]["fqn"]].append(n)
            types[n["props"]["fqn"].casefold()].append(n)
            simple[n["props"]["name"].casefold()].append(n)

    targets: dict[str, dict[str, tuple[str, float, str, str | None, int | None]]] = defaultdict(dict)    # statement -> target id -> (rel, conf, cls, file, line)

    for i, rec in enumerate(data.unresolved):
        kind, src = rec.get("kind"), rec.get("from")
        if kind not in ("ibatis_call", "sql_read", "sql_write", "sql_exec", "ibatis_type_ref") or src not in ctx.nodes:
            continue
        file, line = _ev(rec)
        text = (rec.get("text") or "").strip()
        if kind == "ibatis_call":
            if "." in text:
                ns, _, sid = text.rpartition(".")
                cands, conf = by_ns_id.get((ns.casefold(), sid.casefold()), []), 0.9
                if not cands:
                    cands, conf = by_id.get(sid.casefold(), []), 0.8                    # namespaces are optional in iBATIS: `Account.X` may be just `X`
            else:
                cands, conf = by_id.get(text.casefold(), []), 0.8
            ids = {c["id"] for c in cands}
            if len(ids) == 1:
                _keep(best, edge("CALLS", src, next(iter(ids)), "regex", conf, PRODUCER, file, line, f'iBATIS statement "{text}"'))
                out.consumed.add(i)
                out.stats["calls_resolved"] += 1
            elif ids:
                out.relabel[i] = "ibatis_call_ambiguous"
                out.stats["calls_ambiguous"] += 1
            else:
                out.relabel[i] = "ibatis_statement_not_found"
                out.stats["calls_not_found"] += 1
        elif kind == "ibatis_type_ref":
            cands = types.get(text) or types.get(text.casefold()) or []
            conf = 0.9
            if not cands and "." not in text:                                   # a bare class name that is no alias: only if one type has it
                cands, conf = simple.get(text.casefold(), []), 0.7
            ids = {c["id"] for c in cands}
            if len(ids) == 1:
                _keep(best, edge("USES_TYPE", src, next(iter(ids)), "config", conf, PRODUCER, file, line, text))
                out.consumed.add(i)
                out.stats["types_resolved"] += 1
            elif ids:
                out.relabel[i] = "type_ambiguous"
                out.stats["types_ambiguous"] += 1
            else:
                out.relabel[i] = "type_not_found"
                out.stats["types_not_found"] += 1
        else:
            status, tgt = _pick_sql(text.split("."), kind, rec.get("db"), by_sn, by_n)
            if status == "ok":
                routine = tgt["label"] in ("StoredProcedure", "Function")
                rel = "EXECUTES" if routine else ("WRITES" if kind == "sql_write" else "READS")
                declared = bool(rec.get("declared"))
                conf, cls = (0.95, "config") if declared else (0.8, "regex")
                old = targets[src].get(tgt["id"])
                if old is None or conf > old[1]:
                    targets[src][tgt["id"]] = (rel, conf, cls, file, line)
                _keep(best, edge(rel, src, tgt["id"], cls, conf, PRODUCER, file, line, text))
                out.consumed.add(i)
                out.stats["sql_resolved"] += 1
            elif status == "ambiguous":
                out.relabel[i] = "sql_object_ambiguous"
                out.stats["sql_ambiguous"] += 1
            else:
                out.relabel[i] = "sql_object_not_found"
                out.stats["sql_not_found"] += 1

    # MAPS_TO: a procedure statement maps to its procedure; any other statement that touches exactly one SQL object maps to it
    for src, tg in targets.items():
        kind = ctx.nodes[src]["props"].get("kind")
        procs = {t: v for t, v in tg.items() if ctx.nodes[t]["label"] == "StoredProcedure"}
        if kind == "procedure" and len(procs) == 1:
            t, (rel, conf, cls, f, ln) = next(iter(procs.items()))
            _keep(best, edge("MAPS_TO", src, t, cls, conf, PRODUCER, f, ln, "procedure statement"))
            out.stats["maps_to"] += 1
        elif len(tg) == 1:
            t, (rel, conf, cls, f, ln) = next(iter(tg.items()))
            _keep(best, edge("MAPS_TO", src, t, cls, min(conf, 0.7), PRODUCER, f, ln, "the only SQL object the statement uses"))
            out.stats["maps_to"] += 1
    out.edges = sorted(best.values(), key=lambda e: (e["rel"], e["from"], e["to"]))
    return out


def _keep(best: dict, e: dict) -> None:
    k = (e["rel"], e["from"], e["to"])
    if k not in best or e["confidence"] > best[k]["confidence"]:
        best[k] = e
