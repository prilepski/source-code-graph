"""vb6-asp adapter driver.

    python -I -m legacy_graph.adapters.vbasp --repo-name NAME --repo-path DIR --out DIR [--files-from nodes.jsonl] [--projects-from DIR]

Reads classic ASP (`.asp`, `.asa`, `.inc` and any file a page includes), VBScript (`.vbs`) and VB6 (`.vbp` projects with their `.cls` and
`.bas` members). Pure Python, lexical, nothing is executed or fetched; a file that cannot be read is an error record, never a guess.
What this adapter cannot settle alone (a ProgID that a VB6 class may implement, SQL object names) is written to `unresolved.jsonl` for the
link stage (`linkers/com.py`, `linkers/adosql.py`). See designs/legacy-code-graph-design-and-plan.md, Phase 7.
"""
from __future__ import annotations

import argparse
import json
import posixpath
import re
import sys
from collections import defaultdict, deque
from pathlib import Path

from ... import ids, progids
from ...jsonl import write_jsonl
from .. import vb6
from ..xmlfiles.adapter import load_files
from ..xmlfiles.base import Builder
from . import aspsplit, resolve, vbparse

PRODUCER = "vb6-asp@1.0"
ASP_EXT = {".asp", ".asa", ".inc"}
VB_EXT = {".cls", ".bas"}
UNSUPPORTED_VB6 = {".frm", ".ctl", ".dob", ".dsr", ".pag"}
MAX_SOURCE = 8 * 1024 * 1024
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_FORM = re.compile(r"<form\b([^>]*)>", re.I | re.S)
_SCRIPT = re.compile(r"<script\b([^>]*)>", re.I | re.S)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


class VbBuilder(Builder):
    producer = PRODUCER


def _norm(url: str) -> str:
    return url.strip().replace("\\", "/")


def resolve_virtual(b: Builder, from_path: str, ref: str) -> tuple[str, str | None, float]:
    """A site-root-relative path (`/inc/x.asp`): the site root is unknown, so find files whose path ends with it. One match is taken; several
    are narrowed to those whose root prefix is an ancestor of the file that refers to it; still several is ambiguous. Never guessed."""
    ref = _norm(ref).lstrip("/")
    cands = b.find_suffix(ref)
    if not cands:
        return "missing", None, 0.0
    if len(cands) == 1:
        return "ok", cands[0], 0.9
    here = posixpath.dirname(from_path).lower() + "/"
    near = [c for c in cands if here.startswith(c[:len(c) - len(ref)].lower())]
    if len(near) == 1:
        return "ok", near[0], 0.8
    return "ambiguous", None, 0.0


def resolve_url(b: Builder, from_path: str, url: str) -> tuple[str, str | None, float]:
    """(status, path, confidence): status is ok | none (nothing to follow) | external | dynamic | missing | ambiguous."""
    url = _norm(url)
    if aspsplit.MASK in url or "<%" in url:
        return "dynamic", None, 0.0
    if not url or url.startswith("#"):
        return "none", None, 0.0
    if _SCHEME.match(url) or url.startswith("//"):
        return "external", None, 0.0
    url = re.split(r"[?#]", url, 1)[0]
    if not url:
        return "none", None, 0.0
    if url.startswith("/"):
        return resolve_virtual(b, from_path, url)
    found = b.find(posixpath.dirname(from_path), url)
    return ("ok", found, 0.9) if found else ("missing", None, 0.0)


class AspFile:
    def __init__(self, path: str):
        self.path = path
        self.page: aspsplit.Page | None = None
        self.fm: vbparse.FileModel | None = None
        self.includes: list[tuple[aspsplit.Include, str, float, str]] = []   # (directive, resolved path, confidence, evidence class)
        self.include_issues: list[tuple[str, aspsplit.Include]] = []         # (unresolved kind, directive)
        self.role = "page"
        self.node = ""
        self.parsed = False


