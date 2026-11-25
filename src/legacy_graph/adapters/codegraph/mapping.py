"""codegraph database -> this project's nodes and edges.

Nodes: C#/VB.NET types -> DotnetType, methods/properties/local functions -> DotnetMethod (id `dotnet:<assembly>:<fqn>(<param types>)`,
the assembly from the Phase 2 project data, parameter types read from the source); JavaScript classes -> JsClass, functions and
methods -> JsFunction (id `js:<repo>/<path>:<qualified name>`). Fields, constants, enum members, routes, imports and namespaces
are not graph nodes; they are counted.

Edges (evidence class `codegraph`): calls -> CALLS, instantiates -> INSTANTIATES, extends -> INHERITS, implements -> IMPLEMENTS,
references to a type -> USES_TYPE, references to a property -> CALLS, JavaScript file imports -> IMPORTS; containment is structural.

Confidence starts from codegraph's own per-edge confidence and is lowered for what is known to be unreliable: synthesised
(heuristic) interface-dispatch edges, a call between two assemblies that no project reference connects, and JavaScript calls
between files that were resolved by name only. The values are initial and calibrated by the gold sample (tests/tsql-eval-style, see
designs/codegraph-accuracy.md).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ... import ids
from .projects import ProjectData
from .reader import CgData, CgEdge, CgNode
from . import sourcefacts
from .signatures import parameter_types, signature_text

PRODUCER = "codegraph@1"
DOTNET = {"csharp", "vbnet"}
JS = {"javascript"}
TYPE_KINDS = {"class", "interface", "struct", "enum", "module", "record"}
MEMBER_KINDS = {"method", "function", "property", "constructor"}
DEFAULT_CONF = 0.5
HEURISTIC_CONF = 0.5
UNSUPPORTED_ASSEMBLY_FACTOR = 0.5       # USES_TYPE / INHERITS / IMPLEMENTS between assemblies no project reference connects
JS_NAME_ONLY_CAP = 0.5
PROPERTY_ACCESS_CAP = 0.7
UNIVERSAL_NAME_CAP = 0.3
# Members every object has: a receiver-qualified call such as `x.ToString()` says nothing about WHICH type's ToString, and codegraph
# resolves it to whichever repository type defines one (2 of 2 reviewed cases were wrong).
UNIVERSAL_MEMBERS = {"tostring", "equals", "gethashcode", "gettype", "dispose", "clone", "compareto"}
# CALLS and INSTANTIATES between two assemblies that no project reference connects were wrong in 21 of 21 reviewed cases (Moq, LINQ,
# log4net and Microsoft.Extensions calls resolved by name to unrelated methods in other projects): they are dropped, not down-weighted.
DROP_WHEN_UNSUPPORTED = {"CALLS", "INSTANTIATES"}


@dataclass
class Mapped:
    id: str
    label: str
    path: str
    assembly: str | None = None


@dataclass
class Result:
    nodes: dict[str, dict] = field(default_factory=dict)
    edges: dict[tuple, dict] = field(default_factory=dict)
    unresolved: dict[tuple, dict] = field(default_factory=dict)
    errors: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


def _fqn(qualified: str) -> str:
    return qualified.replace("::", ".")


def _lang(language: str) -> str:
    return {"csharp": "csharp", "vbnet": "vb"}.get(language, language)


class Mapper:
    def __init__(self, repo: str, data: CgData, stage: Path, origins: dict[str, str], projects: ProjectData):
        self.repo, self.d, self.stage, self.origins, self.projects = repo, data, stage, origins, projects
        self.res = Result()
        self.ours: dict[str, Mapped] = {}
        self.stats: dict = {"nodes": Counter(), "edges": Counter(), "skipped_nodes": Counter(), "skipped_edges": Counter(),
                            "id_collisions": 0, "signatures": Counter(), "cross_assembly": Counter(), "js_name_only_capped": 0,
                            "failed_refs": {"total": Counter(), "unique_candidate": Counter(), "type_level_listed": 0},
                            "ibatis_call_sites": 0, "service_operations": 0}
        self._ids: dict[str, str] = {}                  # our id -> codegraph node id that owns it
        self._lines: dict[str, list[str]] = {}

    # ---------------------------------------------------------------- helpers
    def _qpath(self, path: str) -> str:
        return f"{self.repo}/{path}"

    def _origin(self, path: str) -> str | None:
        o = self.origins.get(path)
        return o if o and o != "first-party" else None

    def _source_lines(self, path: str) -> list[str] | None:
        if path not in self._lines:
            try:
                raw = (self.stage / path).read_bytes()
            except OSError:
                self._lines[path] = None
                return None
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1252", "replace")
            self._lines[path] = text.splitlines()
        return self._lines[path]

    def _node(self, nid: str, label: str, name: str, props: dict, path: str, line: int) -> None:
        if nid in self.res.nodes:
            return
        rec = {"type": "node", "id": nid, "label": label, "props": {"name": name, **{k: v for k, v in props.items() if v not in (None, "", False)}},
               "file": self._qpath(path), "line": max(1, line), "producer": PRODUCER}
        if (o := self._origin(path)):
            rec["origin"] = o
        self.res.nodes[nid] = rec

    def _edge(self, rel: str, src: str, dst: str, cls: str, conf: float, path: str, line: int | None, snippet: str = "") -> None:
        key = (src, rel, dst)
        old = self.res.edges.get(key)
        if old is not None and old["confidence"] >= conf:
            return
        ev = {"file": self._qpath(path)}
        if line:
            ev["line"] = line
        if snippet:
            ev["snippet"] = snippet[:200]
        self.res.edges[key] = {"type": "edge", "rel": rel, "from": src, "to": dst, "evidence": ev, "evidence_class": cls,
                               "confidence": round(conf, 3), "producer": PRODUCER}

    def _unique(self, nid: str, owner: str, line: int) -> str:
        """Make an id unique among different codegraph nodes (overloads whose signature could not be read, duplicates)."""
        if self._ids.get(nid) in (None, owner):
            self._ids[nid] = owner
            return nid
        self.stats["id_collisions"] += 1
        alt = f"{nid}#L{line}"
        n = 2
        while self._ids.get(alt) not in (None, owner):
            alt = f"{nid}#L{line}.{n}"
            n += 1
        self._ids[alt] = owner
        return alt

    def _namespace(self, node: CgNode) -> str | None:
        cur = self.d.contains.get(node.id)
        hops = 0
        while cur is not None and hops < 20:
            p = self.d.nodes.get(cur)
            if p is None:
                return None
            if p.kind == "namespace":
                return p.qualified_name.split("::")[-1] if "::" in p.qualified_name else p.qualified_name
            cur = self.d.contains.get(cur)
            hops += 1
        return None

    # ---------------------------------------------------------------- nodes
    def map_nodes(self) -> None:
        by_file: dict[str, list[CgNode]] = defaultdict(list)
        for n in self.d.nodes.values():
            by_file[n.file_path].append(n)
        for path in sorted(by_file):
            for n in sorted(by_file[path], key=lambda x: (x.start_line, x.id)):
                self._map_node(n)

    def _map_node(self, n: CgNode) -> None:
        path = n.file_path
        if n.kind == "file":
            self.ours[n.id] = Mapped(ids.file_id(self.repo, path), "File", path)
            return
        if n.language in DOTNET and (n.kind in TYPE_KINDS or n.kind in MEMBER_KINDS):
            self._map_dotnet(n)
        elif n.language in JS and n.kind in ("class", "function", "method"):
            self._map_js(n)
        else:
            self.stats["skipped_nodes"][f"{n.language}/{n.kind}"] += 1

    def _map_dotnet(self, n: CgNode) -> None:
        path = n.file_path
        asm = self.projects.assembly_of(path) or "_"
        fqn = _fqn(n.qualified_name)
        lang = _lang(n.language)
        if n.kind in TYPE_KINDS:
            nid = ids.dotnet_id(asm, fqn)
            owner = self._ids.get(nid)
            if owner is not None and self.d.nodes[owner].kind == n.kind and self.d.nodes[owner].language == n.language:
                self.ours[n.id] = self.ours[owner]                         # a partial class: one node, several files
                self.stats["nodes"]["partial_type_merged"] += 1
                return
            nid = self._unique(nid, n.id, n.start_line)
            m = Mapped(nid, "DotnetType", path, asm)
            self.ours[n.id] = m
            self._node(nid, "DotnetType", n.name, {"fqn": fqn, "kind": n.kind, "language": lang, "assembly": asm if asm != "_" else None,
                                                   "namespace": self._namespace(n), "visibility": n.visibility, "is_static": n.is_static,
                                                   "is_abstract": n.is_abstract}, path, n.start_line)
            self.stats["nodes"]["DotnetType"] += 1
            return
        sig = None
        if n.kind != "property":
            lines = self._source_lines(path)
            types = parameter_types(lines, n.start_line, n.name, n.language) if lines else None
            self.stats["signatures"]["read" if types is not None else "unreadable"] += 1
            sig = signature_text(n.name, types) if types is not None else None
        member = fqn if sig is None else fqn.rsplit(".", 1)[0] + "." + sig if "." in fqn else sig
        nid = self._unique(ids.dotnet_id(asm, member), n.id, n.start_line)
        self.ours[n.id] = Mapped(nid, "DotnetMethod", path, asm)
        self._node(nid, "DotnetMethod", n.name, {"fqn": fqn, "kind": "method" if n.kind == "constructor" else n.kind, "language": lang,
                                                 "assembly": asm if asm != "_" else None, "signature": sig, "return_type": n.return_type,
                                                 "visibility": n.visibility, "is_static": n.is_static, "is_async": n.is_async,
                                                 "is_abstract": n.is_abstract}, path, n.start_line)
        self.stats["nodes"]["DotnetMethod"] += 1

    def _map_js(self, n: CgNode) -> None:
        path = n.file_path
        label = "JsClass" if n.kind == "class" else "JsFunction"
        q = n.qualified_name.replace("::", ".") or n.name
        nid = self._unique(ids.js_id(self.repo, path, q), n.id, n.start_line)
        self.ours[n.id] = Mapped(nid, label, path)
        self._node(nid, label, n.name, {"kind": n.kind, "language": "javascript", "visibility": n.visibility, "is_static": n.is_static,
                                        "is_async": n.is_async}, path, n.start_line)
        self.stats["nodes"][label] += 1

    # ---------------------------------------------------------------- structural edges
    def map_structure(self) -> None:
        for cg_id, m in list(self.ours.items()):
            if m.label == "File":
                continue
            n = self.d.nodes[cg_id]
            parent = self.d.contains.get(cg_id)
            owner = None
            hops = 0
            while parent is not None and hops < 20:                       # nearest mapped container that may contain this kind
                pm = self.ours.get(parent)
                if pm is not None and pm.label in ("DotnetType", "JsClass") and pm.id != m.id:
                    owner = pm
                    break
                if pm is not None and pm.label == "File":
                    break
                if pm is not None and pm.label in ("DotnetMethod", "JsFunction"):
                    break                                                 # local function: contained by its file
                parent = self.d.contains.get(parent)
                hops += 1
            src = owner.id if owner is not None else ids.file_id(self.repo, m.path)
            self._edge("CONTAINS", src, m.id, "structural", 1.0, m.path, n.start_line)
            if m.label == "DotnetType" and (p := self.projects.primary_project(m.path)):
                self._edge("MEMBER_OF_PROJECT", m.id, p, "structural", 1.0, m.path, n.start_line)

    # ---------------------------------------------------------------- relationships
    def _confidence(self, e: CgEdge, s: Mapped, t: Mapped, rel: str) -> tuple[float | None, str]:
        """(confidence, note); confidence None = drop the edge."""
        conf = e.confidence if e.confidence is not None else DEFAULT_CONF
        notes = [e.resolved_by or ""]
        if e.synthesized_by:
            conf = min(conf, HEURISTIC_CONF)
            notes = [f"synthesised: {e.synthesized_by}"]
        if rel == "CALLS" and not e.synthesized_by and self.d.nodes[e.target].name.lower() in UNIVERSAL_MEMBERS:
            ref = (e.ref_name or "")
            if "." in ref and not ref.lower().startswith(("this.", "base.", "me.", "mybase.")):
                conf = min(conf, UNIVERSAL_NAME_CAP)
                notes.append("universal object member, receiver type unknown")
        if s.label.startswith("Dotnet") or t.label.startswith("Dotnet"):
            ok = self.projects.supports(s.path, t.path)
            if e.synthesized_by and ok is False:                       # interface dispatch goes against the reference direction:
                ok = self.projects.supports(t.path, s.path)            # the implementer references the interface's assembly
            if ok is None:
                self.stats["cross_assembly"]["unknown"] += 1
            elif s.assembly == t.assembly:
                self.stats["cross_assembly"]["same_assembly"] += 1
            elif ok:
                self.stats["cross_assembly"]["supported"] += 1
            else:
                self.stats["cross_assembly"]["unsupported"] += 1
                if rel in DROP_WHEN_UNSUPPORTED and not e.synthesized_by:
                    self.stats["cross_assembly"]["dropped"] += 1
                    return None, f"no project reference from {s.assembly} to {t.assembly}"
                conf *= UNSUPPORTED_ASSEMBLY_FACTOR
                notes.append(f"no project reference from {s.assembly} to {t.assembly}")
        elif s.label.startswith("Js") or t.label.startswith("Js") or s.label == "File":
            if s.path != t.path and e.kind in ("calls", "instantiates") and e.resolved_by not in ("import",):
                if conf > JS_NAME_ONLY_CAP:
                    self.stats["js_name_only_capped"] += 1
                conf = min(conf, JS_NAME_ONLY_CAP)
                notes.append("resolved by name across files")
        return max(0.05, min(1.0, conf)), "; ".join(x for x in notes if x)

    def map_edges(self) -> None:
        for e in self.d.edges:
            s, t = self.ours.get(e.source), self.ours.get(e.target)
            if s is None or t is None:
                self.stats["skipped_edges"][f"{e.kind}: endpoint not mapped"] += 1
                continue
            sl, tl = s.label, t.label
            rel = None
            cap = None
            methodlike = ("DotnetMethod", "JsFunction", "File")
            typelike = ("DotnetType", "JsClass")
            if e.kind == "calls" and sl in methodlike and tl in ("DotnetMethod", "JsFunction"):
                rel = "CALLS"
            elif e.kind == "instantiates" and sl in methodlike + typelike and tl in typelike:
                rel = "INSTANTIATES"
            elif e.kind == "extends" and sl in typelike and tl in typelike:
                rel = "INHERITS"
            elif e.kind == "implements" and sl in typelike and tl in typelike:
                rel = "IMPLEMENTS"
            elif e.kind == "references" and sl in ("DotnetMethod", "JsFunction", "DotnetType", "JsClass") and tl in typelike:
                rel = "USES_TYPE"
            elif e.kind == "references" and sl in ("DotnetMethod", "JsFunction") and tl == "DotnetMethod" \
                    and self.d.nodes[e.target].kind == "property":
                rel, cap = "CALLS", PROPERTY_ACCESS_CAP                     # reading or writing a property
            elif e.kind == "imports" and sl == "File" and tl == "File" and s.id != t.id:
                rel = "IMPORTS"
            if rel is None:
                self.stats["skipped_edges"][f"{e.kind} {self.d.nodes[e.source].kind}->{self.d.nodes[e.target].kind}"] += 1
                continue
            if rel == "INSTANTIATES" and sl == "File":
                continue
            conf, note = self._confidence(e, s, t, rel)
            if conf is None:
                key = (s.id, e.ref_name or t.id, "not_supported_by_project_references")
                self.res.unresolved.setdefault(key, {"from": s.id, "text": e.ref_name or t.id, "kind": "not_supported_by_project_references",
                                                     "file": self._qpath(s.path), "line": max(1, e.line or 1), "producer": PRODUCER})
                continue
            if cap is not None:
                conf = min(conf, cap)
            snippet = f"{e.ref_name or ''} [{note}]".strip() if note else (e.ref_name or "")
            self._edge(rel, s.id, t.id, "codegraph", conf, s.path, e.line, snippet)
            self.stats["edges"][rel] += 1

    # ---------------------------------------------------------------- unresolved references
    def map_unresolved(self) -> None:
        names: dict[str, Counter] = defaultdict(Counter)                  # language -> method name -> count
        for n in self.d.nodes.values():
            if n.kind in ("method", "function"):
                names[n.language][n.name] += 1
        for u in self.d.unresolved:
            if u.status != "failed" or u.language not in DOTNET | JS:
                continue
            self.stats["failed_refs"]["total"][f"{u.language}/{u.kind}"] += 1
            src = self.ours.get(u.from_node)
            if src is None:
                continue
            tail = re.split(r"[.:]", u.name)[-1]
            if u.kind in ("extends", "implements", "instantiates") and u.language in DOTNET:
                kind = f"unresolved_{u.kind}"                             # a base type or class that is not in the repository
            elif u.kind == "calls" and names[u.language].get(tail) == 1:
                kind = "call_with_unique_candidate"                       # a name that exactly one method in the repository has
                self.stats["failed_refs"]["unique_candidate"][u.language] += 1
            else:
                continue
            key = (src.id, u.name, kind)
            if key not in self.res.unresolved:
                self.res.unresolved[key] = {"from": src.id, "text": u.name, "kind": kind, "file": self._qpath(src.path), "line": max(1, u.line),
                                            "producer": PRODUCER}
                if kind.startswith("unresolved_"):
                    self.stats["failed_refs"]["type_level_listed"] += 1

    # ---------------------------------------------------------------- facts read from the source text (not in codegraph's database)
    def map_source_facts(self) -> None:
        """iBATIS call sites (a statement id as a string literal) and service operations (`[WebMethod]`, `[OperationContract]`)."""
        by_file: dict[str, list[CgNode]] = defaultdict(list)
        for n in self.d.nodes.values():
            if n.language in DOTNET and n.id in self.ours and n.kind in MEMBER_KINDS | TYPE_KINDS:
                by_file[n.file_path].append(n)
        for path in sorted(by_file):
            lines = self._source_lines(path)
            if not lines:
                continue
            language = by_file[path][0].language
            members = sorted((n for n in by_file[path] if n.kind in MEMBER_KINDS), key=lambda n: (n.start_line, -n.end_line))
            for line, api, literal in sourcefacts.ibatis_calls("\n".join(lines), language):
                owner = self._enclosing(by_file[path], members, line)
                if owner is None:
                    continue
                self.res.unresolved[(owner.id, literal, "ibatis_call", line)] = {
                    "from": owner.id, "text": literal, "kind": "ibatis_call", "api": api, "file": self._qpath(path), "line": line,
                    "producer": PRODUCER}
                self.stats["ibatis_call_sites"] += 1
            for n in members:
                if n.kind != "method":
                    continue
                attrs = sourcefacts.attributes_of(lines, n.start_line, language)
                kind = "asmx" if "WebMethod" in attrs else "wcf" if "OperationContract" in attrs else None
                if kind is None:
                    continue
                contract = _fqn(n.qualified_name).rsplit(".", 1)[0]
                op = ids.svc_id(contract, n.name)
                self._node(op, "ServiceOperation", n.name, {"contract": contract, "kind": kind, "language": _lang(language)}, path, n.start_line)
                self._edge("EXPOSES", self.ours[n.id].id, op, "regex", 0.9, path, n.start_line, f"[{'WebMethod' if kind == 'asmx' else 'OperationContract'}]")
                self.stats["service_operations"] += 1

    def _enclosing(self, nodes: list[CgNode], members: list[CgNode], line: int) -> Mapped | None:
        best = None
        for n in members:
            if n.start_line <= line <= n.end_line and (best is None or n.end_line - n.start_line <= best.end_line - best.start_line):
                best = n
        if best is None:
            types = [n for n in nodes if n.kind in TYPE_KINDS and n.start_line <= line <= n.end_line]
            best = min(types, key=lambda n: n.end_line - n.start_line, default=None)
        return self.ours.get(best.id) if best is not None else None

    def run(self) -> Result:
        self.map_nodes()
        self.map_structure()
        self.map_edges()
        self.map_unresolved()
        self.map_source_facts()
        s = self.stats
        self.res.stats = {"nodes": dict(s["nodes"]), "edges": dict(s["edges"]), "skipped_nodes": dict(s["skipped_nodes"]),
                          "skipped_edges": dict(s["skipped_edges"]), "id_collisions": s["id_collisions"],
                          "signatures": dict(s["signatures"]), "cross_assembly": dict(s["cross_assembly"]),
                          "js_name_only_capped": s["js_name_only_capped"], "ibatis_call_sites": s["ibatis_call_sites"],
                          "service_operations": s["service_operations"],
                          "failed_refs": {"total": dict(s["failed_refs"]["total"]), "unique_candidate": dict(s["failed_refs"]["unique_candidate"]),
                                          "type_level_listed": s["failed_refs"]["type_level_listed"]}}
        return self.res
