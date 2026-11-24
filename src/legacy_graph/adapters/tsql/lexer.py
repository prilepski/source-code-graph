"""T-SQL tokenizer: comments and strings are single tokens, so nothing inside them is ever mistaken for code.

Token = (kind, text, line, bol)
  kind: word | bracket | dquote | string | num | var | punct | cmd
  text: words as written; bracket/dquote/string without their quotes (`]]`, `""`, `''` unescaped); var as `$(Name)`; cmd = the raw
        SQLCMD line (`:r file.sql`).
  line: 1-based line where the token starts; bol: first token on its line (comments do not count as tokens).
Block comments nest in T-SQL. An unterminated string or comment runs to the end of the text, like the server would complain
later; the scanner treats such a batch as degraded.
"""
from __future__ import annotations

import re
from typing import NamedTuple


class Tok(NamedTuple):
    kind: str
    text: str
    line: int
    bol: bool


_MASTER = re.compile(
    r"""(?P<ws>[ \t\r\f\v﻿]+)
      | (?P<nl>\n)
      | (?P<lc>--[^\n]*)
      | (?P<bc>/\*)
      | (?P<str>[Nn]?'(?:[^']|'')*')
      | (?P<br>\[(?:[^\]]|\]\])*\])
      | (?P<dq>"(?:[^"]|"")*")
      | (?P<var>\$\([A-Za-z_]\w*\))
      | (?P<word>(?:[#@]{1,2}|\$)?[^\W\d][\w$#@]*|[#@]{1,2}\d[\w$#@]*)
      | (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+)
      | (?P<unterm>[Nn]?'[^\n]*)
      | (?P<punct>.)""",
    re.X | re.S,
)
_CMD = re.compile(r"[ \t]*:(?:setvar|r|on\s+error|connect|out|ed|quit|exit|reset|list|listvar|error|perftrace|help|serverlist|xml|!!)\b[^\n]*", re.I)


def tokenize(text: str) -> tuple[list[Tok], bool]:
    """Return (tokens, clean). `clean` is False when a comment or string was left open."""
    toks: list[Tok] = []
    append = toks.append
    pos, n, line, bol, clean = 0, len(text), 1, True, True
    match = _MASTER.match
    while pos < n:
        m = match(text, pos)
        kind = m.lastgroup
        end = m.end()
        if kind == "ws":
            pass
        elif kind == "nl":
            line += 1
            bol = True
        elif kind == "lc":
            pass
        elif kind == "bc":
            depth, i = 1, end
            while depth and i < n:
                a, b = text.find("/*", i), text.find("*/", i)
                if b < 0:
                    clean, i, depth = False, n, 0
                elif 0 <= a < b:
                    depth, i = depth + 1, a + 2
                else:
                    depth, i = depth - 1, b + 2
            if depth:
                clean = False                                   # still open when the text ended
            line += text.count("\n", pos, i)
            end = i
        elif kind == "str":
            raw = m.group()
            body = raw[raw.index("'") + 1:-1].replace("''", "'")
            append(Tok("string", body, line, bol))
            bol = False
            line += raw.count("\n")
        elif kind == "unterm":
            clean = False
            append(Tok("string", m.group()[m.group().index("'") + 1:], line, bol))
            bol = False
        elif kind == "br":
            raw = m.group()
            append(Tok("bracket", raw[1:-1].replace("]]", "]"), line, bol))
            bol = False
            line += raw.count("\n")
        elif kind == "dq":
            raw = m.group()
            append(Tok("dquote", raw[1:-1].replace('""', '"'), line, bol))
            bol = False
            line += raw.count("\n")
        elif kind == "punct" and bol and m.group() == ":" and (c := _CMD.match(text, pos)):
            append(Tok("cmd", c.group().strip(), line, True))
            bol = False
            end = c.end()
        else:
            append(Tok(kind if kind in ("word", "num", "var") else "punct", m.group(), line, bol))
            bol = False
        pos = end
    return toks, clean
