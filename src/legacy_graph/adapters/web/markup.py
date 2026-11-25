"""Markup: HTML-ish tags (all page types), Web Forms directives and server controls (`.aspx`, `.ascx`, `.master`).

Tags come from the standard library's lenient `HTMLParser` (it never fails on bad markup in the way an XML parser does; ASP.NET and Razor pages are
not well-formed). `<%@ ... %>` directives are read with a regular expression and every attribute name is matched case-insensitively. Expressions
(`<%= %>`, `<%# %>`, `@Model.X`) are never evaluated: an attribute that contains one is `dynamic`, except for a lone string literal handed to a path helper
(`ResolveUrl("~/a.js")`, `Url.Content("~/a.js")`), which is the same as writing the literal.
"""
from __future__ import annotations

import posixpath
import re
from html.parser import HTMLParser

from ... import ids
from ..refs import iter_directives, line_of
from . import styles
from .emit import Emitter

_ATTR = re.compile(r"""([A-Za-z_][\w:.\-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>%]{1,1000}))""")
_SERVER_COMMENT = re.compile(r"<%--.*?--%>", re.S)
_SSI = re.compile(r"""^\s*#include\s+(file|virtual)\s*=\s*["']([^"']+)["']""", re.I)
_IDENT = re.compile(r"^[A-Za-z_]\w*$")
FRAMEWORK_PREFIXES = ("System.", "Microsoft.")
MAX_DIRECTIVES = 500
LINK_TAGS = {"a": "href", "area": "href", "form": "action", "iframe": "src", "frame": "src"}


# `src="<%= ResolveUrl("~/a.js") %>"` and `href="@Url.Content("~/a.css")"` nest double quotes, which no HTML tokenizer survives. A lone string literal handed to a
# path helper is the same as the literal itself, so it is replaced by it (on the same line) before the tags are read; anything else stays an expression.
_HELPER_SERVER = re.compile(r"""<%[=#:]\s*(?:Page\.)?(?:ResolveUrl|ResolveClientUrl)\(\s*(?:"([^"\n<>]*)"|'([^'\n<>]*)')\s*\)\s*;?\s*%>""")
_HELPER_RAZOR = re.compile(r"""@\(?\s*(?:Url\.Content|Href|VirtualPathUtility\.ToAbsolute)\(\s*(?:"([^"\n<>]*)"|'([^'\n<>]*)')\s*\)\s*\)?""")


def literalize(text: str) -> str:
    sub = lambda m: m.group(1) if m.group(1) is not None else m.group(2)
    return _HELPER_RAZOR.sub(sub, _HELPER_SERVER.sub(sub, text))


def normalize(text: str) -> str:
    """LF line endings and no BOM: every line number and snippet is taken from this form."""
    return text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")


def blank(pattern: re.Pattern, text: str) -> str:
    """Replace every match by spaces, keeping the newlines, so that offsets and line numbers do not move."""
    return pattern.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