class Run:
    def __init__(self, repo: str, repo_path: Path, files_from: Path | None, projects_from: Path | None):
        paths, origins, known = load_files(repo_path, files_from)
        self.repo = repo
        self.b = VbBuilder(repo, repo_path, paths, origins, known)
        self.paths = paths
        self.project_nodes = self._project_nodes(projects_from)
        self.asp: dict[str, AspFile] = {}
        self.stats = self.b.stats
        self.sources: dict[str, resolve.Source] = {}               # ASP, VBScript files: path -> Source
        self.results = resolve.Results()
        self.unit_info: list[tuple[resolve.Source, int]] = []

    # ---- inputs
    def _project_nodes(self, d: Path | None) -> set[str] | None:
        if d is None or not (Path(d) / "nodes.jsonl").is_file():
            return None
        out = set()
        with open(Path(d) / "nodes.jsonl", encoding="utf-8") as f:
            for line in f:
                rec = json.loads(line)
                if rec.get("label") == "Project":
                    out.add(rec["id"])
        return out

    def vendor(self, path: str) -> bool:
        return self.b.origins.get(path) == "vendor"

    # ---- ASP
    def run_asp(self) -> None:
        b = self.b
        queue = deque(p for p in self.paths if posixpath.splitext(p)[1].lower() in ASP_EXT and not self.vendor(p))
        seen = set(queue)
        while queue:
            path = queue.popleft()
            af = self.asp[path] = AspFile(path)
            self.parse_asp(af)
            for _inc, target, _conf, _cls in af.includes:
                if target not in seen:
                    seen.add(target)
                    if self.vendor(target):
                        self.asp[target] = AspFile(target)
                        self.stats["vendor_includes_not_parsed"] = self.stats.get("vendor_includes_not_parsed", 0) + 1
                    else:
                        queue.append(target)
        included = {t for af in self.asp.values() for _i, t, _c, _k in af.includes}
        requested = self.request_targets()
        for path, af in self.asp.items():
            ext = posixpath.splitext(path)[1].lower()
            # a file some page includes is an include, unless some page also sends requests to it (redirect, transfer, form action):
            # then it is served as a page too (QuickerSite's default.asp is included by index.asp and posted to by forms)
            af.role = "include" if (ext == ".inc" or (path in included and path not in requested)) else "page"
            af.node = ids.aspinc_id(self.repo, path) if af.role == "include" else ids.asp_id(self.repo, path)
        for path in sorted(self.asp):
            self.emit_asp(self.asp[path])
        b.count("asp_pages", sum(1 for a in self.asp.values() if a.role == "page"))
        b.count("asp_includes", sum(1 for a in self.asp.values() if a.role == "include"))

    def parse_asp(self, af: AspFile) -> None:
        b, path = self.b, af.path
        try:
            if (b.root / path).stat().st_size > MAX_SOURCE:
                b.error(path, "file is larger than 8 MB, skipped")
                return
        except OSError as e:
            b.error(path, f"cannot read: {e.strerror or e}")
            return
        text = b.read(path)
        if text is None:
            return
        try:
            page = aspsplit.split(text)
            code = [(blk.text, blk.line) for blk in page.blocks if blk.lang == "vbscript"]
            other = sum(1 for blk in page.blocks if blk.lang != "vbscript")
            if other:
                b.count("blocks_in_other_languages", other)
                if page.language in aspsplit.JS_LANGS or page.language == "jscript":
                    b.count("jscript_files")
            fm = vbparse.parse_blocks(code, "asp")
        except Exception as e:                         # a bug in the reader must not take the whole run down
            b.error(path, f"not parsed: {type(e).__name__}: {e}")
            return
        af.page, af.fm, af.parsed = page, fm, True
        b.count("code_blocks", len(page.blocks))
        if page.unterminated:
            b.count("unterminated_blocks", page.unterminated)
        for inc in page.includes:
            self.resolve_include(af, inc)

    def resolve_include(self, af: AspFile, inc: aspsplit.Include) -> None:
        b, path = self.b, af.path
        b.count("include_directives")
        if inc.in_code:
            b.count("includes_inside_code")
        if inc.dynamic:
            b.count("includes_built_at_run_time")
            af.include_issues.append(("unexpanded_include", inc))
            return
        if inc.how == "virtual" or inc.path.replace("\\", "/").startswith("/"):
            status, target, conf = resolve_virtual(b, path, inc.path)
            cls = "regex"
        else:
            found = b.find(posixpath.dirname(path), inc.path)
            status, target, conf = ("ok", found, 1.0) if found else ("missing", None, 0.0)
            cls = "parser"
        if status == "ok" and target == path:
            b.count("includes_of_itself")
        elif status == "ok":
            af.includes.append((inc, target, conf, cls))
        else:
            af.include_issues.append(({"missing": "missing_include", "ambiguous": "include_ambiguous"}[status], inc))

    def emit_asp(self, af: AspFile) -> None:
        b, path = self.b, af.path
        label = "AspInclude" if af.role == "include" else "AspPage"
        props: dict = {"language": af.page.language if af.page else "vbscript", "parsed": af.parsed}
        if af.page:
            props["code_blocks"] = len(af.page.blocks)
        if posixpath.splitext(path)[1].lower() == ".asa":
            props["kind"] = "global.asa" if posixpath.basename(path).lower() == "global.asa" else "asa"
        b.node(af.node, label, posixpath.basename(path), props, path, 1)
        b.contain(path, af.node)
        if af.fm is None:
            return
        src = self.emit_code(path, af.fm, af.node, "vbscript")
        self.sources[path] = src
        for kind, inc in af.include_issues:
            b.unres(af.node, inc.path, kind, path, inc.line, how=inc.how)
        for inc, target, conf, cls in af.includes:
            snippet = f'<!--#include {inc.how}="{inc.path}"-->' if inc.how != "script_src" else f'<script runat="server" src="{inc.path}">'
            tgt = self.asp[target].node
            b.edge("INCLUDES", af.node, tgt, cls, round(conf, 3), path, inc.line, snippet)
        if af.page:
            for o in af.page.objects:
                self.add_creation(af.node, vbparse.Creation(
                    "progid" if o.progid else "late", o.progid or (o.classid or "?"), o.line, f"<object progid={o.progid or o.classid}>"), path)
            self.html_refs(af)

    def request_targets(self) -> set[str]:
        """Repository files that a literal Response.Redirect, Server.Transfer, Server.Execute or `<form action>` names (the files that serve requests)."""
        found: set[str] = set()
        for path, af in self.asp.items():
            if af.fm is None:
                continue
            urls = [t for u in af.fm.units for _how, t, _line in u.page_refs if t]
            urls += [a for a, _line in self.html_attrs(af, _FORM, "action")]
            for url in urls:
                status, target, _conf = resolve_url(self.b, path, url)
                if status == "ok" and target:
                    found.add(target)
        return found

    @staticmethod
    def html_attrs(af: AspFile, tag: re.Pattern, attr: str) -> list[tuple[str, int]]:
        """(value, line) of `attr` on every `tag` in the HTML around the server code (HTML comments left out)."""
        html = _HTML_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), af.page.html)
        out = []
        for m in tag.finditer(html):
            v = aspsplit.attrs(m.group(1)).get(attr)
            if v is not None:
                out.append((v, html.count("\n", 0, m.start()) + 1))
        return out

    def html_refs(self, af: AspFile) -> None:
        """`<form action>` page references and `<script src>` imports of repository scripts, from the HTML around the server code."""
        for action, line in self.html_attrs(af, _FORM, "action"):
            self.page_ref(af.node, af.path, action, line, "form action", "CALLS")
        for src, line in self.html_attrs(af, _SCRIPT, "src"):
            self.page_ref(af.node, af.path, src, line, "script src", "IMPORTS")

    def page_ref(self, from_id: str, path: str, url: str, line: int, how: str, rel: str) -> None:
        """Follow a literal page reference (redirect, transfer, form action, script src) to a repository file. Anything else is counted."""
        b = self.b
        status, target, conf = resolve_url(b, path, url)
        if status != "ok":
            b.count({"none": "page_refs_with_nothing_to_follow", "external": "page_refs_external", "dynamic": "page_refs_built_at_run_time",
                     "missing": "page_refs_to_missing_files", "ambiguous": "page_refs_ambiguous"}[status])
            return
        if rel == "CALLS" and target in self.asp:
            tgt = self.asp[target].node
        elif not b.known_files or target in b.origins:
            tgt = ids.file_id(self.repo, target)
        else:
            b.count("page_refs_to_unlisted_files")
            return
        b.edge(rel, from_id, tgt, "regex", conf, path, line, f'{how} "{url.strip()[:120]}"')
        b.count("page_refs_resolved")

    # ---- nodes for code
    def emit_code(self, path: str, fm: vbparse.FileModel, owner: str, language: str) -> resolve.Source:
        b = self.b
        classes: dict[str, resolve.ClassDef] = {}
        for key, ci in sorted(fm.classes.items()):
            cid = ids.vbs_id(self.repo, path, ci.name)
            b.node(cid, "VbsClass", ci.name, {"language": language}, path, ci.line)
            b.edge("CONTAINS", owner, cid, "structural", 1.0)
            classes[key] = resolve.ClassDef(cid, ci.name, path, fields=set(ci.fields), field_types=list(ci.field_types))
        unit_ids: list[str] = []
        for u in fm.units:
            if u.kind == "top":
                unit_ids.append(owner)
                continue
            cd = classes.get(u.cls.casefold()) if u.cls else None
            pid = ids.vbproc_id(owner, u.name, cd.name if cd else None)
            container = cd.node_id if cd else owner
            b.node(pid, "VbProcedure", u.name, {"proc_kind": u.proc_kind, "visibility": u.vis, "arity": u.arity, "language": language,
                                               "owner": container, "end_line": u.end, **({"class": cd.name} if cd else {})}, path, u.line)
            b.edge("CONTAINS", container, pid, "structural", 1.0)
            if cd:
                cd.members.setdefault(u.name.casefold(), pid)
                cd.visibility.setdefault(u.name.casefold(), u.vis)
            unit_ids.append(pid)
        src = resolve.Source(path, fm, owner, unit_ids, classes)
        for ui, u in enumerate(fm.units):
            self.unit_info.append((src, ui))
        b.count("procedures", sum(1 for u in fm.units if u.kind == "proc"))
        b.count("vbscript_classes", len(fm.classes))
        for k, v in fm.counts.items():
            b.count(k, v)
        return src

    # ---- VBScript files
    def run_vbs(self) -> None:
        b = self.b
        for path in self.paths:
            if posixpath.splitext(path)[1].lower() != ".vbs" or self.vendor(path):
                continue
            text = b.read(path)
            if text is None:
                continue
            try:
                fm = vbparse.parse(text, "vbs")
            except Exception as e:
                b.error(path, f"not parsed: {type(e).__name__}: {e}")
                continue
            nid = ids.script_id(self.repo, path)
            b.node(nid, "ScriptFile", posixpath.basename(path), {"language": "vbscript"}, path, 1)
            b.contain(path, nid)
            self.sources[path] = self.emit_code(path, fm, nid, "vbscript")
            b.count("vbs_files")

    # ---- VB6
    def run_vb6(self) -> None:
        b = self.b
        vbps = [p for p in self.paths if posixpath.splitext(p)[1].lower() == ".vbp" and not self.vendor(p)]
        models: dict[str, vbparse.FileModel | None] = {}
        in_project: set[str] = set()

        def model(path: str, kind: str) -> vbparse.FileModel | None:
            if path not in models:
                text = b.read(path)
                try:
                    models[path] = vbparse.parse(text, kind) if text is not None else None
                except Exception as e:
                    b.error(path, f"not parsed: {type(e).__name__}: {e}")
                    models[path] = None
            return models[path]

        projects: dict[str, vb6.Vb6Project] = {}
        for vp in vbps:
            try:
                projects[vp] = vb6.parse_vbp((b.root / vp).read_bytes())
            except OSError as e:
                b.error(vp, f"cannot read: {e.strerror or e}")
        class_defs: dict[tuple[str, str], resolve.ClassDef] = {}          # (project path, path) -> definition
        per_project: dict[str, list[resolve.Source]] = {}
        com_nodes: dict[str, str] = {}
        listed: set[tuple[str, str]] = set()
        for vp in sorted(projects):
            vpj = projects[vp]
            base = posixpath.dirname(vp)
            pname = vpj.name
            ptype = (vpj.type or "").lower()
            srcs: list[resolve.Source] = []
            for m in vpj.members:
                ext = posixpath.splitext(m.path.replace("\\", "/"))[1].lower()
                if m.kind in ("form", "usercontrol", "propertypage", "userdocument", "designer") or ext in UNSUPPORTED_VB6:
                    b.count("vb6_members_not_read")
                    continue
                if m.kind not in ("class", "module"):
                    continue
                target = b.find(base, m.path)
                if target is None or self.vendor(target):
                    b.count("vb6_members_missing_or_vendor")
                    continue
                fm = model(target, "cls" if m.kind == "class" else "bas")
                if fm is None:
                    continue
                if (vp, target) in class_defs or (vp, target) in listed:
                    b.count("vb6_members_listed_twice")
                    continue
                listed.add((vp, target))
                in_project.add(target)
                srcs.append(self.emit_vb6(vp, vpj, target, fm, m, class_defs, com_nodes, pname, ptype))
            per_project[vp] = srcs
        # files nobody's project lists
        for path in self.paths:
            ext = posixpath.splitext(path)[1].lower()
            if ext in VB_EXT and path not in in_project and not self.vendor(path):
                fm = model(path, "cls" if ext == ".cls" else "bas")
                if fm is None:
                    continue
                b.count("vb6_files_without_project")
                per_project[path] = [self.emit_vb6(path, None, path, fm, None, class_defs, com_nodes, None, "")]
        self.vb6_scopes = []
        for vp, srcs in sorted(per_project.items()):
            extra: list[resolve.ClassDef] = []
            libraries: dict[str, list[resolve.ClassDef]] = defaultdict(list)
            vpj = projects.get(vp)
            if vpj is not None:
                if vpj.name:
                    libraries[vpj.name.casefold()] += [cd for s in srcs for cd in s.classes.values()]
                for rel, _line in vpj.project_refs:
                    ref = b.find(posixpath.dirname(vp), rel)
                    if ref in projects:
                        shown = [cd for (pp, _f), cd in sorted(class_defs.items()) if pp == ref and cd.exposed]
                        extra += shown
                        if projects[ref].name:
                            libraries[projects[ref].name.casefold()] += shown
            scope = resolve.Scope(srcs, extra, dict(libraries))
            self.vb6_scopes.append(scope)
            for s in srcs:
                for cd in s.classes.values():
                    for name, line in s.fm.implements:
                        status, defs = scope.find_class(name)
                        if status == "ok":
                            b.edge("IMPLEMENTS", cd.node_id, defs[0].node_id, "regex", 0.9, s.path, line, f"Implements {name}")
                        elif status == "ambiguous":
                            b.unres(cd.node_id, name, "class_ambiguous", s.path, line)
                        else:
                            b.count("implements_of_other_libraries")

    def emit_vb6(self, project_path: str, vpj, path: str, fm: vbparse.FileModel, member, class_defs, com_nodes, pname, ptype) -> resolve.Source:
        b = self.b
        is_class = (member.kind == "class") if member is not None else path.lower().endswith(".cls")
        name = fm.attrs.get("vb_name") or (member.name if member is not None and member.name else posixpath.splitext(posixpath.basename(path))[0])
        if member is not None and member.name and member.name.casefold() != name.casefold():
            b.count("vb6_name_differs_from_project_entry")
        oid = ids.vb6_id(self.repo, project_path, name)
        label = "Vb6Class" if is_class else "Vb6Module"
        props: dict = {"project": pname, "kind": "class" if is_class else "module"}
        exposed = creatable = False
        if is_class:
            exposed = fm.attrs.get("vb_exposed", "").casefold() == "true"
            creatable = exposed and fm.attrs.get("vb_creatable", "").casefold() == "true"
            props["exposed"], props["creatable"] = exposed, creatable
            if exposed and pname and ptype in ("oledll", "oleexe", "control"):
                props["typename"] = f"{pname}.{name}"
            if "vb_globalnamespace" in fm.attrs:
                props["global_namespace"] = fm.attrs["vb_globalnamespace"].casefold() == "true"
        props = {k: v for k, v in props.items() if v is not None}
        if oid in b.nodes:
            b.count("vb6_duplicate_names_in_a_project")
            oid = ids.vb6_id(self.repo, project_path, f"{name}#{posixpath.basename(path)}")
        progid = None
        if creatable and pname and ptype in ("oledll", "oleexe"):
            progid = f"{pname}.{name}"
            props["progid"] = progid
        b.node(oid, label, name, props, path, 1)
        b.contain(path, oid)
        if vpj is not None:
            pid = ids.project_id(self.repo, project_path)
            if self.project_nodes is not None and pid in self.project_nodes:
                b.edge("MEMBER_OF_PROJECT", oid, pid, "parser", 1.0, project_path, member.line if member else None,
                       f"{member.kind.capitalize() if member else 'Class'}={member.path if member else path}")
            if is_class and creatable and not pname:
                b.unres(oid, name, "vb6_project_name_missing", project_path, 1)
        if progid:
            cid = ids.com_id(progid)
            b.node(cid, "ComComponent", progid, {"kind": "progid"}, project_path, 1)
            b.edge("EXPOSES", oid, cid, "config", 1.0, project_path, 1, f"{pname}.{name}: Name={pname}, VB_Creatable, VB_Exposed")
            b.count("vb6_progids_exposed")
        elif is_class and exposed and ptype in ("oledll", "oleexe", "control"):
            b.count("vb6_public_not_creatable_classes")
        # ASP/VBS-style classes inside a .cls do not exist; the .cls itself is the class
        classes: dict[str, resolve.ClassDef] = {}
        unit_ids: list[str] = []
        if is_class:
            ci = fm.classes.get(name.casefold())
            cd = resolve.ClassDef(oid, name, path, fields=set(ci.fields) if ci else set(), field_types=list(ci.field_types) if ci else [],
                                  exposed=exposed, predeclared=fm.attrs.get("vb_predeclaredid", "").casefold() == "true",
                                  global_namespace=fm.attrs.get("vb_globalnamespace", "").casefold() == "true")
            classes[name.casefold()] = cd
            class_defs[(project_path, path)] = cd
        module_members: dict[str, str] = {}
        for u in fm.units:
            if u.kind == "top":
                unit_ids.append(oid)
                continue
            pid = ids.vbproc_id(oid, u.name)
            b.node(pid, "VbProcedure", u.name, {"proc_kind": u.proc_kind, "visibility": u.vis, "arity": u.arity, "language": "vb6",
                                               "owner": oid, "end_line": u.end, **({"class": name} if is_class else {"module": name})}, path, u.line)
            b.edge("CONTAINS", oid, pid, "structural", 1.0)
            if is_class:
                classes[name.casefold()].members.setdefault(u.name.casefold(), pid)
                classes[name.casefold()].visibility.setdefault(u.name.casefold(), u.vis)
                if u.returns:
                    classes[name.casefold()].member_returns.setdefault(u.name.casefold(), u.returns)
            elif u.vis != "private":
                module_members.setdefault(u.name.casefold(), pid)
            unit_ids.append(pid)
        src = resolve.Source(path, fm, oid, unit_ids, classes, None if is_class else name, module_members, class_file=is_class)
        for ui, u in enumerate(fm.units):
            self.unit_info.append((src, ui))
        b.count("procedures", sum(1 for u in fm.units if u.kind == "proc"))
        b.count("vb6_classes" if is_class else "vb6_modules")
        for k, v in fm.counts.items():
            b.count(k, v)
        return src

    # ---- per-unit facts that do not depend on a scope
    def com_node(self, progid: str) -> str:
        cid = ids.com_id(progid)
        self.b.node(cid, "ComComponent", progids.display_name(progid), {"kind": "progid", **({"system": True} if progids.is_system(progid) else {})})
        return cid

    def add_creation(self, uid: str, c: vbparse.Creation, path: str) -> None:
        b = self.b
        if c.kind == "progid":
            cid = self.com_node(c.value)
            b.edge("INSTANTIATES", uid, cid, "parser", 1.0, path, c.line, c.snippet)
            b.unres(uid, c.value, "com_instantiate", path, c.line, how="progid")
            b.count("createobject_literal")
        elif c.kind == "late":
            b.unres(uid, c.value, "late_bound_createobject", path, c.line)
            b.count("createobject_late_bound")

    def unit_facts(self) -> None:
        b = self.b
        for src, ui in self.unit_info:
            u = src.fm.units[ui]
            uid = src.unit_ids[ui]
            path = src.path
            for c in u.creations:
                self.add_creation(uid, c, path)
            for site in u.sql:
                b.unres(uid, site.name, site.kind, path, site.line, via=site.via)
                b.count("sql_sites")
            for k, v in u.counts.items():
                b.count(k, v)
            if src.fm.kind in ("asp", "vbs"):
                for how, target, line in u.page_refs:
                    if target is None:
                        b.count("page_refs_built_at_run_time")
                        continue
                    self.page_ref(uid, path, target, line, f"Response.{how.capitalize()}" if how == "redirect" else f"Server.{how.capitalize()}",
                                  "CALLS")

    # ---- scopes
    def resolve_scopes(self) -> None:
        b = self.b
        scopes: list[resolve.Scope] = []
        # ASP: one scope per file nobody includes (a page), covering its include closure; files in a cycle or unreached are their own roots
        by_path = {p: af for p, af in self.asp.items() if p in self.sources}
        children = {p: [t for _i, t, _c, _k in af.includes if t in by_path] for p, af in by_path.items()}
        included = {t for ts in children.values() for t in ts}
        roots = sorted(p for p in by_path if p not in included)
        covered: set[str] = set()

        def closure(root: str) -> list[str]:
            order, seen, stack = [], set(), [root]
            while stack:
                p = stack.pop()
                if p in seen:
                    continue
                seen.add(p)
                order.append(p)
                stack.extend(reversed(children.get(p, [])))
            return order

        for r in roots:
            members = closure(r)
            covered.update(members)
            scopes.append(resolve.Scope([self.sources[p] for p in members]))
        for p in sorted(by_path):
            if p not in covered:
                members = closure(p)
                covered.update(members)
                scopes.append(resolve.Scope([self.sources[q] for q in members]))
        for p in sorted(self.sources):
            if p not in by_path:                                              # .vbs files
                scopes.append(resolve.Scope([self.sources[p]]))
        scopes += self.vb6_scopes
        for sc in scopes:
            resolve.resolve(sc, self.results)
        edges, unres = resolve.finish(self.results)
        for e in edges:
            b.edge(e["rel"], e["from"], e["to"], "regex", round(e["conf"], 3), e["file"], e["line"], e["snippet"])
        for u in unres:
            extra = {k: v for k, v in u.items() if k not in ("from", "text", "kind", "file", "line")}
            b.unres(u["from"], u["text"], u["kind"], u["file"], u.get("line"), **extra)
        for k, v in sorted(self.results.counts.items()):
            b.count(k, v)
        b.count("scopes", len(scopes))

    def finish(self, out: Path) -> dict:
        b = self.b
        out.mkdir(parents=True, exist_ok=True)
        write_jsonl(out / "nodes.jsonl", sorted(b.nodes.values(), key=lambda n: n["id"]))
        write_jsonl(out / "edges.jsonl", sorted(b.edges.values(), key=lambda e: (e["rel"], e["from"], e["to"])))
        write_jsonl(out / "errors.jsonl", b.errors)
        b.unresolved.sort(key=lambda r: (r["kind"], r["from"], r["text"], r["file"], r.get("line") or 0))
        write_jsonl(out / "unresolved.jsonl", b.unresolved)
        stats = {**dict(sorted(b.stats.items())), "nodes": len(b.nodes), "edges": len(b.edges), "errors": len(b.errors),
                 "unresolved": len(b.unresolved)}
        (out / "stats.json").write_text(json.dumps(stats, indent=2, sort_keys=True), encoding="utf-8", newline="\n")
        return stats


def run(repo: str, repo_path: Path, out: Path, files_from: Path | None = None, projects_from: Path | None = None) -> dict:
    r = Run(repo, repo_path, files_from, projects_from)
    r.run_asp()
    r.run_vbs()
    r.run_vb6()
    r.unit_facts()
    r.resolve_scopes()
    return r.finish(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vb6-asp")
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files-from", help="the classifier's nodes.jsonl for this repository")
    ap.add_argument("--projects-from", help="the project-build adapter's output directory for this repository")
    a = ap.parse_args(argv)
    ff = Path(a.files_from) if a.files_from and Path(a.files_from).is_file() else None
    pf = Path(a.projects_from) if a.projects_from else None
    try:
        stats = run(a.repo_name, Path(a.repo_path), Path(a.out), ff, pf)
    except (OSError, ids.IdError, json.JSONDecodeError) as e:
        print(f"vb6-asp: {e}", file=sys.stderr)
        return 2
    print(f"vb6-asp {a.repo_name}: " + ", ".join(f"{v} {k}" for k, v in stats.items() if k in ("nodes", "edges", "errors", "unresolved")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
