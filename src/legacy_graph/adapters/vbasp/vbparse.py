"""Lexical facts from VBScript and VB6 source: procedures, classes, object creation, receivers, SQL strings, page references.

A token-level reader in the spirit of the T-SQL scanner: it understands where `Class`, `Sub`, `Function` and `Property` blocks begin and
end, what each declares, and recognises a fixed set of patterns by the tokens that introduce them. It does not evaluate anything and does
not pretend to be a VB parser. Whatever it cannot know is counted (`FileModel.counts`) or kept as an unknown, never guessed:

  * `CreateObject(x)` with a first argument that is not a string literal (or a concatenation of literals) is a *late-bound* creation.
  * A receiver variable is typed only when every `Set v = ...` / `Dim v As ...` in its scope says the same thing.
  * SQL text is read only from literal strings, `&`-concatenations of literals and variables that were assigned such text in the same
    procedure (or the page's top level); a part that is not a literal becomes a placeholder, and a name built from it is counted, not reported.

Names are compared case-folded (VBScript and VB6 are case-insensitive); the first spelling is kept for display.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from ..xmlfiles.sqltext import DYN, scan_neutral
from .vblex import Tok, tokenize

MODIFIERS = {"public", "private", "friend", "static", "default", "protected", "shared"}
SKIP_LINE_STARTS = {"option", "attribute", "declare", "event", "on", "randomize"}
BUILTIN_TYPES = {"string", "integer", "long", "double", "single", "boolean", "byte", "date", "variant", "object", "currency", "any",
                 "collection", "decimal", "longlong", "longptr", "nothing", "empty", "null", "error", "form", "control", "font",
                 "picture", "recordset", "database", "dictionary"}
CREATORS = {"server", "wscript"}                      # Server.CreateObject, WScript.CreateObject
WHITESPACE_CONSTS = {"vbcrlf", "vbcr", "vblf", "vbnewline", "vbtab", "vbformfeed", "vbverticaltab"}
SQL_VERBS = {"select", "insert", "update", "delete", "exec", "execute", "with", "truncate", "merge", "create", "alter", "drop",
             "declare", "set", "if", "begin", "call", "bulk", "grant"}
SP_OPTIONS = {"adcmdstoredproc"}
_ENDS_WITH_KW = re.compile(r"(?i)\b(from|join|into|update|table|exec|execute|on)\s*$")
_IDCH = re.compile(r"[\w.\[\]#$]")


# a type is ("class", "Name" or "Lib.Name") | ("progid", "A.B") | ("late",) | ("?",)
Type = tuple


@dataclass
class Creation:
    kind: str                 # "progid" (CreateObject with a literal), "late" (a non-literal argument), "new" (New ClassName)
    value: str                # the ProgID, the argument expression as written, or the class name
    line: int
    snippet: str = ""


@dataclass
class SqlSite:
    kind: str                 # sql_read | sql_write | sql_exec
    name: str
    line: int
    via: str                  # "literal" (the argument itself) | "variable" (text held in a variable) | "commandtext"
    dynamic_text: bool = False


@dataclass
class Unit:
    """A procedure, or the top-level code of a file (kind "top")."""
    kind: str
    name: str | None = None
    cls: str | None = None
    proc_kind: str | None = None          # sub | function | property
    vis: str = "public"
    line: int = 1
    end: int = 1
    arity: int = 0
    returns: tuple | None = None                                      # declared return type (`Function F() As Foo`), a class or None
    idents: dict[str, int] = field(default_factory=dict)             # case-folded identifier -> first line (candidate calls)
    spelling: dict[str, str] = field(default_factory=dict)
    locals: set[str] = field(default_factory=set)
    assigns: list[tuple[str, tuple]] = field(default_factory=list)   # (variable, type) for every Set / Dim ... As
    members: list[tuple[object, str, int]] = field(default_factory=list)   # (receiver: variable name or Type, member, line)
    creations: list[Creation] = field(default_factory=list)
    sql: list[SqlSite] = field(default_factory=list)
    page_refs: list[tuple[str, str | None, int]] = field(default_factory=list)   # (redirect|transfer|execute, literal target or None, line)
    texts: dict[str, list[list[str | None]]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    _bare: list[tuple[str, int, str]] = field(default_factory=list)       # (bare name, line, receiver)
    _sp: set[str] = field(default_factory=set)                            # receivers whose CommandType is adCmdStoredProc

    def count(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n


@dataclass
class ClassInfo:
    name: str
    line: int
    end: int = 0
    fields: dict[str, int] = field(default_factory=dict)             # case-folded declared names at class level -> line
    field_types: list[tuple[str, tuple]] = field(default_factory=list)


@dataclass
class FileModel:
    kind: str                                  # asp | vbs | cls | bas
    units: list[Unit] = field(default_factory=list)
    classes: dict[str, ClassInfo] = field(default_factory=dict)      # case-folded name -> ClassInfo (VBScript classes; a .cls has one)
    implements: list[tuple[str, int]] = field(default_factory=list)  # `Implements X` of a .cls file
    attrs: dict[str, str] = field(default_factory=dict)              # .cls / .bas `Attribute VB_Name = "X"` ...
    counts: dict[str, int] = field(default_factory=dict)

    def count(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n


# ---- expressions: string literals and concatenation

def _split_top(toks: list[Tok], seps: set[str]) -> list[list[Tok]]:
    out, cur, depth = [], [], 0
    for t in toks:
        if t.kind == "op":
            if t.text == "(":
                depth += 1
            elif t.text == ")":
                depth -= 1
            elif depth == 0 and t.text in seps:
                out.append(cur)
                cur = []
                continue
        cur.append(t)
    out.append(cur)
    return out


def _group(toks: list[Tok], i: int) -> int:
    """Index just after the parenthesis group that opens at toks[i]; len(toks) when it never closes."""
    depth = 0
    for j in range(i, len(toks)):
        if toks[j].kind == "op":
            if toks[j].text == "(":
                depth += 1
            elif toks[j].text == ")":
                depth -= 1
                if depth == 0:
                    return j + 1
    return len(toks)


def _args(toks: list[Tok], i: int) -> tuple[list[list[Tok]], int]:
    """Arguments of a call whose name ends just before toks[i]. `(a, b)` or, statement style, the rest of the line.
    Returns (arguments, index after the call)."""
    if i < len(toks) and toks[i].kind == "op" and toks[i].text == "(":
        end = _group(toks, i)
        inner = toks[i + 1:end - 1] if end - 1 > i else []
        return ([a for a in _split_top(inner, {","})] if inner else []), end
    rest = toks[i:]
    return ([a for a in _split_top(rest, {","})] if rest else []), len(toks)


def eval_parts(toks: list[Tok], lookup=None, depth: int = 0) -> list[str | None]:
    """The pieces of a `&` / `+` concatenation: a string for a literal (or a known constant), None for anything else.
    `lookup(name)` may return the parts of a variable that was assigned literal text."""
    parts: list[str | None] = []
    for operand in _split_top(toks, {"&", "+"}):
        if not operand:
            parts.append(None)
            continue
        if len(operand) == 1:
            t = operand[0]
            if t.kind == "str":
                parts.append(t.text)
                continue
            if t.kind == "id":
                low = t.text.casefold()
                if low in WHITESPACE_CONSTS:
                    parts.append(" ")
                    continue
                if lookup is not None and depth < 4:
                    known = lookup(low)
                    if known is not None:
                        parts.extend(known)
                        continue
            if t.kind == "num":
                parts.append(t.text)
                continue
        elif operand[0].kind == "op" and operand[0].text == "(" and _group(operand, 0) == len(operand) and depth < 4:
            parts.extend(eval_parts(operand[1:-1], lookup, depth + 1))
            continue
        elif (len(operand) >= 4 and operand[0].kind == "id" and operand[0].text.casefold() in ("chr", "chrw", "chr$") and operand[1].text == "("
              and operand[2].kind == "num" and operand[3].text == ")" and operand[2].text.isdigit() and int(operand[2].text) < 256):
            parts.append(chr(int(operand[2].text)))
            continue
        parts.append(None)
    return parts


def render_sql(parts: list[str | None]) -> tuple[str, bool]:
    """Join literal pieces; a non-literal piece becomes `@p` (a value), or an unresolvable name when it sits where a name would."""
    out: list[str] = []
    dynamic = False
    for k, p in enumerate(parts):
        if p is not None:
            out.append(p)
            continue
        dynamic = True
        before = "".join(out)[-24:]
        after = next((q for q in parts[k + 1:] if q is not None), "")
        glued_before = bool(before) and _IDCH.match(before[-1]) is not None
        glued_after = bool(after) and _IDCH.match(after[:1]) is not None
        if glued_before or glued_after or _ENDS_WITH_KW.search(before):
            out.append(("" if glued_before else " ") + DYN + ("" if glued_after else " "))
        else:
            out.append(" @p ")
    return "".join(out), dynamic


@lru_cache(maxsize=4096)
def _scan_sql(sql: str) -> tuple[tuple[tuple[str, str, int], ...], int]:
    names, skipped = scan_neutral("<string>", sql)
    return tuple(names), skipped


def _first_word(text: str) -> str:
    m = re.match(r"[\s(]*([A-Za-z]+)", text)
    return m.group(1).casefold() if m else ""


# ---- the reader

def parse(text: str, kind: str, first_line: int = 1, lang: str = "vbscript") -> FileModel:
    """`text` is the code of one file (for ASP: the code blocks, already joined; see `parse_blocks`). `kind`: asp | vbs | cls | bas."""
    return _parse_lines(tokenize(text, first_line), kind)


def parse_blocks(blocks: list[tuple[str, int]], kind: str = "asp") -> FileModel:
    """ASP: the code blocks of a page are one program (a Sub may begin in one block and end in another), so their logical lines are joined,
    with a statement break at every block boundary."""
    lines: list[list[Tok]] = []
    for code, line in blocks:
        lines.extend(tokenize(code, line))
    return _parse_lines(lines, kind)


class _Reader:
    def __init__(self, kind: str):
        self.kind = kind
        self.vb6 = kind in ("cls", "bas")
        self.fm = FileModel(kind)
        self.top = Unit("top")
        self.fm.units.append(self.top)
        self.cur: Unit = self.top
        self.cls: ClassInfo | None = None
        self.with_stack: list[object] = []
        self.skip_until: str | None = None
        self.pre_attribute = True                   # VB6 files start with `VERSION 1.0 CLASS` and a BEGIN ... END block, then the Attribute lines
        self.header_block = False
        self.last_line = 1

    # -- structure
    def open_proc(self, name: str, proc_kind: str, vis: str, line: int, params: list[tuple[str, tuple | None]], returns: tuple | None = None) -> None:
        self.close_proc(line - 1)
        u = Unit("proc", name, self.cls.name if self.cls else None, proc_kind, vis, line, line, len(params), returns)
        for pname, ptype in params:
            u.locals.add(pname.casefold())
            if ptype is not None:
                u.assigns.append((pname.casefold(), ptype))
        self.fm.units.append(u)
        self.cur = u

    def close_proc(self, line: int) -> None:
        if self.cur.kind == "proc":
            self.cur.end = max(line, self.cur.line)
            self.cur = self.top
            self.with_stack.clear()

    # -- declarations
    def declare(self, u: Unit, toks: list[Tok], i: int, consumed: set[int]) -> None:
        """`Dim a, b(3), c As New Foo, d As Lib.Class` from toks[i] on. Names are declared; `As` types and `New` creations are noted."""
        j = i
        for part in _split_top(toks[i:], {","}):
            if part and part[0].kind == "id" and part[0].text.casefold() in ("withevents", "preserve"):
                part = part[1:]
                j += 1
            if not part or part[0].kind != "id":
                j += len(part) + 1
                continue
            name = part[0].text.casefold()
            consumed.add(j)
            target_class = self.cls
            if u.kind == "proc":
                u.locals.add(name)
            elif target_class is not None:
                target_class.fields.setdefault(name, part[0].line)
            else:
                u.locals.add(name)
            # `As [New] Type`
            for k, t in enumerate(part):
                if t.kind == "id" and t.text.casefold() == "as":
                    k2 = k + 1
                    is_new = k2 < len(part) and part[k2].kind == "id" and part[k2].text.casefold() == "new"
                    if is_new:
                        k2 += 1
                    tname, k3 = _dotted(part, k2)
                    for q in range(j + k + 1, j + k3):
                        consumed.add(q)
                    if tname and tname.casefold() not in BUILTIN_TYPES:
                        ty = ("class", tname)
                        if u.kind == "top" and target_class is not None:
                            target_class.field_types.append((name, ty))
                        else:
                            u.assigns.append((name, ty))
                        if is_new:
                            u.creations.append(Creation("new", tname, t.line, f"Dim {part[0].text} As New {tname}"))
                    break
            j += len(part) + 1

    # -- the line scan
    def scan(self, u: Unit, toks: list[Tok], start: int, consumed: set[int]) -> None:
        n = len(toks)
        k = start
        while k < n:
            t = toks[k]
            if t.kind != "id" or k in consumed:
                k += 1
                continue
            low = t.text.casefold()
            prev = toks[k - 1] if k > 0 else None
            after_dot = prev is not None and prev.kind == "op" and prev.text == "."
            nxt = toks[k + 1] if k + 1 < n else None
            if after_dot:
                k += 1
                continue
            if low == "new" and nxt is not None and nxt.kind == "id":
                name, k2 = _dotted(toks, k + 1)
                for q in range(k + 1, k2):
                    consumed.add(q)
                u.creations.append(Creation("new", name, t.line, f"New {name}"))
                k = k2
                continue
            if low == "createobject" or (low in CREATORS and _is_member(toks, k + 1, "createobject")):
                kidx = k + 3 if low in CREATORS else k + 1
                if kidx < n and toks[kidx].kind == "op" and toks[kidx].text == "(":
                    args, end = _args(toks, kidx)
                    parts = eval_parts(args[0]) if args else [None]
                    if args and all(p is not None for p in parts) and "".join(parts).strip():
                        pid = "".join(parts).strip()
                        u.creations.append(Creation("progid", pid, t.line, f'CreateObject("{pid}")'))
                        self._chain(u, toks, end, ("progid", pid))
                    else:
                        expr = " ".join(x.text if x.kind != "str" else f'"{x.text}"' for x in (args[0] if args else []))[:120]
                        u.creations.append(Creation("late", expr or "?", t.line, f"CreateObject({expr})"))
                    for q in range(k, end):
                        consumed.add(q)
                    # the argument may itself contain calls: scan it
                    self.scan(u, toks[:end], kidx + 1, consumed)
                    k = end
                    continue
            if low == "is" and any(x.kind == "id" and x.text.casefold() == "typeof" for x in toks[:k]) and nxt is not None and nxt.kind == "id":
                _tname, k2 = _dotted(toks, k + 1)
                consumed.update(range(k + 1, k2))
                k = k2
                continue
            if low == "getobject":
                u.count("getobject_calls")
            if low in ("response", "server") and _is_member(toks, k + 1, None) and k + 2 < n:
                m = toks[k + 2].text.casefold()
                if m in ("redirect", "transfer", "execute") and (low == "response") == (m == "redirect"):
                    args, end = _args(toks, k + 3)
                    target = None
                    if args:
                        parts = eval_parts(args[0])
                        if parts and parts[0] is not None:
                            lit = parts[0]
                            if len(parts) == 1:
                                target = lit
                            elif "?" in lit or "#" in lit:
                                target = re.split(r"[?#]", lit, 1)[0]
                    u.page_refs.append((m, target or None, t.line))
                    consumed.add(k + 1)
                    consumed.add(k + 2)
                    k += 3
                    continue
            # a name followed by `.member`: a receiver
            if nxt is not None and nxt.kind == "op" and nxt.text == "." and k + 2 < n and toks[k + 2].kind == "id":
                member = toks[k + 2].text.casefold()
                u.members.append((low, member, t.line))
                self.sql_member(u, toks, k + 2, low)
                u.idents.setdefault(low, t.line)
                u.spelling.setdefault(low, t.text)
                k += 1
                continue
            u.idents.setdefault(low, t.line)
            u.spelling.setdefault(low, t.text)
            k += 1
        # With-block members: `.Name` at the start of an expression
        for k, t in enumerate(toks):
            if t.kind == "op" and t.text == "." and k + 1 < n and toks[k + 1].kind == "id" and k not in consumed:
                before = toks[k - 1] if k > 0 else None
                if before is None or before.kind == "op" and before.text not in (")",) or (before.kind == "id" and before.text.casefold() in ("then", "else", "call", "set", "and", "or", "not", "if", "elseif", "in")):
                    if self.with_stack:
                        member = toks[k + 1].text.casefold()
                        subject = self.with_stack[-1]
                        u.members.append((subject, member, toks[k + 1].line))
                        self.sql_member(u, toks, k + 1, subject if isinstance(subject, str) else "")

    def _chain(self, u: Unit, toks: list[Tok], end: int, ty: tuple) -> None:
        """`CreateObject("A.B").Member`"""
        if end + 1 < len(toks) and toks[end].kind == "op" and toks[end].text == "." and toks[end + 1].kind == "id":
            u.members.append((ty, toks[end + 1].text.casefold(), toks[end + 1].line))

    def lookup_text(self, u: Unit):
        """The text of a variable inside a larger expression: only when the variable has exactly one assigned text (with several, which one
        reaches the expression is unknown, so the piece is dynamic)."""
        def look(name: str):
            for scope in (u, self.top):
                texts = scope.texts.get(name)
                if texts:
                    return texts[0] if len(texts) == 1 else None
            return None
        return look

    def alternatives(self, u: Unit, arg: list[Tok]) -> list[list[str | None]]:
        """The possible texts of an argument. A lone variable that was assigned several texts stands for each of them (flow-insensitive, a
        `may` fact); anything else is one text, with variables expanded only when they have exactly one text."""
        if len(arg) == 1 and arg[0].kind == "id":
            name = arg[0].text.casefold()
            for scope in (u, self.top):
                texts = scope.texts.get(name)
                if texts:
                    return [list(t) for t in texts]
        return [eval_parts(arg, self.lookup_text(u))]

    # -- ADO
    def sql_member(self, u: Unit, toks: list[Tok], k: int, recv) -> None:
        """toks[k] is a member name after a dot. `.Execute(sql[, n, options])` and `.Open sql, conn, ...` take SQL text."""
        member = toks[k].text.casefold()
        if member not in ("execute", "open") or recv == "server":
            return
        args, _ = _args(toks, k + 1)
        if not args or not args[0]:
            return
        via = "variable" if len(args[0]) == 1 and args[0][0].kind == "id" else "literal"
        options = args[2 if member == "execute" else 4] if len(args) > (2 if member == "execute" else 4) else []
        is_sp = any((x.kind == "id" and x.text.casefold() in SP_OPTIONS) or (x.kind == "num" and x.text == "4") for x in options) and len(options) <= 3
        alts = self.alternatives(u, args[0])
        if not any(any(p is not None for p in parts) for parts in alts):
            if member == "execute":
                u.count("ado_calls_without_text")
            return
        for parts in alts:
            if not any(p is not None for p in parts):
                continue
            text, dyn = render_sql(parts)
            stripped = text.strip()
            if is_sp and re.fullmatch(r"[\w.\[\]$#]+", stripped):
                u.sql.append(SqlSite("sql_exec", ".".join(p.strip("[]") for p in stripped.split(".")), toks[k].line, via))
            else:
                self.add_sql(u, text, toks[k].line, via, dyn)

    def add_sql(self, u: Unit, text: str, line: int, via: str, dyn: bool) -> None:
        if _first_word(text) not in SQL_VERBS:
            return
        names, skipped = _scan_sql(text)
        if dyn:
            u.count("sql_texts_with_variable_parts")
        if skipped:
            u.count("sql_dynamic_names", skipped)
        u.count("sql_texts")
        for kind, name, _ in names:
            u.sql.append(SqlSite(kind, name, line, via, dyn))

    # -- statements
    def assignment(self, u: Unit, toks: list[Tok], i: int, consumed: set[int], is_set: bool) -> None:
        """`[Set] lhs = rhs` starting at toks[i] (a name, or a leading `.` inside With). Marks the target as consumed (an assignment is not a
        call) and records what it learns: a type, a SQL text, a CommandText or CommandType."""
        if i >= len(toks):
            return
        lead_dot = toks[i].kind == "op" and toks[i].text == "."
        if not lead_dot and toks[i].kind != "id":
            return
        depth, eq = 0, None                                  # the first `=` outside parentheses
        for k in range(i, len(toks)):
            t = toks[k]
            if t.kind == "op":
                if t.text == "(":
                    depth += 1
                elif t.text == ")":
                    depth -= 1
                elif t.text == "=" and depth == 0:
                    eq = k
                    break
        if eq is None:
            return
        lhs, rhs = toks[i:eq], toks[eq + 1:]
        target: tuple[str, str, int] | None = None           # (receiver, member, line) of `recv.member = ...`
        if lead_dot and len(lhs) == 2 and lhs[1].kind == "id":
            subject = self.with_stack[-1] if self.with_stack else None
            target = (subject if isinstance(subject, str) else "", lhs[1].text.casefold(), lhs[1].line)
        elif len(lhs) == 3 and lhs[1].kind == "op" and lhs[1].text == "." and lhs[2].kind == "id" and not lead_dot:
            target = (lhs[0].text.casefold(), lhs[2].text.casefold(), lhs[0].line)
        simple = not lead_dot and (len(lhs) == 1 or (lhs[1].kind == "op" and lhs[1].text == "(" and _group(lhs, 1) == len(lhs)))
        if simple:
            name = lhs[0].text.casefold()
            consumed.add(i)
            if is_set:
                ty = self.rhs_type(rhs)
                if ty is not None:
                    u.assigns.append((name, ty))
            elif len(lhs) == 1:
                self.track_text(u, name, rhs)
        elif target is not None:
            recv, member, line = target
            if member == "commandtext":
                for parts in self.alternatives(u, rhs):
                    if not any(p is not None for p in parts):
                        continue
                    text, dyn = render_sql(parts)
                    stripped = text.strip()
                    if re.fullmatch(r"[A-Za-z_][\w.\[\]$#]*", stripped):
                        u._bare.append((stripped, line, recv))               # a bare name: a procedure only if CommandType says so
                    else:
                        self.add_sql(u, text, line, "commandtext", dyn)
            elif member == "commandtype" and any((x.kind == "id" and x.text.casefold() in SP_OPTIONS) or (x.kind == "num" and x.text == "4") for x in rhs):
                u._sp.add(recv)
        self.scan(u, toks, eq + 1, consumed)
        if not simple:
            self.scan(u, toks[:eq], i, consumed)

    def rhs_type(self, rhs: list[Tok]) -> tuple | None:
        """The type a `Set v = rhs` gives v: a class (New), a ProgID (CreateObject with a literal), late, or unknown. None: Nothing."""
        if not rhs:
            return ("?",)
        first = rhs[0]
        if first.kind == "id":
            low = first.text.casefold()
            if low == "nothing" and len(rhs) == 1:
                return None
            if low == "new" and len(rhs) >= 2 and rhs[1].kind == "id":
                name, _ = _dotted(rhs, 1)
                return ("class", name)
            kidx = 1
            if low in CREATORS and len(rhs) > 3 and _is_member(rhs, 1, "createobject"):
                kidx = 3
            elif low != "createobject":
                return ("?",)
            if len(rhs) > kidx and rhs[kidx].kind == "op" and rhs[kidx].text == "(":
                args, end = _args(rhs, kidx)
                parts = eval_parts(args[0]) if args else [None]
                if end == len(rhs) and args and all(p is not None for p in parts) and "".join(parts).strip():
                    return ("progid", "".join(parts).strip())
                if end == len(rhs):
                    return ("late",)
        return ("?",)

    def track_text(self, u: Unit, name: str, rhs: list[Tok]) -> None:
        """`x = "select ..." & ...` starts a text; `x = x & "..."` extends the latest one."""
        lookup = self.lookup_text(u)
        if rhs and rhs[0].kind == "id" and rhs[0].text.casefold() == name and len(rhs) > 1 and rhs[1].kind == "op" and rhs[1].text in ("&", "+"):
            parts = eval_parts(rhs[2:], lookup)
            texts = u.texts.setdefault(name, [])
            if texts:
                for t in texts:                         # flow-insensitive: the suffix may reach any of the texts the variable can hold
                    t.extend(parts)
            elif any(p is not None for p in parts):
                texts.append([None] + parts)
            return
        parts = eval_parts(rhs, lookup)
        if any(p is not None and not p.isdigit() for p in parts) and (len(parts) > 1 or isinstance(parts[0], str)):
            u.texts.setdefault(name, []).append(parts)
            if len(u.texts[name]) > 12:
                del u.texts[name][:-12]

    def statement(self, toks: list[Tok]) -> None:
        u = self.cur
        self.last_line = toks[-1].line
        i = 0
        mods: list[str] = []
        while i < len(toks) and toks[i].kind == "id" and toks[i].text.casefold() in MODIFIERS and i + 1 < len(toks):
            mods.append(toks[i].text.casefold())
            i += 1
        t0 = toks[i]
        if t0.kind == "label":
            return
        low = t0.text.casefold() if t0.kind == "id" else ""
        consumed: set[int] = set()
        if self.skip_until:
            if low == "end" and i + 1 < len(toks) and toks[i + 1].text.casefold() == self.skip_until:
                self.skip_until = None
            return
        if self.vb6 and self.pre_attribute:
            if self.header_block:
                if low == "end" and len(toks) == 1:
                    self.header_block = False
                return
            if low == "version" and len(toks) >= 2 and toks[1].kind == "num":
                return
            if low == "begin" and len(toks) <= 2:
                self.header_block = True
                return
        if low in SKIP_LINE_STARTS and not (len(toks) > i + 1 and toks[i + 1].kind == "op" and toks[i + 1].text in ("=", ".")):
            if low == "attribute":
                self.attribute(toks, i)
            elif low == "declare":
                self.fm.count("api_declares")
            return
        vis = next((m for m in mods if m in ("public", "private", "friend")), "public")
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if low in ("sub", "function") and nxt is not None and nxt.kind == "id":
            params = self.params(toks, i + 2, consumed)
            self.open_proc(nxt.text, low, vis, t0.line, params, self.return_type(toks, i + 2) if low == "function" else None)
            self.scan(self.cur, toks, i + 2, consumed | {i + 1} | self.type_tokens(toks, i + 2))
            return
        if low == "property" and nxt is not None and nxt.kind == "id" and nxt.text.casefold() in ("get", "let", "set") and i + 2 < len(toks) and toks[i + 2].kind == "id":
            params = self.params(toks, i + 3, consumed)
            self.open_proc(toks[i + 2].text, "property", vis, t0.line, params, self.return_type(toks, i + 3) if nxt.text.casefold() == "get" else None)
            self.scan(self.cur, toks, i + 3, consumed | {i + 2} | self.type_tokens(toks, i + 3))
            return
        if low == "end" and nxt is not None and nxt.kind == "id":
            e = nxt.text.casefold()
            if e in ("sub", "function", "property"):
                self.close_proc(t0.line)
            elif e == "class":
                self.close_proc(t0.line)
                if self.cls is not None:
                    self.cls.end = t0.line
                self.cls = None
            elif e == "with" and self.with_stack:
                self.with_stack.pop()
            return
        if low == "class" and not self.vb6 and nxt is not None and nxt.kind == "id" and len(toks) == i + 2:
            self.close_proc(t0.line - 1)
            ci = ClassInfo(nxt.text, t0.line)
            self.fm.classes.setdefault(nxt.text.casefold(), ci)
            self.cls = ci
            return
        if self.vb6 and low in ("enum", "type") and nxt is not None and nxt.kind == "id" and len(toks) == i + 2:
            self.skip_until = low
            return
        if low == "implements" and nxt is not None and nxt.kind == "id" and self.vb6:
            name, _ = _dotted(toks, i + 1)
            self.fm.implements.append((name, t0.line))
            return
        if low == "with" and nxt is not None:
            rest = toks[i + 1:]
            if len(rest) == 1 and rest[0].kind == "id":
                self.with_stack.append(rest[0].text.casefold())
            else:
                ty = self.rhs_type(rest)
                self.with_stack.append(ty if ty and ty[0] == "progid" else None)
            self.scan(u, toks, i + 1, consumed)
            return
        if low in ("dim", "redim", "const", "static") or (mods and low not in ("sub", "function", "property")):
            start = i + 1 if low in ("dim", "redim", "const", "static") else i
            if low == "redim" and nxt is not None and nxt.kind == "id" and nxt.text.casefold() == "preserve":
                start += 1
            if low == "const":
                names = [part[0] for part in _split_top(toks[start:], {","}) if part and part[0].kind == "id"]
                for nt in names:
                    if u.kind == "proc" or self.cls is None:
                        u.locals.add(nt.text.casefold())
                    elif self.cls is not None:
                        self.cls.fields.setdefault(nt.text.casefold(), nt.line)
                skip = {k for k, t in enumerate(toks) if t in names}
                self.scan(u, toks, start, skip)
                return
            self.declare(u, toks, start, consumed)
            self.scan(u, toks, start, consumed)
            return
        if low == "set" and nxt is not None:
            self.assignment(u, toks, i + 1, consumed, True)
            return
        if low in ("if", "elseif") and self._single_line_if(toks, i):
            return
        if t0.kind == "op" and t0.text == "." and self.with_stack and self._is_assignment(toks, i):
            self.assignment(u, toks, i, consumed, False)
            return
        if t0.kind == "id" and low not in ("call", "if", "for", "while", "do", "select", "case", "else", "elseif", "loop", "next", "wend",
                                           "exit", "on", "end", "then", "goto", "resume", "return", "print", "sub", "function", "erase"):
            if self._is_assignment(toks, i):
                self.assignment(u, toks, i, consumed, False)
                return
        self.scan(u, toks, i, consumed)

    def _single_line_if(self, toks: list[Tok], i: int) -> bool:
        """`If c Then a = 1 Else b = 2` on one line: the condition is scanned, each branch is a statement of its own.
        A block `If c Then` (nothing after Then) is not handled here."""
        depth, then = 0, None
        for k in range(i, len(toks)):
            t = toks[k]
            if t.kind == "op" and t.text in "()":
                depth += 1 if t.text == "(" else -1
            elif t.kind == "id" and depth == 0 and t.text.casefold() == "then":
                then = k
                break
        if then is None or then + 1 >= len(toks):
            return False
        consumed: set[int] = set()
        self.scan(self.cur, toks[:then], i + 1, consumed)
        rest = toks[then + 1:]
        els = next((k for k, t in enumerate(rest) if t.kind == "id" and t.text.casefold() == "else"), None)
        branches = [rest] if els is None else [rest[:els], rest[els + 1:]]
        for b in branches:
            if b:
                self.statement(b)
        return True

    def _is_assignment(self, toks: list[Tok], i: int) -> bool:
        depth = 0
        for k in range(i, len(toks)):
            t = toks[k]
            if t.kind == "op":
                if t.text == "(":
                    depth += 1
                elif t.text == ")":
                    depth -= 1
                elif t.text == "=" and depth == 0:
                    return all(x.kind == "id" or (x.kind == "op" and x.text in ".()") or x.kind in ("num", "str") for x in toks[i:k]) and k > i
                elif t.text in ("<", ">", "<>", "<=", ">=", "&", "+") and depth == 0:
                    return False
            elif t.kind == "id" and depth == 0 and k > i and toks[k - 1].kind == "id":
                return False                                # `foo bar = 1`: a call with an argument expression
        return False

    @staticmethod
    def type_tokens(toks: list[Tok], i: int) -> set[int]:
        """Indices of the `As Type` after the parameter list that starts at toks[i]: a type name is not a call."""
        j = _group(toks, i) if i < len(toks) and toks[i].kind == "op" and toks[i].text == "(" else i
        if j < len(toks) and toks[j].kind == "id" and toks[j].text.casefold() == "as":
            _name, end = _dotted(toks, j + 1)
            return set(range(j, end))
        return set()

    @staticmethod
    def return_type(toks: list[Tok], i: int) -> tuple | None:
        """`As Type` after the parameter list that starts at toks[i] (or right there when there are no parentheses): a class, never a basic type."""
        j = _group(toks, i) if i < len(toks) and toks[i].kind == "op" and toks[i].text == "(" else i
        if j < len(toks) and toks[j].kind == "id" and toks[j].text.casefold() == "as":
            name, _ = _dotted(toks, j + 1)
            if name and name.casefold() not in BUILTIN_TYPES and not (j + 1 < len(toks) and toks[j + 1].kind == "op"):
                return ("class", name)
        return None

    def params(self, toks: list[Tok], i: int, consumed: set[int]) -> list[tuple[str, tuple | None]]:
        if i >= len(toks) or not (toks[i].kind == "op" and toks[i].text == "("):
            return []
        end = _group(toks, i)
        inner = toks[i + 1:end - 1]
        out: list[tuple[str, tuple | None]] = []
        for part in _split_top(inner, {","}):
            part = [t for t in part if not (t.kind == "id" and t.text.casefold() in ("byval", "byref", "optional", "paramarray"))]
            if not part or part[0].kind != "id":
                continue
            ty = None
            for k, t in enumerate(part):
                if t.kind == "id" and t.text.casefold() == "as":
                    tname, _ = _dotted(part, k + 1)
                    if tname and tname.casefold() not in BUILTIN_TYPES:
                        ty = ("class", tname)
                    break
            out.append((part[0].text, ty))
        for q in range(i, end):
            consumed.add(q)
        return out

    def attribute(self, toks: list[Tok], i: int) -> None:
        # Attribute VB_Name = "Foo"   (member attributes `Attribute Foo.VB_UserMemId = 0` have a dot and are ignored)
        self.pre_attribute = False
        if len(toks) >= i + 4 and toks[i + 1].kind == "id" and toks[i + 2].kind == "op" and toks[i + 2].text == "=":
            key = toks[i + 1].text.casefold()
            self.fm.attrs[key] = toks[i + 3].text
            if key == "vb_name" and self.kind == "cls" and self.cls is None:
                self.cls = ClassInfo(toks[i + 3].text, toks[i].line)
                self.fm.classes[toks[i + 3].text.casefold()] = self.cls


def _is_member(toks: list[Tok], k: int, name: str | None) -> bool:
    """toks[k] is a dot and toks[k+1] an identifier (equal to `name` case-insensitively when given)."""
    return (k + 1 < len(toks) and toks[k].kind == "op" and toks[k].text == "." and toks[k + 1].kind == "id"
            and (name is None or toks[k + 1].text.casefold() == name))


def _dotted(toks: list[Tok], k: int) -> tuple[str, int]:
    """`A.B.C` from toks[k]; returns (name, index after it)."""
    parts = []
    while k < len(toks) and toks[k].kind == "id":
        parts.append(toks[k].text)
        if k + 2 < len(toks) and toks[k + 1].kind == "op" and toks[k + 1].text == "." and toks[k + 2].kind == "id":
            k += 2
            continue
        k += 1
        break
    return ".".join(parts), k


def _parse_lines(lines: list[list[Tok]], kind: str) -> FileModel:
    r = _Reader(kind)
    for toks in lines:
        if toks:
            r.statement(toks)
    r.close_proc(r.last_line)
    if r.cls is not None and not r.cls.end:
        r.cls.end = r.last_line
    for u in r.fm.units:
        # a bare-name CommandText is a stored procedure only where the same unit says CommandType = adCmdStoredProc
        if u._bare:
            unknown = 0
            for name, line, recv in u._bare:
                if recv in u._sp:
                    u.sql.append(SqlSite("sql_exec", ".".join(p.strip("[]") for p in name.split(".")), line, "commandtext"))
                else:
                    unknown += 1
            if unknown:
                u.count("commandtext_bare_name_without_type", unknown)
    return r.fm
