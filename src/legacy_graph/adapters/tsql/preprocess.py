"""Batches and SQLCMD: split a script at `GO` lines, read `:setvar` / `:r`, keep everything else.

`GO` is a client-side batch separator (SSMS, sqlcmd, DacFx), not T-SQL: a line holding only `GO` and an optional repeat count.
SQLCMD directives are removed from the token stream and returned separately; `$(Name)` variables stay as `var` tokens and are
substituted by the scanner when it builds names, so an unresolved variable is known to be unresolved instead of silently wrong.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .lexer import Tok, tokenize

_SETVAR = re.compile(r":setvar\s+(\w+)\s*(.*)$", re.I)
_INCLUDE = re.compile(r":r\s+(.*)$", re.I)


@dataclass
class RawBatch:
    tokens: list[Tok]
    start_line: int
    end_line: int = 0              # last line of the batch (the line before its GO, or the last line of the file)


@dataclass
class Script:
    batches: list[RawBatch] = field(default_factory=list)
    variables: dict[str, str] = field(default_factory=dict)         # from :setvar in this file
    includes: list[tuple[str, int]] = field(default_factory=list)   # (path as written, line)
    clean: bool = True                                              # False: an open comment or string
    tokens: int = 0


def _unquote(v: str) -> str:
    v = v.strip()
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] == '"' else v


def split_script(text: str) -> Script:
    toks, clean = tokenize(text)
    total_lines = text.count("\n") + 1
    s = Script(clean=clean, tokens=len(toks))
    cur: list[Tok] = []
    start = 1
    i, n = 0, len(toks)
    while i < n:
        t = toks[i]
        if t.kind == "cmd":
            if (m := _SETVAR.match(t.text)):
                s.variables[m.group(1)] = _unquote(m.group(2))
            elif (m := _INCLUDE.match(t.text)):
                s.includes.append((_unquote(m.group(1)), t.line))
            i += 1
            continue
        if t.kind == "word" and t.bol and t.text.upper() == "GO":
            j = i + 1
            if j < n and toks[j].kind == "num" and toks[j].line == t.line:
                j += 1
            if j >= n or toks[j].line > t.line:
                if cur:
                    s.batches.append(RawBatch(cur, start, t.line - 1))
                cur, i = [], j
                start = toks[j].line if j < n else t.line + 1
                continue
        if not cur:
            start = t.line
        cur.append(t)
        i += 1
    if cur:
        s.batches.append(RawBatch(cur, start, total_lines))
    return s
