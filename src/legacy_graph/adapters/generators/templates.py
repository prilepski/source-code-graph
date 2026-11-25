"""Code-generation templates: T4 (`.tt`, `.ttinclude`) and CodeSmith (`.cst`).

A template is a `Template` node. Its directives say what it includes (`<#@ include file>`, CodeSmith `<%@ Register Template>`, `<%@ Assembly Src>`,
`<%@ Map Src>`, `<%@ CodeTemplate Src>`) and, for T4, the extension of its output (`<#@ output extension=".cs" #>`). `GENERATES` edges to output files come from
three kinds of evidence, in this order of strength:

  project metadata   `<Generator>TextTemplatingFileGenerator</Generator><LastGenOutput>X.cs</LastGenOutput>` or `<DependentUpon>X.tt</DependentUpon>` in a
                     project file (0.95 / 0.9, evidence class `config`): Visual Studio wrote these when it ran the template.
  literal path       a complete string literal handed to `StartNewFile`, `SaveOutput`, `RenderToFile`, `WriteAllText`, `WriteFile`, `.Save` in the template's code
                     (0.8, `regex`), when that file exists.
  convention         the template's own name with the output extension, in the same directory, when that file exists (0.6, `regex`; 0.7 when the classifier
                     already calls the file `generated`). For CodeSmith, whose templates usually render many files, the convention needs the file to be classified
                     `generated`.

An output that does not exist in the repository (a file the build writes and nobody committed) is counted, never given a node. A path built from a
variable (`entity.Name + ".cs"`, `OutputDirectory + "x.sql"`) is counted as `outputs_dynamic`, not guessed.
"""
from __future__ import annotations

import posixpath
import re

from ... import ids
from ..refs import CONF_SUFFIX, Resolution, Resolver, iter_directives, line_of
from ..xmlfiles.base import Builder
from ..web.markup import directive_attrs

T4_EXTS = {".tt", ".ttinclude"}
TEMPLATE_EXTS = T4_EXTS | {".cst"}
MAX_DIRECTIVES = 2000
# CodeSmith's `TargetLanguage` to the extension of what it renders
TARGET_EXT = {"c#": ".cs", "csharp": ".cs", "vb": ".vb", "vb.net": ".vb", "visualbasic": ".vb", "t-sql": ".sql", "tsql": ".sql", "sql": ".sql", "xml": ".xml",
              "html": ".html", "xhtml": ".html", "javascript": ".js", "java": ".java", "text": ".txt", "txt": ".txt", "css": ".css", "json": ".json"}
_OUTPUT_CALL = re.compile(r"""\b(StartNewFile|SaveOutput|RenderToFile|WriteAllText|WriteAllLines|WriteFile|SaveToFile|SaveAs|Save)\s*\(\s*(@?"[^"\n]*"|[^,)\n]*)""")
_PROJECT_MACRO = re.compile(r"\$\((?:ProjectDir|MSBuildProjectDirectory|MSBuildThisFileDirectory)\)[\\/]?", re.I)


def is_template(path: str) -> bool:
    return posixpath.splitext(path)[1].lower() in TEMPLATE_EXTS


def template_id(b: Builder, path: str) -> str:
    return ids.template_id(b.repo, path)


def target_node(b: Builder, path: str) -> str:
    """A reference to another template points at its Template node, anything else at the File."""
    return ids.template_id(b.repo, path) if is_template(path) else ids.file_id(b.repo, path)


