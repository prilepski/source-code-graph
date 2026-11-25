"""Resolution of file references found in markup, styles, templates and scripts (shared by the web, generators and pipeline adapters).

A reference is text: `../js/app.js`, `~/Scripts/jquery.js`, `/css/site.css`, `$(Build.SourcesDirectory)/db/schema.sql`. It resolves to a repository
file, or it does not; it is never guessed. The outcome is one of

    found      exactly one repository file (case-insensitive: these files were written on Windows)
    external   an http(s)/ftp URL, a protocol-relative `//host/...` URL or another scheme: counted by host, not resolved
    dynamic    the text is built at run time (`<%= x %>`, `@Model.Path`, `$(Var)`, `${{ x }}`, `%VAR%`): reported as `unexpanded_variable`
    missing    a path that no repository file matches (a generated or deployed file, a typo, a file that was never committed)
    ambiguous  several repository files match and nothing says which one is meant
    ignored    an anchor, `javascript:`, `mailto:`, `data:`, an empty value

Root-relative references (`~/x`, `/x`) start at the root of the web application. When the page belongs to a project (the project-build adapter's
`MEMBER_OF_PROJECT` edges) that is the project directory; otherwise the candidates are the page's own ancestor directories, and then a repository-wide
suffix match. Each step is accepted only when it names exactly one file, and the confidence says how the file was found.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

# confidence of a resolved reference by how it was found
CONF_RELATIVE = 1.0          # relative to the referencing file
CONF_PROJECT_ROOT = 0.95     # `~/x` from the directory of the project that owns the page
CONF_SITE_ROOT = 0.85        # `/x` from the project directory (the site root is usually, not always, the project directory)
CONF_ANCESTOR = 0.8          # `~/x` found under exactly one ancestor directory of the page
CONF_SUFFIX = 0.6            # `~/x` or a bare name found as a unique path suffix in the repository

_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*):")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_DYNAMIC = re.compile(r"<%|%>|@\s*[A-Za-z(]|\$\(|\$\{|\$\w|\{\{|\{%|#\{|%[A-Za-z_][A-Za-z0-9_.]*%|\^\{|\[\[")
_NOT_A_FILE = {"javascript", "mailto", "tel", "data", "about", "sms", "skype", "callto", "blob", "cid"}
# an expression whose only content is one string literal passed to a path helper is a literal reference (`Url.Content("~/x.js")`)
_HELPER = re.compile(r"""^\s*(?:<%[=#:]?\s*|@\(?\s*)?(?:ResolveUrl|ResolveClientUrl|Url\.Content|Url\.Action|Href|VirtualPathUtility\.ToAbsolute|Server\.MapPath|Page\.ResolveUrl|Page\.ResolveClientUrl)
                      \(\s*(?:@?"([^"]*)"|'([^']*)')\s*\)\s*(?:;|\s)*(?:%>)?\s*$""", re.X)


@dataclass
class Resolution:
    status: str
    path: str | None = None
    confidence: float = 0.0
    how: str = ""
    candidates: list[str] = field(default_factory=list)
    host: str = ""              # external: the host name, for the counts
    clean: str = ""             # the reference as resolved (helper removed, query and fragment cut)


def unwrap_helper(ref: str) -> str:
    """`<%= ResolveUrl("~/a.js") %>` and `@Url.Content("~/a.js")` name `~/a.js`; any other expression is returned unchanged."""
    m = _HELPER.match(ref)
    return (m.group(1) if m.group(1) is not None else m.group(2)) if m else ref


def cut(ref: str) -> str:
    """Drop the query string and the fragment (`a.js?v=3`, `a.css#x`)."""
    for ch in "?#":
        i = ref.find(ch)
        if i >= 0:
            ref = ref[:i]
    return ref


def host_of(ref: str) -> str:
    try:
        return (urlsplit(ref if "://" in ref else "http:" + ref).hostname or "").lower()
    except ValueError:
        return ""


class Resolver:
    """Resolve references against the repository's file list. `members` maps a file path to the directories of the projects that contain it."""

    def __init__(self, paths: list[str], members: dict[str, list[str]] | None = None, root_vars: tuple[str, ...] = ()):
        self.lower = {p.lower(): p for p in paths}
        self.members = members or {}
        self.root_vars = tuple(v.lower() for v in root_vars)         # `$(Build.SourcesDirectory)` and the like: the repository root
        self._suffix: dict[str, list[str]] = {}
        self._dirs: set[str] | None = None

    # ------------------------------------------------------------------ helpers
    def exists(self, path: str) -> str | None:
        return self.lower.get(path.lower())

    def suffix(self, ref: str) -> list[str]:
        ref = ref.strip().replace("\\", "/").lstrip("/").lower()
        if not ref:
            return []
        hit = self._suffix.get(ref)
        if hit is None:
            hit = sorted(p for low, p in self.lower.items() if low == ref or low.endswith("/" + ref))
            self._suffix[ref] = hit
        return hit

    def project_dirs(self, src: str) -> list[str]:
        return self.members.get(src, [])

    # ------------------------------------------------------------------ main entry
    def resolve(self, src: str, ref: str, base_dir: str | None = None, roots: bool = True) -> Resolution:
        """`src`: the referencing file (repository-relative). `base_dir`: what relative references start from (default: the directory of `src`)."""
        raw = ref
        ref = unwrap_helper(ref.strip())
        if not ref or ref.startswith("#"):
            return Resolution("ignored", clean=ref)
        scheme = _SCHEME.match(ref)
        if scheme and len(scheme.group(1)) > 1 and not _DRIVE.match(ref):
            if scheme.group(1).lower() in _NOT_A_FILE:
                return Resolution("ignored", clean=ref)
            if scheme.group(1).lower() in ("http", "https", "ftp", "ftps", "file", "ws", "wss"):
                return Resolution("external", host=host_of(ref), clean=ref)
            return Resolution("ignored", clean=ref)
        if ref.startswith("//") and not ref.startswith("///"):
            return Resolution("external", host=host_of(ref), clean=ref)
        stripped = self._strip_root_var(ref)
        if stripped is not None:
            ref, anchored = stripped, True
        else:
            anchored = False
        if _DYNAMIC.search(ref):
            return Resolution("dynamic", clean=raw)
        ref = cut(ref).replace("\\", "/").strip()
        if not ref:
            return Resolution("ignored", clean=raw)
        if _DRIVE.match(ref) or ref.startswith("//") or ref.startswith("\\\\"):
            return Resolution("missing", how="absolute path outside the repository", clean=ref)
        base = posixpath.dirname(src) if base_dir is None else base_dir
        if anchored:                                              # `$(Build.SourcesDirectory)/x`: from the repository root
            return self._from_root(ref.lstrip("/"), "", "repository root variable", src, CONF_PROJECT_ROOT, False)
        if roots and (ref.startswith("~/") or ref == "~"):
            return self._root_relative(src, ref[2:], CONF_PROJECT_ROOT)
        if roots and ref.startswith("/"):
            return self._root_relative(src, ref.lstrip("/"), CONF_SITE_ROOT)
        if ref.startswith("/"):
            return Resolution("missing", how="root-relative path", clean=ref)
        joined = posixpath.normpath(posixpath.join(base, ref)) if base else posixpath.normpath(ref)
        if joined == ".." or joined.startswith("../"):
            return Resolution("missing", how="outside the repository", clean=ref)
        hit = self.exists(joined)
        if hit:
            return Resolution("found", hit, CONF_RELATIVE, "relative", clean=ref)
        return Resolution("missing", how="no such file", clean=ref)

    def _strip_root_var(self, ref: str) -> str | None:
        low = ref.lower()
        for v in self.root_vars:
            if low.startswith(v):
                return ref[len(v):].lstrip("/\\")
        return None

    def _from_root(self, rel: str, root: str, how: str, src: str, conf: float, fall_back: bool = True) -> Resolution:
        joined = posixpath.normpath(posixpath.join(root, rel)) if root else posixpath.normpath(rel)
        if joined.startswith(".."):
            return Resolution("missing", how="outside the repository", clean=rel)
        hit = self.exists(joined)
        if hit:
            return Resolution("found", hit, conf, how, clean=rel)
        if not fall_back:
            return Resolution("missing", how="no such file", clean=rel)
        return self._search(src, rel)

    def _root_relative(self, src: str, rel: str, conf: float) -> Resolution:
        rel = posixpath.normpath(rel) if rel else ""
        if not rel or rel == "." or rel.startswith(".."):
            return Resolution("missing", how="no such file", clean=rel)
        for d in self.project_dirs(src):                           # the application root is the owning project's directory
            hit = self.exists(posixpath.join(d, rel) if d else rel)
            if hit:
                return Resolution("found", hit, conf, "project directory", clean=rel)
        return self._search(src, rel)

    def _search(self, src: str, rel: str) -> Resolution:
        """No project root matched: the page's own ancestor directories, then a unique path suffix in the repository."""
        found: list[str] = []
        d = posixpath.dirname(src)
        while True:
            hit = self.exists(posixpath.join(d, rel) if d else rel)
            if hit and hit not in found:
                found.append(hit)
            if not d:
                break
            d = posixpath.dirname(d)
        if len(found) == 1:
            return Resolution("found", found[0], CONF_ANCESTOR, "ancestor directory", clean=rel)
        if len(found) > 1:
            return Resolution("ambiguous", candidates=found, how="several ancestor directories", clean=rel)
        hits = self.suffix(rel)
        if len(hits) == 1:
            return Resolution("found", hits[0], CONF_SUFFIX, "unique path suffix", clean=rel)
        if len(hits) > 1:
            return Resolution("ambiguous", candidates=hits[:10], how="several files end with that path", clean=rel)
        return Resolution("missing", how="no such file", clean=rel)


def iter_directives(text: str, opener: str = "<%@", closer: str = "%>", limit: int = 500) -> tuple[list[tuple[str, str, int]], bool]:
    """(name, attribute text, offset of the attribute text) of each `<%@ Name ... %>` (T4: opener `<#@`, closer `#>`), and whether the limit cut the list.

    One forward pass: a file of unclosed directives costs no more than a closed one (a regular expression that looks for the close from every opener is quadratic)."""
    head = re.compile(re.escape(opener) + r"\s*([A-Za-z]{1,40})")
    out: list[tuple[str, str, int]] = []
    pos = 0
    while True:
        m = head.search(text, pos)
        if m is None:
            return out, False
        end = text.find(closer, m.end())
        if end < 0:
            return out, False                                           # nothing after this point can close it either
        if len(out) >= limit:
            return out, True
        out.append((m.group(1), text[m.end():end], m.end()))
        pos = end + len(closer)


def line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def project_dirs_by_file(members: dict[str, list[str]], repo: str) -> dict[str, list[str]]:
    """The project-build adapter's membership (file path -> project ids) as file path -> project directories."""
    out: dict[str, list[str]] = {}
    prefix = f"project:{repo}/"
    for path, pids in members.items():
        dirs = []
        for pid in pids:
            if pid.startswith(prefix):
                d = posixpath.dirname(pid[len(prefix):])
                if d not in dirs:
                    dirs.append(d)
        if dirs:
            out[path] = dirs
    return out
