"""Web linker: a page, control or view to the .NET types and methods it names.

Consumes these `unresolved` kinds (written by the web adapter; `from` is the page's File id):

  page_inherits   text = the `Inherits` type of a `<%@ Page|Control|Master %>`; extra `codebehind` = the code-behind file, when it resolved
  page_control    text = the type a custom server control (`<dnn:Name runat="server">` from `<%@ Register TagPrefix Namespace %>`) stands for; extras `name` and
                  `namespaces` (every namespace registered under that prefix: the type is in whichever one has it)
  page_handler    text = the method named by an event attribute (`OnClick="Save_Click"`); resolved on the page's `Inherits` type and its base types
  view_model      text = a type named by `@model` or `@inherits` (several for a generic); extra `usings` = the view's `@using` namespaces
  mvc_controller  text = `<Folder>Controller` for a view under `Views/<Folder>/`: the convention, only linked when such a controller exists
  mvc_action      text = `<Controller>Controller.<Action>` for `Html.Action("A", "C")` / `Html.RenderAction`; extra `controller`, `action`, `area`

Rules, as everywhere in the link stage: a name with several possible targets is never picked (`type_ambiguous`, `handler_ambiguous`); a name with none
is relabelled so that the reason shows (`type_not_found`, `handler_not_found`, `page_type_unknown`, `mvc_action_not_found`). When several types
share a name, the page's own project (the project-build adapter's membership) and the code-behind file narrow them; if that does not leave exactly one,
the answer stays ambiguous. Confidence: 0.95 the type is declared in the code-behind file the page names, 0.9 a unique full name, 0.85 narrowed by
project, 0.85 a handler found on the page's type, 0.7 / 0.5 the controller convention (same project / no project data and a unique name). A controller of that name in another project is
not linked (`mvc_controller_other_project`): measured on Orchard, the one such edge was wrong.
"""
from __future__ import annotations

from collections import defaultdict

from . import Context, Linked, edge

PRODUCER = "linker-web@1"
MAX_BASE_DEPTH = 8
WEB_KINDS = ("page_inherits", "page_control", "page_handler", "view_model", "mvc_controller", "mvc_action")


class _Index:
    def __init__(self, ctx: Context):
        self.by_fqn: dict[str, list[dict]] = defaultdict(list)
        self.by_simple: dict[str, list[dict]] = defaultdict(list)
        for n in ctx.by_label.get("DotnetType", ()):
            fqn = n["props"].get("fqn")
            if fqn:
                self.by_fqn[fqn.casefold()].append(n)
                self.by_simple[n["props"]["name"].casefold()].append(n)
        self.methods: dict[str, list[dict]] = defaultdict(list)       # type id -> method nodes
        self.bases: dict[str, list[str]] = defaultdict(list)          # type id -> base type ids
        self.project: dict[str, set[str]] = defaultdict(set)          # file or type id -> project ids
        for e in ctx.data.edges:
            rel = e["rel"]
            if rel == "CONTAINS" and e["from"].startswith("dotnet:") and e["to"].startswith("dotnet:"):
                m = ctx.nodes.get(e["to"])
                if m is not None and m["label"] == "DotnetMethod":
                    self.methods[e["from"]].append(m)
            elif rel == "INHERITS" and e["from"].startswith("dotnet:"):
                self.bases[e["from"]].append(e["to"])
            elif rel == "MEMBER_OF_PROJECT":
                self.project[e["from"]].add(e["to"])

    def narrow(self, cands: list[dict], page: str, behind: str = "") -> tuple[list[dict], str]:
        """Several types of the same name: keep those the page's code-behind declares, else those in the page's project."""
        if len(cands) <= 1:
            return cands, "unique"
        if behind:
            hit = [c for c in cands if c.get("file") == behind]
            if len(hit) == 1:
                return hit, "declared in the code-behind file"
        mine = self.project.get(page, set())
        if mine:
            hit = [c for c in cands if self.project.get(c["id"], set()) & mine]
            if len(hit) == 1:
                return hit, "same project"
            if hit:
                return hit, "ambiguous"
        return cands, "ambiguous"

    def method_on(self, type_id: str, name: str) -> list[dict]:
        """Methods called `name` on the type, else on the nearest base type that has any (case-sensitive first, then VB's case-insensitive)."""
        todo, seen = [type_id], set()
        for _ in range(MAX_BASE_DEPTH):
            nxt: list[str] = []
            for t in todo:
                if t in seen:
                    continue
                seen.add(t)
                ms = [m for m in self.methods.get(t, ()) if m["props"]["name"] == name] or \
                     [m for m in self.methods.get(t, ()) if m["props"]["name"].casefold() == name.casefold()]
                if ms:
                    return ms
                nxt.extend(self.bases.get(t, ()))
            if not nxt:
                break
            todo = nxt
        return []


