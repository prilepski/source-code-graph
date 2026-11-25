"""Facts read from C#, VB.NET source text that codegraph does not report: attributes, and string-literal call sites of iBATIS.

Lexical, not parsed: comments are blanked first so commented-out code is never read. Everything here is a heuristic with a stated
limit: attributes are those on the declaration's own line and on the contiguous attribute lines directly above it; call sites need the
statement id as one complete string literal (a constant, a concatenation or an interpolated string is not followed).
"""
from __future__ import annotations

import re

IBATIS_MARKERS = re.compile(r"\b(?:ISqlMapper|SqlMapper|IBatisNet|SqlBatis|DataMapper|IBatis|MyBatis|ibatis|Mapper\.Instance|SqlSession)\b")
IBATIS_CALLS = ("QueryForObject", "QueryForList", "QueryForMap", "QueryForDictionary", "QueryForPaginatedList", "QueryWithRowDelegate",
                "QueryForMapWithRowDelegate", "QueryForObjectAsync", "QueryForListAsync", "Insert", "Update", "Delete", "selectOne",
                "selectList", "insert", "update", "delete")
_CALL = re.compile(r"\.\s*(" + "|".join(IBATIS_CALLS) + r")\s*(?:<[^>()]*>)?\s*\(\s*(@?\"(?:[^\"\\\\]|\\\\.|\"\")*\")\s*[,)]")
_ATTR_NAME = re.compile(r"[\[<]\s*(?:\w+\s*:\s*)?([A-Za-z_][\w.]*)")


def blank_comments(text: str, language: str) -> str:
    """Replace comments with spaces (keeping newlines) so line numbers stay; strings are left alone."""
    out: list[str] = []
    i, n = 0, len(text)
    vb = language == "vbnet"
    while i < n:
        c = text[i]
        if c == '"':                                       # a string: copy to its end (verbatim and VB use "" as the escape)
            j = i + 1
            while j < n:
                if text[j] == '"':
                    if j + 1 < n and text[j + 1] == '"':
                        j += 2
                        continue
                    break
                if text[j] == "\\" and not vb and text[i - 1:i] != "@":
                    j += 2
                    continue
                if text[j] == "\n" and not (text[i - 1:i] == "@"):
                    break
                j += 1
            out.append(text[i:j + 1])
            i = j + 1
        elif not vb and text.startswith("//", i) or vb and c == "'":
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif not vb and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("".join("\n" if ch == "\n" else " " for ch in text[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def attributes_of(lines: list[str], start_line: int, language: str) -> list[str]:
    """Attribute names on the declaration at `start_line` (1-based): on its own line and on the contiguous attribute lines above it."""
    opener = "<" if language == "vbnet" else "["
    found: list[str] = []
    k = start_line - 1
    if 0 <= k < len(lines):
        line = lines[k].lstrip()
        if line.startswith(opener):                       # `[WebMethod] public int X()` or just the attribute line (codegraph's start)
            found += _names(line, opener)
    j = min(k, len(lines)) - 1
    while j >= 0 and k - j <= 8:
        line = lines[j].strip()
        if line.startswith(opener):
            found += _names(line, opener)
        elif line:
            break
        j -= 1
    out = []
    for name in found:
        short = name.rsplit(".", 1)[-1]
        short = short[:-9] if short.endswith("Attribute") and len(short) > 9 else short
        if short not in out:
            out.append(short)
    return out


def _names(line: str, opener: str) -> list[str]:
    names = []
    for m in re.finditer(r"(?:^|[,\[<])\s*(?:\w+\s*:\s*)?([A-Za-z_][\w.]*)\s*(?:\(|,|\]|>|$)", line.lstrip(opener + " ")):
        names.append(m.group(1))
    return names[:6]


def unquote_cs_vb(literal: str) -> str | None:
    """The value of a complete C# (`"x"`, `@"x"`) or VB (`"x"`) string literal; None for anything that needs evaluation."""
    if literal.startswith("@"):
        return literal[2:-1].replace('""', '"')
    body = literal[1:-1]
    if "\\" in body:
        body = body.replace('\\"', '"').replace("\\\\", "\\")
    return body.replace('""', '"')


def ibatis_calls(text: str, language: str) -> list[tuple[int, str, str]]:
    """(line, api name, statement id) for every iBATIS-style call with a complete string literal first argument, only in files that
    mention an iBATIS type (the call names `Insert`, `Update`, `Delete` are otherwise far too common)."""
    clean = blank_comments(text, language)
    if not IBATIS_MARKERS.search(clean):
        return []
    out = []
    for m in _CALL.finditer(clean):
        value = unquote_cs_vb(m.group(2))
        if value and re.fullmatch(r"[A-Za-z_][\w.\-]*", value):
            out.append((clean.count("\n", 0, m.start(2)) + 1, m.group(1), value))
    return out
