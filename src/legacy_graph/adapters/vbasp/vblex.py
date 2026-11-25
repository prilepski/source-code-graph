"""Lexer for VBScript and VB6: comments, strings, line continuations, statement separators, labels.

Pure lexical work, like the T-SQL lexer: nothing is evaluated. The output is a list of logical lines (a line is a statement; `:` ends a
statement, a trailing ` _` continues one), each a list of tokens with the physical line number they started on. VBScript is
case-insensitive, so callers compare identifiers case-folded.

Token kinds: `id` (identifier or keyword, `[bracketed]` names included), `str` (decoded string value), `num`, `date` (`#...#`), `op`
(punctuation and operators; `&H1F` hex numbers are `num`), `label` (an identifier followed by an immediate `:` at the start of a
line). Nothing here raises: an unterminated string ends at the end of its line, like VB does.
"""
from __future__ import annotations

from typing import NamedTuple


class Tok(NamedTuple):
    kind: str
    text: str
    line: int


_IDSTART = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_IDCHARS = _IDSTART | set("0123456789")
_DIGITS = set("0123456789")
_HEX = set("0123456789abcdefABCDEF")
_TWO = {"<>", "<=", ">=", ":="}


def _skip_ws_to_eol(text: str, i: int) -> int | None:
    """If only blanks follow before a line end, the index of that line end; otherwise None."""
    n = len(text)
    while i < n and text[i] in " \t\r\f\v":
        i += 1
    return i if i >= n or text[i] == "\n" else None


def tokenize(text: str, first_line: int = 1) -> list[list[Tok]]:
    """Logical lines of tokens. `first_line` numbers the first physical line of `text`."""
    lines: list[list[Tok]] = []
    cur: list[Tok] = []
    line = first_line
    line_start_tok = True                      # no token yet on this physical line (for labels)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    i, n = 0, len(text)

    def flush() -> None:
        nonlocal cur
        if cur:
            lines.append(cur)
            cur = []

    while i < n:
        c = text[i]
        if c == "\n":
            flush()
            line += 1
            i += 1
            line_start_tok = True
            continue
        if c in " \t\f\v":
            i += 1
            continue
        if c == "'":                                        # comment to the end of the line
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "_" and (i == 0 or text[i - 1] in " \t") and (j := _skip_ws_to_eol(text, i + 1)) is not None:
            # line continuation: the logical line goes on at the next physical line
            if j < n:
                line += 1
                i = j + 1
            else:
                i = j
            continue
        if c == '"':
            j, buf = i + 1, []
            while j < n and text[j] != "\n":
                if text[j] == '"':
                    if j + 1 < n and text[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(text[j])
                j += 1
            cur.append(Tok("str", "".join(buf), line))
            i = j + 1 if j < n and text[j] == '"' else j
            line_start_tok = False
            continue
        if c in _IDSTART:
            j = i + 1
            while j < n and text[j] in _IDCHARS:
                j += 1
            word = text[i:j]
            if j < n and text[j] == "$":                    # Left$, Mid$ ...: the type character is part of the name
                word += "$"
                j += 1
            if word.casefold() == "rem" and not cur and (j >= n or text[j] in " \t\n"):    # `Rem` comment statement
                while j < n and text[j] != "\n":
                    j += 1
                i = j
                continue
            if line_start_tok and not cur and j < n and text[j] == ":" and not (j + 1 < n and text[j + 1] == "="):
                cur.append(Tok("label", word, line))        # `ErrHandler:` is a label, not a call
                i = j + 1
                line_start_tok = False
                continue
            cur.append(Tok("id", word, line))
            i = j
            line_start_tok = False
            continue
        if c == "[":                                        # [reserved word] used as a name
            j = text.find("]", i)
            k = text.find("\n", i)
            if j != -1 and (k == -1 or j < k):
                cur.append(Tok("id", text[i + 1:j], line))
                i = j + 1
                line_start_tok = False
                continue
        if c in _DIGITS or (c == "." and i + 1 < n and text[i + 1] in _DIGITS and (not cur or cur[-1].kind == "op")):
            j = i
            while j < n and (text[j] in _DIGITS or text[j] == "."):
                j += 1
            if j < n and text[j] in "eE" and j + 1 < n and (text[j + 1] in _DIGITS or text[j + 1] in "+-"):
                j += 2
                while j < n and text[j] in _DIGITS:
                    j += 1
            cur.append(Tok("num", text[i:j], line))
            i = j
            line_start_tok = False
            continue
        if c == "&" and i + 2 < n and text[i + 1] in "hHoO" and text[i + 2] in _HEX:
            j = i + 2
            while j < n and text[j] in _HEX:
                j += 1
            if j < n and text[j] == "&":
                j += 1
            cur.append(Tok("num", text[i:j], line))
            i = j
            line_start_tok = False
            continue
        if c == "#":
            j = text.find("#", i + 1)
            k = text.find("\n", i)
            if j != -1 and (k == -1 or j < k) and j - i <= 40:
                cur.append(Tok("date", text[i:j + 1], line))
                i = j + 1
                line_start_tok = False
                continue
        two = text[i:i + 2]
        if c == ":" and two != ":=":                        # statement separator
            flush()
            i += 1
            line_start_tok = False
            continue
        if two in _TWO:
            cur.append(Tok("op", two, line))
            i += 2
        else:
            cur.append(Tok("op", c, line))
            i += 1
        line_start_tok = False
    flush()
    return lines