def _candidates(ix: _Index, name: str, usings: list[str]) -> list[dict]:
    """A name as written in a view: fully qualified, or short with the view's `@using` namespaces (and the global namespace) as prefixes."""
    seen: dict[str, dict] = {}
    for n in ix.by_fqn.get(name.casefold(), ()):
        seen[n["id"]] = n
    if "." not in name or not seen:
        for ns in usings:
            for n in ix.by_fqn.get(f"{ns}.{name}".casefold(), ()):
                seen[n["id"]] = n
    return list(seen.values())


def link(ctx: Context) -> Linked:
    out = Linked()
    ix = _Index(ctx)
    best: dict[tuple, dict] = {}
    page_type: dict[str, str] = {}                                    # page file id -> its resolved Inherits type id

    def keep(e: dict) -> None:
        k = (e["rel"], e["from"], e["to"])
        if k not in best or e["confidence"] > best[k]["confidence"]:
            best[k] = e

    def mine(i: int, rec: dict):
        return rec.get("from") in ctx.nodes and rec.get("kind") in WEB_KINDS

    # page_inherits first: handlers need the page's type
    for i, rec in enumerate(ctx.data.unresolved):
        if rec.get("kind") != "page_inherits" or not mine(i, rec):
            continue
        page, text = rec["from"], (rec.get("text") or "").strip()
        behind_path = rec.get("codebehind") or ""
        behind = f"{page.split(':', 1)[1].split('/', 1)[0]}/{behind_path}" if behind_path else ""
        cands = list(ix.by_fqn.get(text.casefold(), ()))
        if not cands:
            out.relabel[i] = "type_not_found"
            out.stats["inherits_not_found"] += 1
            continue
        pick, how = ix.narrow(cands, page, behind)
        if len(pick) != 1:
            out.relabel[i] = "type_ambiguous"
            out.stats["inherits_ambiguous"] += 1
            continue
        t = pick[0]
        conf = 0.95 if behind and t.get("file") == behind else 0.9 if how == "unique" else 0.85
        keep(edge("IMPORTS", page, t["id"], "config", conf, PRODUCER, rec.get("file"), rec.get("line"), f'Inherits="{text}"'))
        page_type[page] = t["id"]
        out.consumed.add(i)
        out.stats["inherits_resolved"] += 1

    for i, rec in enumerate(ctx.data.unresolved):
        kind = rec.get("kind")
        if kind == "page_inherits" or not mine(i, rec):
            continue
        page, text = rec["from"], (rec.get("text") or "").strip()
        file, line = rec.get("file"), rec.get("line")
        if kind == "page_control":
            fqns = [f"{ns}.{rec['name']}" for ns in rec.get("namespaces") or ()] if rec.get("name") else [text]
            seen_c: dict[str, dict] = {}
            for fq in fqns:
                for n in ix.by_fqn.get(fq.casefold(), ()):
                    seen_c[n["id"]] = n
            cands = list(seen_c.values())
            pick, how = ix.narrow(cands, page)
            if len(pick) == 1:
                keep(edge("IMPORTS", page, pick[0]["id"], "config", 0.9 if how == "unique" else 0.85, PRODUCER, file, line, f"server control {text}"))
                out.consumed.add(i)
                out.stats["controls_resolved"] += 1
            else:
                out.relabel[i] = "type_ambiguous" if cands else "type_not_found"
                out.stats["controls_ambiguous" if cands else "controls_not_found"] += 1
        elif kind == "page_handler":
            t = page_type.get(page)
            if t is None:
                out.relabel[i] = "page_type_unknown"
                out.stats["handlers_page_type_unknown"] += 1
                continue
            ms = ix.method_on(t, text)
            if len(ms) == 1:
                keep(edge("CALLS", page, ms[0]["id"], "config", 0.85, PRODUCER, file, line, f'{rec.get("event", "On")}="{text}"'))
                out.consumed.add(i)
                out.stats["handlers_resolved"] += 1
            elif ms:
                out.relabel[i] = "handler_ambiguous"
                out.stats["handlers_ambiguous"] += 1
            else:
                out.relabel[i] = "handler_not_found"
                out.stats["handlers_not_found"] += 1
        elif kind == "view_model":
            cands = _candidates(ix, text, rec.get("usings") or [])
            pick, how = ix.narrow(cands, page)
            if len(pick) == 1:
                conf = 0.9 if "." in text and how == "unique" else 0.85 if how != "ambiguous" else 0.8
                keep(edge("IMPORTS", page, pick[0]["id"], "regex", conf, PRODUCER, file, line, f"@model {text}"))
                out.consumed.add(i)
                out.stats["models_resolved"] += 1
            else:
                out.relabel[i] = "type_ambiguous" if cands else "type_not_found"
                out.stats["models_ambiguous" if cands else "models_not_found"] += 1
        elif kind == "mvc_controller":
            cands = [n for n in ix.by_simple.get(text.casefold(), ())]
            if not cands:
                out.consumed.add(i)                                   # a view folder with no controller of that name: no edge, nothing unresolved
                out.stats["views_without_controller"] += 1
                continue
            known = ix.project.get(page, set())
            same = [c for c in cands if ix.project.get(c["id"], set()) & known]
            if len(same) == 1:
                pick, conf = same[0], 0.7
            elif len(cands) == 1 and not known:                    # no project data for the view: the name alone, unique in the repository
                pick, conf = cands[0], 0.5
            elif known and not same:                               # the only controller of that name belongs to another project: a view there is not its view
                out.relabel[i] = "mvc_controller_other_project"
                out.stats["views_controller_other_project"] += 1
                continue
            else:
                out.relabel[i] = "type_ambiguous"
                out.stats["views_controller_ambiguous"] += 1
                continue
            keep(edge("IMPORTS", page, pick["id"], "regex", conf, PRODUCER, file, line, f"MVC convention: Views/{rec.get('controller', '')}/ -> {text}"))
            out.consumed.add(i)
            out.stats["views_controller_linked"] += 1
        elif kind == "mvc_action":
            ctype = f"{rec.get('controller', '')}Controller".casefold()
            cands = list(ix.by_simple.get(ctype, ()))
            area = (rec.get("area") or "").casefold()
            if len(cands) > 1 and area:
                cands = [c for c in cands if f".{area}." in (c["props"].get("fqn") or "").casefold() or (c["props"].get("fqn") or "").casefold().startswith(area + ".")] or cands
            if not cands:
                out.relabel[i] = "type_not_found"
                out.stats["actions_controller_not_found"] += 1
                continue
            same = [c for c in cands if ix.project.get(c["id"], set()) & ix.project.get(page, set())]
            pick = same[0] if len(same) == 1 else cands[0] if len(cands) == 1 else None
            if pick is None:
                out.relabel[i] = "type_ambiguous"
                out.stats["actions_ambiguous"] += 1
                continue
            ms = ix.method_on(pick["id"], rec.get("action") or "")
            if len(ms) == 1:
                keep(edge("CALLS", page, ms[0]["id"], "regex", 0.8, PRODUCER, file, line, f"Html.Action {rec.get('controller')}/{rec.get('action')}"))
                out.consumed.add(i)
                out.stats["actions_resolved"] += 1
            elif len(ms) > 1:                                         # overloads (GET and POST): the controller is certain, the method is not
                keep(edge("CALLS", page, pick["id"], "regex", 0.6, PRODUCER, file, line, f"Html.Action {rec.get('controller')}/{rec.get('action')} (overloaded)"))
                out.consumed.add(i)
                out.stats["actions_overloaded"] += 1
            else:
                out.relabel[i] = "mvc_action_not_found"
                out.stats["actions_not_found"] += 1
    out.edges = sorted(best.values(), key=lambda e: (e["rel"], e["from"], e["to"]))
    return out