class TagCollector(HTMLParser):
    """Start tags with their line, raw text and attributes; the text of inline `<script>` and `<style>` blocks; comments."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tags: list[tuple[str, list[tuple[str, str | None]], int, str]] = []
        self.blocks: list[tuple[str, int, str, dict]] = []             # (tag, line of the first character, content, attributes)
        self.comments: list[tuple[int, str]] = []
        self._open: tuple[str, int, dict] | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        line = self.getpos()[0]
        self.tags.append((tag, attrs, line, self.get_starttag_text() or ""))
        if tag in ("script", "style"):
            self._open, self._buf = (tag, line, {k: (v or "") for k, v in attrs}), []

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, attrs, self.getpos()[0], self.get_starttag_text() or ""))

    def handle_data(self, data):
        if self._open is not None:
            if not self._buf:
                self._open = (self._open[0], self.getpos()[0], self._open[2])
            self._buf.append(data)

    def handle_endtag(self, tag):
        if self._open is not None and tag == self._open[0]:
            self.blocks.append((tag, self._open[1], "".join(self._buf), self._open[2]))
            self._open, self._buf = None, []

    def handle_comment(self, data):
        self.comments.append((self.getpos()[0], data))

    def unknown_decl(self, data):                                       # `<![CDATA[`, conditional comment markers: nothing to read
        pass


def attr_line(raw: str, name: str, tag_line: int) -> int:
    """The line of an attribute inside a (possibly multi-line) start tag."""
    m = re.search(r"(?<![\w:.\-])" + re.escape(name) + r"\s*=", raw, re.I)
    return tag_line + (raw.count("\n", 0, m.start()) if m else 0)


def parse_tags(text: str) -> TagCollector:
    p = TagCollector()
    p.feed(text)
    p.close()
    return p


def directive_attrs(body: str) -> dict[str, tuple[str, int]]:
    """`Inherits="A.B" CodeBehind='x.cs'` -> {"inherits": ("A.B", offset), ...}; names are case-insensitive, the first spelling of a name wins."""
    out: dict[str, tuple[str, int]] = {}
    for m in _ATTR.finditer(body):
        v = m.group(2) if m.group(2) is not None else m.group(3) if m.group(3) is not None else m.group(4)
        out.setdefault(m.group(1).lower(), (v, m.start()))
    return out


# --------------------------------------------------------------------------------------------------------------------------------------
def scan_tags(em: Emitter, path: str, text: str, lines: list[str], controls: dict | None = None, inline_code: str = "",
              user_controls: set | None = None) -> dict:
    """References in the tags of one page: scripts, style sheets, links, server-side includes, server-control event handlers and custom controls.
    `controls`: tag prefix -> namespaces, from the page's `<%@ Register %>` directives. Returns counts for the page."""
    b = em.b
    src_id = ids.file_id(b.repo, path)
    parsed = parse_tags(text)
    base = posixpath.dirname(path)
    server_code = inline_code + "\n".join(c for t, _, c, a in parsed.blocks if t == "script" and a.get("runat", "").lower() == "server")
    seen_types: set[str] = set()
    for tag, attrs, line, raw in parsed.tags:
        ad = {k: (v or "") for k, v in attrs}
        if tag == "script":
            if ad.get("runat", "").lower() == "server":
                b.count("server_script_blocks")
            elif ad.get("src"):
                em.ref(path, lines, ad["src"], attr_line(raw, "src", line), "IMPORTS", "script")
            continue
        if tag == "link":
            href, rel, typ = ad.get("href"), ad.get("rel", "").lower(), ad.get("type", "").lower()
            if href and ("stylesheet" in rel or "import" in rel or typ == "text/css" or re.search(r"\.(?:css|less|scss)(?:[?#]|$)", href, re.I)):
                em.ref(path, lines, href, attr_line(raw, "href", line), "IMPORTS", "stylesheet")
            continue
        if tag in LINK_TAGS and ad.get(LINK_TAGS[tag]):
            _link(em, path, lines, ad[LINK_TAGS[tag]], attr_line(raw, LINK_TAGS[tag], line))
        if ad.get("runat", "").lower() == "server":
            b.count("server_controls")
            prefix = tag.split(":", 1)[0] if ":" in tag else ""
            for name, value in ad.items():
                server_event = name.startswith("on") and len(name) > 2 and not name.startswith("onclient") and (prefix or name.startswith("onserver"))
                if not server_event:
                    continue
                handler = value.strip()
                if not _IDENT.match(handler):
                    if handler:
                        b.count("handlers_not_a_name")
                    continue
                b.count("handlers")
                if re.search(r"\b" + re.escape(handler) + r"\s*\(", server_code) and re.search(
                        r"\b(?:void|Sub|Function)\s+" + re.escape(handler) + r"\b", server_code, re.I):
                    b.count("handlers_inline")
                    continue
                b.unres(src_id, handler, "page_handler", path, attr_line(raw, name, line), event=name)
            if prefix and prefix != "asp" and controls and prefix in controls and (prefix, tag.split(":", 1)[1]) not in (user_controls or ()):
                spelled = raw[1:1 + len(tag)] if raw[1:1 + len(tag)].lower() == tag else tag          # the parser lower-cases tag names; type names have a case
                cname = spelled.split(":", 1)[1]
                if (prefix, cname.lower()) not in seen_types:
                    seen_types.add((prefix, cname.lower()))
                    b.count("custom_controls")
                    # several `<%@ Register TagPrefix="dnn" Namespace=...%>` may share a prefix: the control is in whichever of the namespaces has that type
                    b.unres(src_id, f"{controls[prefix][0]}.{cname}", "page_control", path, line, name=cname, namespaces=controls[prefix])
            elif prefix == "asp":
                b.count("framework_controls")
    for line, data in parsed.comments:
        m = _SSI.match(data)
        if m:
            raw_ref = m.group(2)
            em.ref(path, lines, raw_ref, line + data[:m.start(2)].count("\n"), "INCLUDES", "include", "regex")
    for tag, line, content, attrs in parsed.blocks:
        if tag == "style" and content.strip():
            styles.scan_css_text(em, path, content, lines, line, ".css")
    return {"tags": len(parsed.tags)}


