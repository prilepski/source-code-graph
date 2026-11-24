"""Parameter types of a C# or VB.NET method, read from its declaration in the source.

codegraph does not report signatures for C# or VB, and overloads are common (about a quarter of the methods of a real code base share
a qualified name with a sibling), so identifying `Mail.SendMail` is not enough. The declaration is found from the node's start line:
the first `name(` at or after it, the balanced parameter list, the type of each parameter. Anything that cannot be read gives None and
the caller falls back to a line-number suffix. Nothing is executed or compiled.
"""
from __future__ import annotations

import re

MAX_SCAN_LINES = 12
_CS_MODS = re.compile(r"^(?:\[[^\]]*\]\s*)*(?:(?:this|ref|out|in|params|readonly|scoped)\s+)*")
_VB_MODS = re.compile(r"^(?:<[^>]*>\s*)*(?:(?:ByVal|ByRef|Optional|ParamArray)\s+)*", re.I)


def _balanced(text: str, start: int) -> str | None:
    """Text between the parenthesis at `start` and its match (None when unbalanced)."""
    depth, i = 0, start
    in_str = None
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == in_str:
                in_str = None
            elif ch == "\\" and in_str == '"' and False:
                i += 1
        elif ch in "\"'":
            in_str = ch
        elif ch in "([{<" and ch != "<":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
        i += 1
    return None


def _split_top(params: str) -> list[str]:
    out, cur, depth, quote = [], [], 0, None
    for ch in params:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "(<[{":
            depth += 1
        elif ch in ")>]}":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0 and not quote:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        out.append("".join(cur))
    return out


def _norm(t: str) -> str:
    t = re.sub(r"\s+", " ", t.strip())
    t = re.sub(r"\s*([<>,\[\]?().])\s*", r"\1", t)
    return t


def _cs_type(param: str) -> str | None:
    p = re.sub(r"\s*=\s*.*$", "", param.strip(), flags=re.S)           # default value
    p = _CS_MODS.sub("", p).strip()
    m = re.match(r"^(.*\S)\s+([@\w]+)$", p, re.S)
    t = _norm(m.group(1)) if m else _norm(p)
    return t if t and not (t[0].isdigit() or t[0] in "\"'-") else None          # a value, not a type: this was a call, not a declaration


def _vb_type(param: str) -> str | None:
    p = _VB_MODS.sub("", param.strip()).strip()
    p = re.sub(r"\s*=\s*.*$", "", p, flags=re.S)
    m = re.search(r"^(\w+)\s*(\(\s*\))?\s+As\s+(.+)$", p, re.I | re.S)
    return _norm(m.group(3)) + ("()" if m.group(2) else "") if m else None


def parameter_types(lines: list[str], start_line: int, name: str, language: str) -> list[str] | None:
    """Parameter types of the declaration of `name` that starts at or just after `start_line` (1-based), or None."""
    chunk = "\n".join(lines[start_line - 1:start_line - 1 + MAX_SCAN_LINES])
    m = re.search(r"(?<![\w.])" + re.escape(name) + r"\s*(?:<[^>(]*>)?\s*\(", chunk) if language == "csharp" else \
        re.search(r"(?<![\w.])" + re.escape(name) + r"\s*(?:\(\s*Of\s[^)]*\)\s*)?\(", chunk, re.I)
    if not m:
        return None
    inner = _balanced(chunk, m.end() - 1)
    if inner is None:
        return None
    conv = _cs_type if language == "csharp" else _vb_type
    types = []
    for p in _split_top(inner):
        t = conv(p)
        if not t:
            return None
        types.append(t)
    return types


def signature_text(name: str, types: list[str]) -> str:
    return f"{name}({','.join(types)})"