def scan_template(b: Builder, rs: Resolver, path: str, text: str, lines: list[str], projects: dict[str, str], stats_out: dict) -> dict | None:
    """Create the node, read the directives, find literal outputs. Returns what the generates step needs, or None for a file that is not a template."""
    ext = posixpath.splitext(path)[1].lower()
    t4 = ext in T4_EXTS
    opener, closer = ("<#@", "#>") if t4 else ("<%@", "%>")
    found, truncated = iter_directives(text, opener, closer, MAX_DIRECTIVES)
    if truncated:
        b.error(path, f"more than {MAX_DIRECTIVES} directives, the rest were not read")
    tid = template_id(b, path)
    base = posixpath.dirname(path)
    props: dict = {"path": path, "engine": "t4" if t4 else "codesmith", "kind": "include" if ext == ".ttinclude" else "template"}
    assemblies: list[str] = []
    prop_names: list[str] = []
    imports = 0
    out_ext, out_line = None, 1
    target_lang = None
    for name, body, off in found:
        kind = name.lower()
        attrs = directive_attrs(body)
        line = line_of(text, off)

        def attr(key: str) -> str:
            return attrs[key][0].strip() if key in attrs else ""

        def at(key: str) -> int:                                         # the attribute's own line: a directive may span several
            return line_of(text, off + attrs[key][1]) if key in attrs else line

        if kind in ("template", "codetemplate"):
            if attr("language"):
                props["language"] = attr("language")
            if attr("targetlanguage"):
                target_lang = attr("targetlanguage")
                props["target_language"] = target_lang
            if attr("description"):
                props["description"] = attr("description")[:200]
            if attr("src"):
                _include(b, rs, path, lines, attr("src"), at("src"), base, "codebehind", tid)
        elif kind == "output":
            if attr("extension"):
                out_ext, out_line = attr("extension"), at("extension")
                props["output_extension"] = out_ext
        elif kind == "include" and attr("file"):
            _include(b, rs, path, lines, attr("file"), at("file"), base, "include", tid, projects)
        elif kind == "assembly":
            if attr("name") and len(assemblies) < 30:
                assemblies.append(attr("name"))
            if attr("src"):
                _include(b, rs, path, lines, attr("src"), at("src"), base, "source", tid)
        elif kind == "import":
            imports += 1
        elif kind == "property" or kind == "parameter":
            if attr("name") and len(prop_names) < 40:
                prop_names.append(attr("name"))
        elif kind == "register" and attr("template"):
            _include(b, rs, path, lines, attr("template"), at("template"), base, "register", tid)
        elif kind == "map" and attr("src"):
            _include(b, rs, path, lines, attr("src"), at("src"), base, "map", tid, complete=".csmap")
    if assemblies:
        props["assemblies"] = assemblies
    if prop_names:
        props["properties"] = prop_names
    if imports:
        props["imports"] = imports
    if b.node(tid, "Template", posixpath.basename(path), props, file=path, line=1):
        b.contain(path, tid)
    b.count(f"templates_{props['engine']}")
    if (pid := projects.get(path)) is not None:
        b.edge("MEMBER_OF_PROJECT", tid, pid, "structural", 1.0)
    literals = []
    for m in _OUTPUT_CALL.finditer(text):
        arg = m.group(2).strip()
        if re.fullmatch(r'@?"[^"\n]*"', arg):
            lit = arg.lstrip("@").strip('"')
            if lit and "{" not in lit and "%" not in lit:                # a format string or a variable-bearing path is not a path
                literals.append((lit, line_of(text, m.start()), m.group(1)))
            else:
                b.count("outputs_dynamic")
        elif m.group(1) not in ("Save", "SaveAs") or "." in arg:         # `x.Save()` on anything else is too common to count
            b.count("outputs_dynamic")
    if t4 and ext == ".tt" and out_ext is None:
        out_ext = ".txt"                                                  # T4's default
    elif ext == ".cst":
        out_ext = TARGET_EXT.get((target_lang or "").lower())
    return {"id": tid, "path": path, "ext": ext, "engine": props["engine"], "out_ext": out_ext, "out_line": out_line, "literals": literals}


