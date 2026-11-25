"""Service linker: an `.asmx` / `.svc` endpoint to the class that implements it, and to that class's operations.

Consumes `service_implementation` (from = Service id, text = the class named by the endpoint file, assembly part already removed).
Writes EXPOSES DotnetType -> Service (0.9, config: the endpoint file names the class), and EXPOSES Service -> ServiceOperation for every
operation whose contract is that class (operations are the codegraph adapter's `[WebMethod]` / `[OperationContract]` methods).
A class name that matches several types (same FQN in several assemblies) is never guessed (`type_ambiguous`); none is `type_not_found`.
"""
from __future__ import annotations

from collections import defaultdict

from . import Context, Linked, edge

PRODUCER = "linker-services@1"


def link(ctx: Context) -> Linked:
    out = Linked()
    types: dict[str, dict[str, dict]] = defaultdict(dict)
    for n in ctx.by_label.get("DotnetType", ()):
        fqn = n["props"].get("fqn")
        if fqn:
            types[fqn.casefold()][n["id"]] = n
    ops_by_contract: dict[str, list[dict]] = defaultdict(list)
    for n in ctx.by_label.get("ServiceOperation", ()):
        c = n["props"].get("contract")
        if c:
            ops_by_contract[c.casefold()].append(n)
    seen: set[tuple] = set()
    for i, rec in enumerate(ctx.data.unresolved):
        if rec.get("kind") != "service_implementation" or rec.get("from") not in ctx.nodes:
            continue
        text = (rec.get("text") or "").strip()
        cands = types.get(text.casefold(), {})
        if len(cands) == 1:
            t = next(iter(cands.values()))
            svc = rec["from"]
            if (t["id"], svc) not in seen:
                seen.add((t["id"], svc))
                out.edges.append(edge("EXPOSES", t["id"], svc, "config", 0.9, PRODUCER, rec.get("file"), rec.get("line"), f'implementation "{text}"'))
                for op in ops_by_contract.get(t["props"]["fqn"].casefold(), ()):
                    out.edges.append(edge("EXPOSES", svc, op["id"], "config", 0.9, PRODUCER, rec.get("file"), rec.get("line"),
                                          f'operation of {text}'))
                    out.stats["operations_linked"] += 1
            out.consumed.add(i)
            out.stats["implementations_resolved"] += 1
        elif cands:
            out.relabel[i] = "type_ambiguous"
            out.stats["implementations_ambiguous"] += 1
        else:
            out.relabel[i] = "type_not_found"
            out.stats["implementations_not_found"] += 1
    return out
