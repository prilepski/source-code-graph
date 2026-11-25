"""Style sheets (`.css`, `.less`, `.scss`): `@import` (and Sass `@use` / `@forward`) and `url()` references to repository files.

Comments are blanked first (`/* */`, and `//` in Less and Sass). `@import "x"` of a missing file is listed (`missing_file`); `url()` of a missing file is
only counted (images and fonts are often built or deployed, not committed). Less and Sass names without an extension are completed the way the
compilers do (`x.less`; `x.scss`, `_x.scss`, `x/_index.scss`); if two candidates exist the import is ambiguous, not picked.
"""
from __future__ import annotations

import posixpath
import re

from ..refs import Resolution, line_of
from .emit import Emitter

_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT = re.compile(r"(?m)(?<![:\w\"'(/\\])//[^\n]*")
_IMPORT = re.compile(r"""@(import|use|forward)\b((?:"[^"\n]{0,1000}"|'[^'\n]{0,1000}'|[^;{}\n"']){0,4000}(?:\n(?:"[^"\n]{0,1000}"|'[^'\n]{0,1000}'|[^;{}\n"']){0,4000})?)""", re.I)
_QUOTED = re.compile(r"""["']([^"'\n]{1,1000})["']""")
_URL = re.compile(r"""\burl\(\s*(?:"([^"\n]{0,1000})"|'([^'\n]{0,1000})'|([^)\s"']{1,1000}))\s*\)""", re.I)
_URL_BARE = re.compile(r"""^\s*url\(""", re.I)
_PLAIN_SCRIPTLIKE = re.compile(r"\.(?:css|less|scss|sass)$", re.I)
MAX_NAMES_PER_STATEMENT = 50
SKIP_URL = re.compile(r"^(?:data:|#|about:|%23)", re.I)


def _blank(text: str, ext: str) -> str:
    def blank(m: re.Match) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))
    text = _BLOCK_COMMENT.sub(blank, text)
    if ext in (".less", ".scss", ".sass"):
        text = _LINE_COMMENT.sub(blank, text)
    return text


def _import_candidates(name: str, ext: str) -> list[str]:
    if _PLAIN_SCRIPTLIKE.search(name):
        out = [name]
        if ext == ".scss" and not name.lower().endswith(".css"):
            d, f = posixpath.split(name)
            out.append(posixpath.join(d, "_" + f))
        return out
    if ext == ".less":
        return [name + ".less", name + ".css", name]
    if ext in (".scss", ".sass"):
        d, f = posixpath.split(name)
        return [name + ".scss", posixpath.join(d, "_" + f + ".scss"), name + ".css", posixpath.join(name, "_index.scss"), posixpath.join(name, "index.scss")]
    return [name]


def scan_css_text(em: Emitter, path: str, text: str, lines: list[str], first_line: int, ext: str) -> None:
    """`first_line`: the line of `text`'s first character within the file (a `<style>` block inside a page starts later than line 1)."""
    b = em.b
    text = _blank(text, ext)
    import_spans: list[tuple[int, int]] = []
    for m in _IMPORT.finditer(text):
        import_spans.append((m.start(), m.end()))
        line = first_line + line_of(text, m.start()) - 1
        stmt = m.group(2)
        names = [q for q in _QUOTED.findall(stmt)] if _QUOTED.search(stmt) else []
        urls = [u[0] or u[1] or u[2] for u in _URL.findall(stmt)]
        names = ([n for n in names if n not in urls] + urls)[:MAX_NAMES_PER_STATEMENT]
        if m.group(1).lower() in ("use", "forward"):
            names = names[:1]
        for name in names:
            name = name.strip()
            if not name or name.startswith("@") or "@{" in name or "#{" in name or "$" in name:
                b.count("refs_stylesheet")
                b.count("refs_dynamic")
                b.unres(_src_id(em, path), name or "?", "unexpanded_variable", path, line)
                continue
            _import(em, path, lines, name, line, ext)
    for m in _URL.finditer(text):
        if any(s <= m.start() < e for s, e in import_spans):
            continue
        ref = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if not ref or SKIP_URL.match(ref):
            continue
        line = first_line + line_of(text, m.start()) - 1
        em.ref(path, lines, ref, line, "IMPORTS", "url", "regex", listed=False)


def _src_id(em: Emitter, path: str) -> str:
    from ... import ids
    return ids.file_id(em.b.repo, path)


def _import(em: Emitter, path: str, lines: list[str], name: str, line: int, ext: str) -> None:
    base = posixpath.dirname(path)
    first = em.rs.resolve(path, name)
    if first.status in ("external", "dynamic", "ignored") or name.startswith(("~", "/")):
        em.ref(path, lines, name, line, "IMPORTS", "stylesheet", "regex", resolution=first)
        return
    hits: list[str] = []
    for cand in _import_candidates(name, ext):
        r = em.rs.resolve(path, cand)
        if r.status == "found" and r.path not in hits and r.path != path:
            hits.append(r.path)
    if len(hits) == 1:
        em.ref(path, lines, name, line, "IMPORTS", "stylesheet", "regex", resolution=Resolution("found", hits[0], 1.0, "relative", clean=name))
    elif len(hits) > 1:
        em.ref(path, lines, name, line, "IMPORTS", "stylesheet", "regex", resolution=Resolution("ambiguous", candidates=hits, clean=name))
    else:
        em.ref(path, lines, name, line, "IMPORTS", "stylesheet", "regex", resolution=Resolution("missing", how="no such file", clean=name))


def scan_styles(em: Emitter, path: str, text: str, lines: list[str]) -> None:
    scan_css_text(em, path, text, lines, 1, posixpath.splitext(path)[1].lower())