def _include(b: Builder, rs: Resolver, path: str, lines: list[str], ref: str, line: int, base: str, kind: str, tid: str,
             projects: dict[str, str] | None = None, complete: str = "") -> None:
    ref = ref.strip()
    b.count(f"refs_{kind}")
    m = _PROJECT_MACRO.match(ref)
    if m:
        pdir = _project_dir(projects, path)
        if pdir is None:
            b.count("refs_dynamic")
            b.unres(tid, ref, "unexpanded_variable", path, line)
            return
        ref, base = ref[m.end():], pdir
    r = rs.resolve(path, ref, base_dir=base, roots=False)
    if r.status == "missing" and complete and not posixpath.splitext(ref)[1]:
        hits = rs.suffix(ref + complete)                                  # CodeSmith finds a map by its name; accepted only when one file has that name
        if len(hits) == 1:
            r = Resolution("found", hits[0], CONF_SUFFIX, "unique file name", clean=ref)
    if r.status == "found":
        snippet = lines[line - 1].strip()[:200] if 0 < line <= len(lines) else ref
        b.edge("INCLUDES", tid, target_node(b, r.path), "regex", round(min(r.confidence, 0.95), 3), path, line, snippet)
        b.count("refs_resolved")
    elif r.status == "dynamic":
        b.count("refs_dynamic")
        b.unres(tid, ref, "unexpanded_variable", path, line)
    elif r.status == "missing":
        b.count("refs_missing")
        b.unres(tid, ref, "missing_file", path, line)
    elif r.status == "ambiguous":
        b.count("refs_ambiguous")
        b.unres(tid, ref, "reference_ambiguous", path, line)
    elif r.status == "external":
        b.count("refs_external")


def _project_dir(projects: dict[str, str] | None, path: str) -> str | None:
    pid = (projects or {}).get(path)
    if pid is None:
        return None
    return posixpath.dirname(pid.split("/", 1)[1]) if "/" in pid else None


def generates(b: Builder, rs: Resolver, tpl: dict, lines: list[str], stats_out: dict) -> None:
    """Convention and literal-path `GENERATES` edges for one template."""
    path, tid = tpl["path"], tpl["id"]
    base = posixpath.dirname(path)
    for lit, line, call in tpl["literals"]:
        hit = rs.resolve(path, lit, base_dir=base, roots=False)
        if hit.status == "found" and hit.path != path and not is_template(hit.path):
            b.edge("GENERATES", tid, ids.file_id(b.repo, hit.path), "regex", 0.8, path, line, lines[line - 1].strip()[:200])
            b.count("generates_literal")
        elif hit.status in ("found", "missing"):
            b.count("outputs_not_committed")
            if len(stats_out.setdefault("outputs_not_committed_samples", [])) < 20:
                stats_out["outputs_not_committed_samples"].append(f"{path}:{line} {lit}")
        else:
            b.count("outputs_dynamic")
    out_ext = tpl["out_ext"]
    if tpl["ext"] == ".ttinclude" or not out_ext or "<" in out_ext or "$" in out_ext:
        return
    out_ext = out_ext if out_ext.startswith(".") else "." + out_ext
    stem = posixpath.basename(path)[: -len(tpl["ext"])]
    cand = rs.exists(posixpath.join(base, stem + out_ext) if base else stem + out_ext)
    if not cand or cand == path or is_template(cand):
        b.count("convention_no_output")
        return
    generated = b.origins.get(cand) == "generated"
    if tpl["engine"] == "codesmith" and not generated:
        b.count("convention_not_generated")                               # a CodeSmith template next to a same-named file that nobody calls generated
        return
    conf = 0.7 if generated else 0.6
    line = tpl["out_line"]
    snippet = lines[line - 1].strip()[:200] if tpl["engine"] == "t4" and line <= len(lines) and tpl["out_ext"] else f"convention: {stem}{out_ext}"
    b.edge("GENERATES", tid, ids.file_id(b.repo, cand), "regex", conf, path, line if tpl["engine"] == "t4" else 1, snippet or f"convention: {stem}{out_ext}")
    b.count("generates_convention")
