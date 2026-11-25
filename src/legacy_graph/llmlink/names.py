"""Name handling for candidate generation: normalisation, tokens, how a reference text and an interface entry are parsed, specificity.

Pure functions, no I/O. The rules are deliberately simple and explainable: every candidate carries the rule that proposed it.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field

from .. import ids, progids

_BRACKETS = re.compile(r"[\[\]\"'`]")
_SEPARATORS = re.compile(r"[\s_\-$#@~]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_GENERICS = re.compile(r"`\d+|<[^<>]*>")
_STRING_LITERAL = re.compile(r'"([^"]*)"')
# type prefixes that SQL and VB naming conventions add to the same name (usp_SaveOrder, tblOrders, vw_OrderSummary, clsQuote)
_PREFIXES = ("usp", "sp", "proc", "fn", "udf", "tbl", "vw", "view", "cls", "frm", "mod")

# Tokens that carry no identity on their own. A name made only of these (GetUser, Utils, DataManager) is low-specificity.
GENERIC_TOKENS = frozenset("""get set put add remove delete del update upd insert ins save load find list item items data info user users util utils
utility utilities helper helpers common base manager service services main index default test tests name names id ids value values type types
object obj class record records result results process run execute exec handler factory config settings log logger error errors temp tmp new
check validate create read write query select proc sp usp fn tbl vw dbo sys app application general global misc shared lib library module code
page pages file files text string str number num date time status state count total all any one""".split())


def strip_brackets(s: str) -> str:
    return _BRACKETS.sub("", s).strip()


def norm(s: str) -> str:
    """Case-folded, brackets, quotes, underscores, hyphens, spaces and `$` removed: `Orders_Archive`, `[ordersArchive]` and `Orders Archive` match."""
    return _SEPARATORS.sub("", strip_brackets(s)).casefold()


def strip_prefix(n: str) -> str:
    """Drop one conventional type prefix from a normalised name (`usp` + `saveorder`), only when something of substance is left."""
    for p in _PREFIXES:
        if n.startswith(p) and len(n) - len(p) >= 4:
            return n[len(p):]
    return n


def tokens(s: str) -> list[str]:
    """Lower-case words of a name: camelCase, underscores, dots and digits split (`GetOrderLines_v2` -> get, order, lines, v, 2). Order kept."""
    out: list[str] = []
    for part in re.split(r"[\s_\-.$/\\:]+", strip_brackets(_GENERICS.sub("", s))):
        out.extend(t.casefold() for t in _CAMEL.findall(part))
    return [t for t in out if t]


def content_tokens(s: str) -> list[str]:
    """Tokens that can identify something: at least three characters, not generic, not a bare number."""
    return [t for t in tokens(s) if len(t) >= 3 and t not in GENERIC_TOKENS and not t.isdigit()]


@dataclass(frozen=True)
class Parsed:
    """A name in the form every matching rule works on."""
    raw: str                                   # the text as written
    name: str                                  # the last part (the object, class, procedure, statement, file)
    qualifiers: tuple[str, ...] = ()           # the parts before it, outermost first, case-folded and stripped of brackets
    hint_literals: tuple[str, ...] = ()        # string literals found in an expression (late-bound names, includes built from variables)
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def n(self) -> str:
        return norm(self.name)

    @property
    def n_noprefix(self) -> str:
        return strip_prefix(self.n)

    @property
    def qualified(self) -> str:
        return ".".join((*self.qualifiers, self.name)) if self.qualifiers else self.name


def _split_keep_case(text: str) -> list[str]:
    """Split a dotted SQL name on dots outside [brackets] and "quotes", keeping the case (the words of `OrderArchive` are needed)."""
    parts, cur, depth, quote = [], "", 0, False
    for ch in text:
        if ch == '"':
            quote = not quote
        elif ch == "[" and not quote:
            depth += 1
        elif ch == "]" and not quote:
            depth = max(0, depth - 1)
        if ch == "." and depth == 0 and not quote:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return [strip_brackets(p) for p in parts]


def parse_sql(text: str) -> Parsed:
    parts = [p for p in _split_keep_case(text) if p != ""]
    if not parts:
        return Parsed(text, "")
    extra = {}
    if len(parts) >= 3:
        extra["database"] = parts[-3].casefold()
    if len(parts) >= 2:
        extra["schema"] = parts[-2].casefold()
    return Parsed(text, parts[-1], tuple(p.casefold() for p in parts[:-1]), extra=extra)


def parse_dotted(text: str) -> Parsed:
    t = strip_brackets(_GENERICS.sub("", text))
    parts = [p.strip() for p in t.split(".") if p.strip()]
    if not parts:
        return Parsed(text, "")
    return Parsed(text, parts[-1], tuple(p.casefold() for p in parts[:-1]))


def parse_progid(text: str) -> Parsed:
    t = strip_brackets(text)
    base = progids.strip_version(t) or t                     # Lib.Class.1 and Lib.Class are the same component
    parts = [p for p in base.split(".") if p]
    if not parts:
        return Parsed(text, "")
    return Parsed(text, parts[-1], tuple(p.casefold() for p in parts[:-1]), extra={"version_stripped": base != t})


def parse_path(text: str) -> Parsed:
    t = strip_brackets(text).replace("\\", "/")
    lits = tuple(x for x in _STRING_LITERAL.findall(text) if x)
    base = posixpath.basename(t)
    return Parsed(text, base, tuple(p.casefold() for p in posixpath.dirname(t).split("/") if p and p not in (".", "..")), lits)


def parse_expression(text: str) -> Parsed:
    """A late-bound name: a variable, or an expression with string literals (`"Acme." & kind`). The literals are the only usable hints; a bare
    variable name has none."""
    lits = tuple(x.strip() for x in _STRING_LITERAL.findall(text) if x.strip())
    return Parsed(text, "", (), lits)


def parse_reference(kind: str, family: str, text: str) -> Parsed:
    if kind == "late_bound_createobject":
        return parse_expression(text)
    if kind == "unexpanded_include":
        return parse_path(text)
    if family == "sql":
        return parse_sql(text)
    if family == "com":
        return parse_progid(text)
    if family == "include":
        return parse_path(text)
    return parse_dotted(text)                                 # ibatis (`Namespace.Statement`), type (`Ns.Type`)


def parse_entry(family: str, label: str, name: str, key: str, props: dict, file: str | None) -> Parsed:
    """An interface entry (a node) in the same form as a reference, so the two compare part by part."""
    if family == "sql":
        # sql ids are `<db>.<schema>.<name>` after the prefix and already normalised
        body = key.split(":", 1)[1] if ":" in key else key
        p = ids.split_sql_name(body)
        extra = {"database": p[-3]} if len(p) >= 3 else {}
        if len(p) >= 2:
            extra["schema"] = p[-2]
        return Parsed(name, name, tuple(x for x in p[:-1] if x), extra=extra)
    if family == "com":
        pid = str(props.get("progid") or props.get("typename") or name)
        return parse_progid(pid)
    if family == "include":
        return parse_path(file.split("/", 1)[1] if file and "/" in file else (file or name))
    if family == "ibatis":
        ns = str(props.get("namespace") or "")
        return Parsed(name, name, tuple(x.casefold() for x in ns.split(".") if x))
    fqn = str(props.get("fqn") or name)
    return parse_dotted(fqn)


def is_low_specificity(p: Parsed, min_length: int, extra_names: frozenset[str] | tuple[str, ...] = (), common_in_solutions: int = 0,
                       common_threshold: int = 3) -> str | None:
    """Why a name is too common to be proposed without corroboration, or None. Kinds of reasons: too_short, listed, generic_words, common."""
    n = p.n
    if not n:
        return None
    nn = p.n_noprefix
    if len(nn) < min_length:
        return "too_short"
    if n in extra_names or nn in extra_names:
        return "listed"
    toks = tokens(p.name)
    if toks and all(t in GENERIC_TOKENS or t.isdigit() for t in toks):
        return "generic_words"
    if common_in_solutions >= common_threshold:
        return "common"
    return None
