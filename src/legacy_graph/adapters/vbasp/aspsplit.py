"""Split a classic ASP file into server code blocks, directives, includes and the HTML around them.

What IIS does, in the order it does it: `<!--#include file|virtual="..." -->` is resolved first, as text, wherever it appears (inside HTML
comments, inside script blocks and inside VBScript strings and comments too); then `<% ... %>` blocks, `<%= ... %>` expressions,
`<%@ ... %>` directives and `<script runat="server">` blocks run on the server. A block ends at the first `%>`, whether or not that
sits inside a VBScript string. Everything else is HTML, which is passed through; `<%` inside client-side `<script>` is still server code.

Pure text scanning; nothing is evaluated. The HTML view keeps one placeholder character per server block (and every line break) so line
numbers still match the file.
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

MASK = "\x01"
_INCLUDE = re.compile(r"<!--\s*#\s*include\s+(file|virtual)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>\"'][^\s>]*))\s*-->", re.I | re.S)
_SCRIPT_OPEN = re.compile(r"<script\b", re.I)
_OBJECT_OPEN = re.compile(r"<object\b", re.I)
_ATTR = re.compile(r"""([A-Za-z_:][\w:.-]*)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?""", re.S)
_LANG = re.compile(r"""\blanguage\s*=\s*["']?\s*([A-Za-z.]+)""", re.I)
JS_LANGS = {"jscript", "javascript", "jscript.encode", "ecmascript"}


@dataclass
class Block:
    text: str
    line: int                 # physical line of the first character of `text`
    kind: str                 # "code" (<% %>), "expr" (<%= %>) or "script" (<script runat=server>)
    lang: str                 # "vbscript" or "jscript" (other languages are kept as written, lower case)


@dataclass
class Include:
    how: str                  # "file", "virtual" or "script_src" (<script runat=server src=...>)
    path: str
    line: int
    dynamic: bool             # the path contains a server block: it cannot be known statically
    in_code: bool             # the directive sits inside a server code block (IIS still processes it)


@dataclass
class ServerObject:
    id: str | None
    progid: str | None
    classid: str | None
    scope: str | None
    line: int


@dataclass
class Page:
    blocks: list[Block] = field(default_factory=list)
    includes: list[Include] = field(default_factory=list)
    objects: list[ServerObject] = field(default_factory=list)
    directives: dict[str, str] = field(default_factory=dict)
    language: str = "vbscript"
    html: str = ""                         # the HTML view: server blocks masked, line breaks kept
    unterminated: int = 0                  # `<%` without `%>` (the rest of the file is taken as code)
    client_scripts: int = 0


def attrs(tag: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _ATTR.finditer(tag):
        k = m.group(1).casefold()
        if k not in out:
            out[k] = next((g for g in m.groups()[1:] if g is not None), "")
    return out


def _tag_end(text: str, i: int) -> int:
    """Index of the `>` that closes the tag opening at i (skipping `<% ... %>` and quoted values), or -1."""
    n, quote = len(text), ""
    while i < n:
        c = text[i]
        if quote:
            if c == quote:
                quote = ""
            elif text.startswith("<%", i):
                j = text.find("%>", i + 2)
                i = n if j == -1 else j + 1
        elif c in "\"'":
            quote = c
        elif text.startswith("<%", i):
            j = text.find("%>", i + 2)
            if j == -1:
                return -1
            i = j + 1
        elif c == ">":
            return i
        i += 1
    return -1


def split(text: str) -> Page:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    nl = [m.start() for m in re.finditer("\n", text)]
    line_of = lambda off: bisect.bisect_left(nl, off) + 1
    page = Page()
    html: list[str] = []
    code_ranges: list[tuple[int, int]] = []
    i, n = 0, len(text)
    emitted = 0                                    # text[:emitted] has been copied to the HTML view or masked

    def mask(upto: int) -> None:
        """Account for text[emitted:upto] as a server block in the HTML view (placeholder plus its line breaks)."""
        nonlocal emitted
        html.append(MASK + "\n" * text.count("\n", emitted, upto))
        emitted = upto

    def pass_html(upto: int) -> None:
        nonlocal emitted
        html.append(text[emitted:upto])
        emitted = upto

    while i < n:
        j = text.find("<", i)
        if j == -1:
            break
        if text.startswith("<%", j):
            end = text.find("%>", j + 2)
            if end == -1:
                end, stop = n, n
                page.unterminated += 1
            else:
                stop = end + 2
            body = text[j + 2:end]
            pass_html(j)
            code_ranges.append((j, stop))
            if body.startswith("@"):
                for k, v in attrs(body[1:]).items():
                    page.directives.setdefault(k, v)
            elif body.startswith("="):
                page.blocks.append(Block(body[1:], line_of(j + 3), "expr", page.language))
            else:
                page.blocks.append(Block(body, line_of(j + 2), "code", page.language))
            mask(stop)
            i = stop
            continue
        m = _SCRIPT_OPEN.match(text, j)
        if m:
            gt = _tag_end(text, j + 7)
            if gt == -1:
                i = j + 1
                continue
            ta = attrs(text[j + 7:gt])
            close = re.compile(r"</script\s*>", re.I).search(text, gt + 1)
            body_end = close.start() if close else n
            stop = close.end() if close else n
            if ta.get("runat", "").casefold() == "server":
                lm = _LANG.search(text[j:gt])
                lang = (lm.group(1).casefold() if lm else page.language)
                pass_html(j)
                code_ranges.append((j, stop))
                if "src" in ta:
                    src = ta["src"]
                    page.includes.append(Include("script_src", src, line_of(j), "<%" in src, False))
                page.blocks.append(Block(text[gt + 1:body_end], line_of(gt + 1), "script", "jscript" if lang in JS_LANGS else lang))
                mask(stop)
                i = stop
                continue
            page.client_scripts += 1
            i = gt + 1                              # a client-side script: its text is HTML to us (`<%` inside is still found)
            continue
        m = _OBJECT_OPEN.match(text, j)
        if m:
            gt = _tag_end(text, j + 7)
            if gt != -1:
                ta = attrs(text[j + 7:gt])
                if ta.get("runat", "").casefold() == "server":
                    cid = ta.get("classid")
                    page.objects.append(ServerObject(ta.get("id"), ta.get("progid"), cid, ta.get("scope"), line_of(j)))
        i = j + 1
    pass_html(n)
    page.html = "".join(html)
    for m in _INCLUDE.finditer(text):
        raw = next((g for g in m.groups()[1:] if g is not None), "")
        a = m.start()
        in_code = any(lo <= a < hi for lo, hi in code_ranges)
        page.includes.append(Include(m.group(1).casefold(), raw.strip(), line_of(a), "<%" in raw or "%>" in raw, in_code))
    page.includes.sort(key=lambda inc: inc.line)
    lang = (page.directives.get("language") or "").casefold()
    if lang:
        page.language = "jscript" if lang in JS_LANGS else lang
        # blocks seen before the directive (it is normally first) take the page language unless a script tag said otherwise
        for b in page.blocks:
            if b.kind != "script":
                b.lang = page.language
    return page
