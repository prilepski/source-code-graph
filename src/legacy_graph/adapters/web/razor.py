"""Razor views (`.cshtml`, `.vbhtml`): `@model`, `@inherits`, `@using`, `Layout`, partial views, child actions, and the MVC conventions.

Nothing is evaluated. A literal first argument is read; an expression is not (`Html.Partial(name)` is counted as dynamic). Views are tied to their
controller only by the convention `Views/<Controller>/<View>.cshtml` -> `<Controller>Controller`, at a lower confidence, and only when the linker
finds such a type.
"""
from __future__ import annotations

import posixpath
import re

from ... import ids
from ..refs import CONF_SUFFIX, Resolution, line_of
from . import markup
from .emit import Emitter

_COMMENT = re.compile(r"@\*.*?\*@", re.S)
_MODEL = re.compile(r"(?m)^[ \t]*@(model|inherits)[ \t]+([^\n]+?)[ \t]*;?[ \t]*$")
_USING = re.compile(r"(?m)^[ \t]*@using[ \t]+([A-Za-z_][\w.]*)[ \t]*;?[ \t]*$")
_LAYOUT = re.compile(r"""(?m)(?:^|[{;])[ \t]*Layout[ \t]*=[ \t]*(?:"([^"\n]*)"|null\b)""")
_PARTIAL = re.compile(r"""\bHtml\s*\.\s*(?:Render)?Partial(?:Async)?\s*\(\s*(@?"[^"\n]*"|[^,)\n]*)""")
_RENDERPAGE = re.compile(r"""\bRenderPage\s*\(\s*(@?"[^"\n]*"|[^,)\n]*)""")
_ACTION = re.compile(r"""\bHtml\s*\.\s*(?:Render)?Action(?:Async)?\s*\(\s*"([^"\n]+)"\s*(?:,\s*(?:"([^"\n]+)"|[^,)\n]*))?([^;\n]{0,160})""")
_BUNDLE = re.compile(r"\b(?:Scripts|Styles)\s*\.\s*Render\b|\b(?:Script|Style)\s*\.\s*(?:Require|Include)\b")
_TOKEN = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_NOT_TYPES = {"dynamic", "object", "string", "int", "long", "short", "bool", "byte", "char", "decimal", "double", "float", "void", "var",
              "ienumerable", "ilist", "list", "icollection", "ienumerator", "dictionary", "idictionary", "iqueryable", "nullable", "task",
              "keyvaluepair", "tuple", "array", "hashset", "ihtmlstring", "mvchtmlstring", "action", "func", "datetime", "guid", "type"}
NEUTRAL_VIEW_FOLDERS = {"shared", "displaytemplates", "editortemplates", "definitiontemplates", "web.config"}
MAX_TYPES_PER_DIRECTIVE = 4


def _views_root(path: str) -> tuple[str, str]:
    """`Areas/Blog/Views/Home/Index.cshtml` -> (`Areas/Blog/Views`, `Home`); ('', '') when the file is not under a `Views` directory."""
    segs = path.split("/")
    for i in range(len(segs) - 2, -1, -1):
        if segs[i].lower() == "views":
            folder = segs[i + 1] if i + 2 < len(segs) else ""
            return "/".join(segs[:i + 1]), folder
    return "", ""


def _view_candidates(path: str, name: str) -> list[tuple[str, float]]:
    """Where a view engine looks for `name`, in order, with the confidence of each place: the controller's folder and `Shared` are MVC's own search
    locations (0.9); the view's own directory (0.8) and the `Views` root (0.7, a convention of modular CMS view engines such as Orchard's) are not."""
    root, folder = _views_root(path)
    here = posixpath.dirname(path)
    stem = name if re.search(r"\.(?:cshtml|vbhtml)$", name, re.I) else None
    exts = [""] if stem else [".cshtml", ".vbhtml"]
    out: list[tuple[str, float]] = []
    for ext in exts:
        n = name + ext
        if root:
            if folder:
                out.append((f"{root}/{folder}/{n}", 0.9))
            out.append((f"{root}/Shared/{n}", 0.9))
        out.append((posixpath.join(here, n) if here else n, 0.8))
        if root:
            out.append((f"{root}/{n}", 0.7))
    return out