def _link(em: Emitter, path: str, lines: list[str], href: str, line: int) -> None:
    """`<a href>`, `<form action>`, frames: an edge only when the target is a repository file; everything else is counted, never listed."""
    b = em.b
    b.count("links")
    r = em.rs.resolve(path, href)
    if r.status == "found" and not re.search(r"\.(?:css|js|png|gif|jpe?g|ico|svg|woff2?|ttf|eot)$", r.path, re.I):
        em.ref(path, lines, href, line, "CALLS", "link", cap=0.9, resolution=r)
    elif r.status == "external":
        b.count("links_external")
    elif r.status in ("missing", "ambiguous"):
        b.count("links_unresolved")


# --------------------------------------------------------------------------------------------------------------------------------------
def scan_webforms(em: Emitter, path: str, text: str, lines: list[str]) -> None:
    """`.aspx`, `.ascx`, `.master`: directives first, then the tags."""
    b = em.b
    src_id = ids.file_id(b.repo, path)
    text = literalize(blank(_SERVER_COMMENT, text))
    controls: dict[str, list[str]] = {}
    user_controls: set[tuple[str, str]] = set()
    found, truncated = iter_directives(text, limit=MAX_DIRECTIVES)
    if truncated:
        b.error(path, f"more than {MAX_DIRECTIVES} directives, the rest were not read")
    for m in found:
        kind = m[0].lower()
        attrs = directive_attrs(m[1])

        def at(name: str, m=m, attrs=attrs) -> int:
            return line_of(text, m[2] + attrs[name][1])

        if kind in ("page", "control", "master"):
            b.count(f"directive_{kind}")
            behind = attrs.get("codebehind") or attrs.get("codefile") or attrs.get("src")
            behind_path = ""
            if behind:
                key = "codebehind" if "codebehind" in attrs else "codefile" if "codefile" in attrs else "src"
                r = em.ref(path, lines, behind[0], at(key), "IMPORTS", "codebehind", "regex", cap=0.95, base_dir=posixpath.dirname(path), roots=False)
                behind_path = r.path or ""
            inh = attrs.get("inherits")
            if inh and inh[0].strip():
                tname = inh[0].split(",")[0].strip()
                if tname.startswith(FRAMEWORK_PREFIXES):
                    b.count("inherits_framework")
                else:
                    b.count("inherits")
                    b.unres(src_id, tname, "page_inherits", path, at("inherits"), codebehind=behind_path)
            mp = attrs.get("masterpagefile")
            if mp and mp[0].strip():
                em.ref(path, lines, mp[0], at("masterpagefile"), "INCLUDES", "master", "regex")
        elif kind == "register":
            src = attrs.get("src")
            prefix = attrs.get("tagprefix", ("", 0))[0].lower()
            if src and src[0].strip():
                em.ref(path, lines, src[0], at("src"), "INCLUDES", "usercontrol", "regex")
                if prefix and attrs.get("tagname"):
                    user_controls.add((prefix, attrs["tagname"][0].strip().lower()))           # `<dnn:Label>` is this .ascx, whatever namespaces `dnn` also names
            elif prefix and attrs.get("namespace"):
                if attrs["namespace"][0].strip() not in controls.setdefault(prefix, []):
                    controls[prefix].append(attrs["namespace"][0].strip())
                b.count("registered_namespaces")
        elif kind in ("reference", "mastertype", "previouspagetype"):
            for key in ("virtualpath", "page", "control"):
                if key in attrs and attrs[key][0].strip():
                    em.ref(path, lines, attrs[key][0], at(key), "INCLUDES", "reference", "regex")
        elif kind == "import":
            b.count("imports")
    scan_tags(em, path, text, lines, controls, user_controls=user_controls)
