"""Name resolution over a scope: which procedure does `Foo` mean, which class does `New cls_x` name, what type is the receiver `db`.

A *scope* is what one program sees: for a page, the page and every file it includes (transitively); for a VB6 project, its member classes
and modules (plus the exposed classes of the projects it references). A file that several pages include belongs to several scopes, and
is resolved in each of them; a reference counts only when every scope that resolves it agrees, otherwise it is ambiguous and listed, never
picked (`Results.finish`).

Nothing is guessed: an identifier is a call only when it names exactly one procedure of the scope and is not a declared local; a receiver
variable has a type only when all its assignments in scope say the same thing.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from ...progids import is_system
from .vbparse import BUILTIN_TYPES, ClassInfo, FileModel, Unit

KEYWORDS = {"if", "then", "else", "elseif", "end", "is", "nothing", "not", "and", "or", "xor", "eqv", "imp", "mod", "true", "false", "empty",
            "null", "dim", "redim", "set", "let", "call", "for", "each", "in", "next", "to", "step", "while", "wend", "do", "loop", "until",
            "select", "case", "exit", "with", "byval", "byref", "as", "new", "on", "error", "resume", "goto", "me", "option", "explicit",
            "private", "public", "friend", "static", "const", "sub", "function", "property", "get", "class", "preserve", "optional",
            "typeof", "like", "type", "enum", "return", "stop"}
BUILTIN_CLASSES = {"regexp", "collection", "dictionary", "scripting.dictionary", "object", "variant"}


@dataclass
class ClassDef:
    node_id: str
    name: str
    path: str
    members: dict[str, str] = field(default_factory=dict)          # case-folded procedure name -> node id
    visibility: dict[str, str] = field(default_factory=dict)
    fields: set[str] = field(default_factory=set)
    field_types: list[tuple[str, tuple]] = field(default_factory=list)
    exposed: bool = True
    member_returns: dict[str, tuple] = field(default_factory=dict)      # member name -> declared class type (`Property Get Cor() As Constructors`)
    predeclared: bool = False                   # VB_PredeclaredId: the class name is also a ready-made instance (`TimeSpan.FromSeconds(1)`)
    global_namespace: bool = False              # VB_GlobalNameSpace: its members can be called without a receiver


@dataclass
class Source:
    """One parsed file as one scope sees it."""
    path: str
    fm: FileModel
    owner: str                                  # node holding the file's top-level code (page, include, script, VB6 class or module)
    unit_ids: list[str]                         # node id per unit; the top unit maps to `owner`
    classes: dict[str, ClassDef] = field(default_factory=dict)     # case-folded name -> definition (VBScript classes; the .cls class)
    module: str | None = None                   # VB6 module name (a .bas): `Module.Proc` calls resolve to it
    module_members: dict[str, str] = field(default_factory=dict)
    class_file: bool = False                    # a .cls: its procedures belong to its class, not to the global scope


@dataclass
class Hit:
    targets: dict[str, float] = field(default_factory=dict)        # target id -> best confidence
    file: str = ""
    line: int = 0
    snippet: str = ""
    rel: str = "CALLS"
    text: str = ""


class Results:
    def __init__(self) -> None:
        self.hits: dict[tuple, Hit] = {}
        self.links: dict[tuple, dict] = {}              # records for the linker (ProgID-typed receivers and creations)
        self.counted: dict[str, set] = defaultdict(set)         # statistic -> the distinct things counted (scopes overlap)

    def hit(self, key: tuple, rel: str, text: str, file: str, line: int, snippet: str, target: str | None, conf: float) -> None:
        h = self.hits.get(key)
        if h is None:
            h = self.hits[key] = Hit(file=file, line=line, snippet=snippet, rel=rel, text=text)
        if target is not None:
            h.targets[target] = max(conf, h.targets.get(target, 0.0))

    def count(self, what: str, key: tuple) -> None:
        self.counted[what].add(key)

    @property
    def counts(self) -> dict[str, int]:
        return {k: len(v) for k, v in self.counted.items()}

    def link(self, key: tuple, rec: dict) -> None:
        self.links.setdefault(key, rec)


class Scope:
    """What one root (a page's include closure, a VB6 project) sees."""

    def __init__(self, sources: list[Source], extra_classes: list[ClassDef] | None = None,
                 libraries: dict[str, list[ClassDef]] | None = None):
        self.sources = sources
        self.libraries = libraries or {}                  # case-folded library (VB6 project Name) -> its classes, for `Lib.Class`
        self.procs: dict[str, list[tuple[str, str, str]]] = defaultdict(list)       # name -> [(node id, path, visibility)]
        self.returns: dict[str, set[tuple]] = defaultdict(set)                       # global procedure name -> declared return types
        self.predeclared: dict[str, list[ClassDef]] = defaultdict(list)
        self.global_returns: dict[str, set[tuple]] = defaultdict(set)
        self.global_members: dict[str, dict[str, str]] = defaultdict(dict)           # member name -> {class node id: member node id}
        self.classes: dict[str, list[ClassDef]] = defaultdict(list)
        self.extra: dict[str, list[ClassDef]] = defaultdict(list)
        self.modules: dict[str, list[Source]] = defaultdict(list)
        self.global_types: dict[str, list[tuple]] = defaultdict(list)
        for s in sources:
            for cd in s.classes.values():
                self.classes[cd.name.casefold()].append(cd)
            if s.module:
                self.modules[s.module.casefold()].append(s)
            for ui, u in enumerate(s.fm.units):
                if u.kind == "proc" and u.cls is None and not s.class_file:
                    self.procs[u.name.casefold()].append((s.unit_ids[ui], s.path, u.vis))
                    self.returns[u.name.casefold()].add(u.returns if u.returns else ())
        for cd in extra_classes or ():
            self.extra[cd.name.casefold()].append(cd)
        for cd in [c for src in sources for c in src.classes.values()] + list(extra_classes or ()):
            if cd.predeclared:
                self.predeclared[cd.name.casefold()].append(cd)
            if cd.global_namespace:
                for mname, mid in cd.members.items():
                    if cd.visibility.get(mname, "public") == "public":
                        self.global_members[mname][cd.node_id] = mid
                        if mname in cd.member_returns:
                            self.global_returns[mname].add(cd.member_returns[mname])
        for s in sources:
            for u in s.fm.units:
                cls = s.classes.get(u.cls.casefold()) if u.cls else None
                for v, ty in u.assigns:
                    if u.kind == "top" or (v not in u.locals and not (cls and v in cls.fields)):
                        self.global_types[v].append(ty)

    # ---- types
    def types_of(self, s: Source, u: Unit, var: str) -> list[tuple]:
        cls = s.classes.get(u.cls.casefold()) if u.cls else None
        if u.kind == "proc" and var in u.locals:
            return [ty for v, ty in u.assigns if v == var]
        if cls is not None and var in cls.fields:
            out = [ty for v, ty in cls.field_types if v == var]
            for other in s.fm.units:
                if other.cls and other.cls.casefold() == cls.name.casefold() and other.kind == "proc" and var not in other.locals:
                    out.extend(ty for v, ty in other.assigns if v == var)
            return out
        return list(self.global_types.get(var, ()))

    @staticmethod
    def settle(types: list[tuple]) -> tuple | None:
        """The single type every assignment agrees on, or None (no assignment, an unknown one, or two different ones)."""
        if not types:
            return None
        if any(t[0] in ("?", "late") for t in types):
            return None
        distinct = {(t[0], t[1].casefold()) for t in types}
        if len(distinct) != 1:
            return None
        return types[0]

    # ---- classes
    def find_class(self, name: str) -> tuple[str, list[ClassDef]]:
        """('ok'|'ambiguous'|'missing'|'qualified', definitions)."""
        if "." in name:
            lib, _, cls = name.partition(".")
            if lib.casefold() in self.libraries and "." not in cls:
                found = {c.node_id: c for c in self.libraries[lib.casefold()] if c.name.casefold() == cls.casefold()}
                if len(found) == 1:
                    return "ok", list(found.values())
                return ("ambiguous" if found else "missing"), list(found.values())
            return "qualified", []
        key = name.casefold()
        found = {c.node_id: c for c in self.classes.get(key, ())}
        if not found:
            found = {c.node_id: c for c in self.extra.get(key, ())}
        if len(found) == 1:
            return "ok", list(found.values())
        return ("ambiguous" if found else "missing"), list(found.values())


def resolve(scope: Scope, res: Results) -> None:
    """Resolve every unit of every source in the scope into `res`."""
    for s in scope.sources:
        for ui, u in enumerate(s.fm.units):
            uid = s.unit_ids[ui]
            cls = s.classes.get(u.cls.casefold()) if u.cls else None
            file = s.path
            _calls(scope, res, s, u, uid, cls, file)
            _members(scope, res, s, u, uid, cls, file)
            _news(scope, res, s, u, uid, file)


def _calls(scope: Scope, res: Results, s: Source, u: Unit, uid: str, cls: ClassDef | None, file: str) -> None:
    for ident, line in u.idents.items():
        if ident in KEYWORDS or (u.kind == "proc" and (ident in u.locals or ident == (u.name or "").casefold())):
            continue                          # a procedure's own name inside it is its return variable, not a recursive call
        spelled = u.spelling.get(ident, ident)
        if cls is not None:
            if ident in cls.members:
                res.hit((uid, "call", ident), "CALLS", spelled, file, line, f"{spelled} (member of {cls.name})", cls.members[ident], 0.9)
                continue
            if ident in cls.fields:
                continue
        defs = scope.procs.get(ident)
        if not defs and ident in scope.global_members and len(scope.global_members[ident]) == 1:
            (cid, mid), = scope.global_members[ident].items()           # a member of a GlobalNameSpace class, called without its receiver
            res.hit((uid, "call", ident), "CALLS", spelled, file, line, f"call {spelled} (global member)", mid, 0.7)
            continue
        if defs:
            visible = [d for d in defs if not (d[2] == "private" and d[1] != s.path and s.fm.kind in ("cls", "bas"))]
            for node_id, path, _vis in visible:
                res.hit((uid, "call", ident), "CALLS", spelled, file, line, f"call {spelled}", node_id, 0.9 if path == s.path else 0.8)


def _members(scope: Scope, res: Results, s: Source, u: Unit, uid: str, cls: ClassDef | None, file: str) -> None:
    for recv, member, line in u.members:
        ty: tuple | None
        if isinstance(recv, tuple):
            ty = recv
        elif recv is None:
            continue
        elif recv == "me":
            ty = ("class", cls.name) if cls is not None else None
        else:
            if recv in KEYWORDS and recv != "me":
                continue
            mods = scope.modules.get(recv)
            if mods and recv not in u.locals and not scope.global_types.get(recv):
                for ms in mods:
                    if member in ms.module_members:
                        res.hit((uid, "member", recv, member), "CALLS", f"{recv}.{member}", file, line, f"{recv}.{member}", ms.module_members[member], 0.9)
                continue
            types = scope.types_of(s, u, recv)
            ty = scope.settle(types)
            if ty is None and not types and recv not in u.locals:
                pre = {c.node_id: c for c in scope.predeclared.get(recv, ())}
                if len(pre) == 1:
                    ty = ("class", next(iter(pre.values())).name)                       # `TimeSpan.FromSeconds`: the predeclared instance of a class
                else:
                    rets = scope.returns.get(recv, set())
                    if len(rets) == 1 and () not in rets:
                        ty = next(iter(rets))                                           # `Cor.NewX`: Cor is declared `As Constructors`
                    elif not rets and len(scope.global_members.get(recv, ())) == 1 and len(scope.global_returns.get(recv, ())) == 1:
                        ty = next(iter(scope.global_returns[recv]))                      # ... or a member of a GlobalNameSpace class
            if ty is None:
                if types:
                    res.count("receivers_untyped_or_mixed", (uid, recv, member, line))
                continue
        if ty[0] == "progid":
            if not is_system(ty[1]):
                res.link((uid, "m", ty[1].casefold(), member), {"from": uid, "text": ty[1], "kind": "com_member_call", "method": member,
                                                                 "how": "progid", "file": file, "line": line})
            else:
                res.count("member_calls_on_system_components", (uid, recv, member, line))
            continue
        if ty[0] != "class":
            continue
        name = ty[1]
        status, defs = scope.find_class(name)
        if status == "qualified":
            if is_system(name):
                res.count("member_calls_on_system_components", (uid, recv, member, line))
            else:
                res.link((uid, "m", name.casefold(), member), {"from": uid, "text": name, "kind": "com_member_call", "method": member,
                                                                "how": "typename", "file": file, "line": line})
            continue
        if status != "ok":
            if status == "ambiguous":
                res.hit((uid, "member", str(recv), member), "CALLS", f"{recv}.{member}", file, line, f"{name} is defined more than once", None, 0)
                res.hits[(uid, "member", str(recv), member)].rel = "AMBIGUOUS_CLASS"
            elif name.casefold() not in BUILTIN_TYPES and name.casefold() not in BUILTIN_CLASSES:
                res.count("receiver_class_not_in_scope", (uid, recv, member, line))
            continue
        cd = defs[0]
        key = (uid, "member", str(recv) if not isinstance(recv, tuple) else recv[1], member)
        if member in cd.members and cd.visibility.get(member, "public") != "private":
            res.hit(key, "CALLS", f"{recv}.{member}", file, line, f"{recv}.{member} ({cd.name})", cd.members[member], 0.8)
        else:
            res.hit(key, "CALLS", f"{recv}.{member}", file, line, f"{recv}.{member} ({cd.name}, member not found)", cd.node_id, 0.7)


def _news(scope: Scope, res: Results, s: Source, u: Unit, uid: str, file: str) -> None:
    for c in u.creations:
        if c.kind != "new":
            continue
        status, defs = scope.find_class(c.value)
        if status == "ok":
            res.hit((uid, "new", c.value.casefold()), "INSTANTIATES", c.value, file, c.line, c.snippet, defs[0].node_id, 0.9)
        elif status == "ambiguous":
            res.hit((uid, "new", c.value.casefold()), "AMBIGUOUS_CLASS", c.value, file, c.line, c.snippet, None, 0)
        elif status == "qualified":
            if is_system(c.value):
                res.count("new_of_system_components", (uid, c.value, c.line))
            else:
                res.link((uid, "n", c.value.casefold()), {"from": uid, "text": c.value, "kind": "com_instantiate", "how": "typename",
                                                           "file": file, "line": c.line})
        else:
            low = c.value.casefold()
            if low in BUILTIN_CLASSES or low in BUILTIN_TYPES:
                res.count("new_of_builtin_classes", (uid, c.value, c.line))
            else:
                res.hit((uid, "new", low), "CLASS_NOT_FOUND", c.value, file, c.line, c.snippet, None, 0)


def finish(res: Results) -> tuple[list[dict], list[dict]]:
    """(edges as dicts: rel from to conf file line snippet, unresolved records as dicts): agreement across scopes decides."""
    edges: list[dict] = []
    unres: list[dict] = []
    for key in sorted(res.hits, key=lambda k: tuple(str(x) for x in k)):
        h = res.hits[key]
        uid = key[0]
        if h.rel == "AMBIGUOUS_CLASS" or (len(h.targets) > 1):
            kind = "class_ambiguous" if h.rel in ("AMBIGUOUS_CLASS", "INSTANTIATES") else "call_ambiguous" if key[1] == "call" else "member_ambiguous"
            unres.append({"from": uid, "text": h.text, "kind": kind, "file": h.file, "line": h.line})
        elif h.rel == "CLASS_NOT_FOUND":
            unres.append({"from": uid, "text": h.text, "kind": "class_not_found", "file": h.file, "line": h.line})
        elif len(h.targets) == 1:
            (to, conf), = h.targets.items()
            edges.append({"rel": h.rel, "from": uid, "to": to, "conf": conf, "file": h.file, "line": h.line, "snippet": h.snippet})
    for key in sorted(res.links, key=lambda k: tuple(str(x) for x in k)):
        unres.append(res.links[key])
    return edges, unres
