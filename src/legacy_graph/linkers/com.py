"""COM linker: a ProgID that script or VB6 code instantiates -> the VB6 class that implements it, and a call on such an object -> the method.

Consumes (written by the `vb6-asp` adapter):

  com_instantiate   from = the code unit, text = a ProgID (`how: progid`, from `CreateObject("A.B")`) or a `Library.Class` type name
                    (`how: typename`, from `Dim x As New Lib.Class`)
  com_member_call   from = the code unit, text = the same, `method` = the member called on a variable typed that way

VB6 gives every public, creatable class of an ActiveX DLL or EXE the ProgID `<project Name>.<class name>` (the adapter records it as the
`progid` property of the `Vb6Class` and adds `EXPOSES` to the `com:<progid>` node; a class that is public but not creatable has only a
`typename`). This linker matches case-insensitively:

  exactly one class      INSTANTIATES unit -> class (regex, 0.9; 0.8 when only the version-stripped ProgID matches: `A.B.1` is the registered
                         versioned form of `A.B`)
  several classes        the record stays, relabelled `progid_ambiguous` (two projects with the same Name and class, say); nothing is picked
  none, system ProgID    recognised (ADODB, Scripting, MSXML, ...) and counted, the record is consumed: nobody in the repository defines it
  none, other            relabelled `progid_not_found` (a third-party component, or a VB6 project that is not in the repository)

A member call on a class that resolves becomes CALLS unit -> the public procedure of that class with the method's name (0.8), or, when the class
has no such procedure (it may come from an implemented interface or be a field), CALLS unit -> the class (0.7). The record is always consumed;
an unresolved ProgID is already reported by its `com_instantiate` record.

Late-bound `CreateObject(variable)` has no record here: the adapter lists it as `late_bound_createobject`, and nothing resolves it.
"""
from __future__ import annotations

from collections import defaultdict

from .. import progids
from . import Context, Linked, edge

PRODUCER = "linker-com@1"


def link(ctx: Context) -> Linked:
    out = Linked()
    by_progid: dict[str, dict[str, dict]] = defaultdict(dict)
    by_type: dict[str, dict[str, dict]] = defaultdict(dict)
    for n in ctx.by_label.get("Vb6Class", ()):
        p = n["props"]
        if p.get("progid"):
            by_progid[p["progid"].casefold()][n["id"]] = n
        if p.get("typename"):
            by_type[p["typename"].casefold()][n["id"]] = n
    methods: dict[tuple[str, str], dict] = {}
    for n in sorted(ctx.by_label.get("VbProcedure", ()), key=lambda n: n["id"]):
        owner = n["props"].get("owner")
        if owner:
            methods.setdefault((owner, n["props"]["name"].casefold()), n)
    best: dict[tuple, dict] = {}

    def keep(e: dict) -> None:
        k = (e["rel"], e["from"], e["to"])
        if k not in best or e["confidence"] > best[k]["confidence"]:
            best[k] = e

    def find(text: str, how: str) -> tuple[dict[str, dict], float]:
        key = text.strip().casefold()
        if how == "typename":
            return by_type.get(key, {}), 0.9
        found = by_progid.get(key, {})
        if found:
            return found, 0.9
        stripped = progids.strip_version(text)
        if stripped:
            return by_progid.get(stripped.casefold(), {}), 0.8
        return {}, 0.9

    for i, rec in enumerate(ctx.data.unresolved):
        kind, src = rec.get("kind"), rec.get("from")
        if kind not in ("com_instantiate", "com_member_call") or src not in ctx.nodes:
            continue
        text = (rec.get("text") or "").strip()
        found, conf = find(text, rec.get("how") or "progid")
        file, line = rec.get("file"), rec.get("line")
        if kind == "com_instantiate":
            if len(found) == 1:
                cls = next(iter(found.values()))
                keep(edge("INSTANTIATES", src, cls["id"], "regex", conf, PRODUCER, file, line, f'ProgID "{text}"'))
                out.consumed.add(i)
                out.stats["instantiations_resolved"] += 1
            elif found:
                out.relabel[i] = "progid_ambiguous"
                out.stats["instantiations_ambiguous"] += 1
            elif progids.is_system(text):
                out.consumed.add(i)
                out.stats["system_progids"] += 1
            else:
                out.relabel[i] = "progid_not_found"
                out.stats["instantiations_not_found"] += 1
            continue
        out.consumed.add(i)
        if len(found) != 1:
            out.stats["member_calls_without_a_unique_class"] += 1
            continue
        cls = next(iter(found.values()))
        method = (rec.get("method") or "").casefold()
        proc = methods.get((cls["id"], method))
        if proc is not None and proc["props"].get("visibility", "public") == "public":
            keep(edge("CALLS", src, proc["id"], "regex", min(conf, 0.8), PRODUCER, file, line, f'{text}.{rec.get("method")}'))
            out.stats["member_calls_to_methods"] += 1
        else:
            keep(edge("CALLS", src, cls["id"], "regex", min(conf, 0.7), PRODUCER, file, line, f'{text}.{rec.get("method")} (no such public procedure)'))
            out.stats["member_calls_to_classes"] += 1
    out.edges = sorted(best.values(), key=lambda e: (e["rel"], e["from"], e["to"]))
    return out