def resolve_view(em: Emitter, path: str, name: str) -> Resolution:
    """A view name by the MVC search order: the controller's folder, `Shared`, then the file's own directory and the `Views` root; the first existing file wins
    (that is what the view engine does). Explicit paths (`~/Views/x.cshtml`, `../Shared/x`) go through the ordinary resolver."""
    if name.startswith(("~", "/")) or "/" in name and name.startswith("."):
        full = name if re.search(r"\.(?:cshtml|vbhtml)$", name, re.I) else name + ".cshtml"
        return em.rs.resolve(path, full)
    for cand, conf in _view_candidates(path, name):
        hit = em.rs.exists(posixpath.normpath(cand))
        if hit:
            return Resolution("found", hit, conf, "view search order", clean=name)
    hits = em.rs.suffix(f"Views/Shared/{name}.cshtml") + em.rs.suffix(f"Views/Shared/{name}.vbhtml")
    if len(hits) == 1:
        return Resolution("found", hits[0], CONF_SUFFIX, "unique Shared view elsewhere in the repository", clean=name)
    if len(hits) > 1:
        return Resolution("ambiguous", candidates=hits[:10], how="several Shared views of that name", clean=name)
    return Resolution("missing", how="no such view", clean=name)


def _types(text: str) -> list[str]:
    text = re.sub(r"//.*", "", text)
    out: list[str] = []
    for t in _TOKEN.findall(text):
        if t.lower() in _NOT_TYPES or t.startswith(markup.FRAMEWORK_PREFIXES):
            continue
        if t not in out:
            out.append(t)
    return out[:MAX_TYPES_PER_DIRECTIVE]


def scan_razor(em: Emitter, path: str, text: str, lines: list[str]) -> None:
    b = em.b
    src_id = ids.file_id(b.repo, path)
    text = markup.blank(_COMMENT, text)
    usings = sorted({m.group(1) for m in _USING.finditer(text)})
    b.count("usings", len(usings))
    for m in _MODEL.finditer(text):
        kind = "view_model" if m.group(1) == "model" else "view_inherits"
        line = line_of(text, m.start(2))
        names = _types(m.group(2))
        if not names:
            b.count("model_framework_or_dynamic")
        for t in names:
            b.count(kind)
            b.unres(src_id, t, kind, path, line, usings=usings)
    for m in _LAYOUT.finditer(text):
        if m.group(1):
            em.ref(path, lines, m.group(1), line_of(text, m.start(1)), "INCLUDES", "layout", "regex")
    for m in _PARTIAL.finditer(text):
        line = line_of(text, m.start())
        if _commented(text, m.start()):
            continue
        arg = m.group(1).strip()
        if not arg.startswith(('"', '@"')):
            b.count("refs_partial")
            b.count("refs_dynamic")
            b.count("partials_dynamic")
            b.unres(src_id, arg or "?", "unexpanded_variable", path, line)
            continue
        name = arg.lstrip("@").strip('"')
        r = resolve_view(em, path, name)
        em.ref(path, lines, name, line, "INCLUDES", "partial", "regex", resolution=r)
    for m in _RENDERPAGE.finditer(text):
        if _commented(text, m.start()):
            continue
        arg = m.group(1).strip()
        if arg.startswith(('"', '@"')):
            em.ref(path, lines, arg.lstrip("@").strip('"'), line_of(text, m.start()), "INCLUDES", "partial", "regex")
    root, folder = _views_root(path)
    for m in _ACTION.finditer(text):
        if _commented(text, m.start()):
            continue
        action, controller = m.group(1), m.group(2)
        area = re.search(r"""\barea\s*=\s*"([^"]*)""", m.group(3) or "")
        if not controller:
            controller = folder if folder and folder.lower() not in NEUTRAL_VIEW_FOLDERS else ""
        if not controller or re.fullmatch(r"\W*", controller):
            b.count("actions_without_controller")
            continue
        b.count("actions")
        b.unres(src_id, f"{controller}Controller.{action}", "mvc_action", path, line_of(text, m.start()),
                controller=controller, action=action, area=area.group(1) if area else "")
    n = len(_BUNDLE.findall(text))
    if n:
        b.count("bundle_references", n)
    if folder and folder.lower() not in NEUTRAL_VIEW_FOLDERS and not posixpath.basename(path).startswith("_"):
        b.count("views_with_controller_candidate")
        b.unres(src_id, f"{folder}Controller", "mvc_controller", path, 1, controller=folder)
    markup.scan_tags(em, path, markup.literalize(text), lines)


def _commented(text: str, pos: int) -> bool:
    """True when the match sits after a `//` on its own line (a commented-out call)."""
    start = max(text.rfind("\n", 0, pos) + 1, pos - 400)
    return re.search(r"(?<![:\w\"'])//", text[start:pos]) is not None
