"""Generator metadata in project files: what Visual Studio recorded when a custom tool ran.

    <None Include="Resources.tt"><Generator>TextTemplatingFileGenerator</Generator><LastGenOutput>Resources.cs</LastGenOutput></None>
    <Compile Include="Resources.cs"><DependentUpon>Resources.tt</DependentUpon></Compile>

The first says the template renders `Resources.cs`; the second says `Resources.cs` hangs under the template in the project tree. A template with such an
item gets `GENERATES` (0.95 and 0.9, class `config`). A custom tool that is not a template (`ResXFileCodeGenerator`, `SettingsSingleFileGenerator`, an
`.edmx`...) gives `Project GENERATES File` (0.95), when the project-build adapter produced that project's node.
"""
from __future__ import annotations

import posixpath
import re

from ... import ids
from ..msbuild import XmlError, parse_msbuild, parse_xml
from ..refs import Resolver
from ..xmlfiles.base import Builder, xml_bytes
from . import templates

PROJECT_EXTS = {".csproj", ".vbproj", ".fsproj", ".vcxproj", ".sqlproj"}
MAX_PROPERTY_SETS = 5000
_SEARCH_LINES = 60


def _line_of_tag(lines: list[str], start: int, tag: str, value: str) -> int:
    """The line of `<tag>value</tag>` at or after the item's own line; the item's line when it cannot be found (a one-line item)."""
    pat = re.compile(r"<" + tag + r"[^>]*>\s*" + re.escape(value), re.I)
    for i in range(max(start - 1, 0), min(len(lines), start - 1 + _SEARCH_LINES)):
        if pat.search(lines[i]):
            return i + 1
    return start


def scan_projects(b: Builder, rs: Resolver, paths: list[str], tpls: dict[str, dict], project_ids: set[str], stats_out: dict) -> None:
    for p in paths:
        if posixpath.splitext(p)[1].lower() not in PROJECT_EXTS:
            continue
        text = b.read(p)
        if text is None or ("LastGenOutput" not in text and "DependentUpon" not in text):
            continue
        try:
            proj = parse_msbuild(xml_bytes(text), p)
        except XmlError:
            b.count("unparsed_projects")                              # the project-build adapter reports an unreadable project file; not twice
            continue
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        pdir = posixpath.dirname(p)
        pid = ids.project_id(b.repo, p)
        b.count("projects_with_generator_metadata")
        for it in proj.items:
            if not it.include or "$(" in it.include:
                continue
            inc = posixpath.normpath(posixpath.join(pdir, it.include.replace("\\", "/"))) if pdir else posixpath.normpath(it.include.replace("\\", "/"))
            if inc.startswith(".."):
                continue
            item = rs.resolve(p, it.include, base_dir=pdir, roots=False)         # the item file itself need not be committed (an .edmx or .resx may be missing from a checkout)
            item_path = item.path if item.status == "found" else inc
            idir = posixpath.dirname(item_path)
            last = it.get("LastGenOutput")
            if last and "$(" not in last:
                out = rs.exists(posixpath.join(idir, last.replace("\\", "/")) if idir else last.replace("\\", "/"))
                if out and out != item_path:
                    line = _line_of_tag(lines, it.line, "LastGenOutput", last)
                    snippet = f"<LastGenOutput>{last}</LastGenOutput>"
                    if item_path in tpls:
                        b.edge("GENERATES", tpls[item_path]["id"], ids.file_id(b.repo, out), "config", 0.95, p, line, snippet)
                        b.count("generates_project_metadata")
                    elif pid in project_ids and it.get("Generator"):
                        b.edge("GENERATES", pid, ids.file_id(b.repo, out), "config", 0.95, p, line, f"{it.get('Generator')}: {snippet}")
                        b.count("generates_custom_tool")
                elif not out:
                    b.count("outputs_not_committed")
                    if len(stats_out.setdefault("outputs_not_committed_samples", [])) < 20:
                        stats_out["outputs_not_committed_samples"].append(f"{p}:{it.line} {last}")
            parent = it.get("DependentUpon")
            if parent and "$(" not in parent and item_path not in tpls and item.status == "found":
                tpl = rs.exists(posixpath.join(idir, parent.replace("\\", "/")) if idir else parent.replace("\\", "/"))
                if tpl and tpl in tpls and tpl != item_path:
                    line = _line_of_tag(lines, it.line, "DependentUpon", parent)
                    b.edge("GENERATES", tpls[tpl]["id"], ids.file_id(b.repo, item_path), "config", 0.9, p, line, f"<DependentUpon>{parent}</DependentUpon>")
                    b.count("generates_dependent_upon")


def scan_csp(b: Builder, rs: Resolver, paths: list[str], tpls: dict[str, dict], stats_out: dict) -> None:
    """CodeSmith project files: `<propertySet output="X.cs" template="X.cst">` says which file the template renders (0.95, `config`). Paths are relative to the
    project file. An output that is not in the repository is counted, not given a node."""
    for p in paths:
        if posixpath.splitext(p)[1].lower() != ".csp":
            continue
        if b.origins.get(p) == "vendor":
            continue
        text = b.read(p)
        if text is None:
            continue
        try:
            root = parse_xml(xml_bytes(text))
        except XmlError as e:
            b.error(p, f"not parsed: {e}", getattr(e, "line", None))
            b.count("unparsed_csp")
            continue
        b.count("csp_files")
        base = posixpath.dirname(p)
        stack, n = [root], 0
        while stack and n < MAX_PROPERTY_SETS:
            el = stack.pop()
            stack.extend(reversed(el.children))
            if el.tag.lower() != "propertyset":
                continue
            n += 1
            tpl_ref, out_ref = el.attrs.get("template"), el.attrs.get("output")
            if not tpl_ref or not out_ref or "$(" in tpl_ref + out_ref:
                continue
            t = rs.resolve(p, tpl_ref, base_dir=base, roots=False)
            if t.status != "found" or t.path not in tpls:
                continue
            o = rs.exists(posixpath.normpath(posixpath.join(base, out_ref.replace("\\", "/"))))
            if o and o != t.path:
                b.edge("GENERATES", tpls[t.path]["id"], ids.file_id(b.repo, o), "config", 0.95, p, el.line, f'propertySet output="{out_ref}" template="{tpl_ref}"'[:200])
                b.count("generates_csp")
            elif not o:
                b.count("outputs_not_committed")
                if len(stats_out.setdefault("outputs_not_committed_samples", [])) < 20:
                    stats_out["outputs_not_committed_samples"].append(f"{p}:{el.line} {out_ref}")
