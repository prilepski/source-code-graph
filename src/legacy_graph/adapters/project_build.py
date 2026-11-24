"""project-build adapter: solutions, projects, assemblies, references, framework targets and file membership.

    python -I -m legacy_graph.adapters.project_build --repo-name NAME --repo-path DIR --out DIR [--files-from nodes.jsonl]

Reads .sln, .vbg, .csproj, .vbproj, .sqlproj and .vbp files (plus a minimal node for other project types a solution lists).
Pure Python, no .NET, nothing is built or executed. `--files-from` is the classifier's nodes.jsonl: membership edges are only
emitted for files that are graph nodes, and project nodes inherit their file's origin. Without it the repository is walked.

Evidence: everything read directly from a project/solution file is `parser` evidence with confidence 1.0. Lower confidence
marks inference: 0.9 for MSBuild default item globs of SDK-style projects and PackageReference-as-assembly, 0.8 for items
under an MSBuild `Condition` and for a VB6 DLL name match, 0.7 for an assumed output name.
Anything that cannot be resolved (missing file, MSBuild variable, path outside the repository, unsupported project type) is
written to unresolved.jsonl instead of being guessed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .. import ids
from ..jsonl import write_jsonl
from . import msbuild, sln as slnmod, vb6
from .pathindex import PathIndex
from .textfile import decode

PRODUCER = "project-build@1.0"
MSBUILD_LANG = {".csproj": "csharp", ".vbproj": "vb", ".sqlproj": "sql"}
OTHER_PROJECTS = {".vcxproj": "cpp", ".vcproj": "cpp", ".fsproj": "fsharp", ".wixproj": "wix", ".dbproj": "sql", ".dtproj": "ssis",
                  ".rptproj": "ssrs", ".vdproj": "setup", ".btproj": "biztalk", ".jsproj": "js", ".njsproj": "js",
                  ".pyproj": "python", ".shproj": "shared"}
PROJECT_EXTS = {*MSBUILD_LANG, ".vbp", *OTHER_PROJECTS}
# item kinds that are not file membership
NOT_MEMBERS = {"reference", "projectreference", "comreference", "comfilereference", "packagereference", "frameworkreference",
               "artifactreference", "sqlcmdvariable", "folder", "analyzer", "projectcapability", "internalsvisibleto",
               "assemblyattribute", "bootstrapperpackage", "service", "webreferenceurl", "import", "targetfile"}
# a listed-but-missing file of these kinds is worth reporting
REQUIRED_KINDS = {"class", "module", "form", "usercontrol", "propertypage", "userdocument", "designer", "resfile32", "compile", "content", "embeddedresource", "build", "predeploy", "postdeploy", "page", "resource",
                  "applicationdefinition", "typescriptcompile"}
IMPLICIT_ITEMS = {"csharp": [("Compile", "**/*.cs")], "vb": [("Compile", "**/*.vb")], "sql": [("Build", "**/*.sql")]}   # SDK-style: Microsoft.Build.Sql
SKIP_DIRS = {".git", ".svn", ".hg", ".vs"}
IMPLICIT_CONF, CONDITIONAL_CONF, ASSUMED_CONF = 0.9, 0.8, 0.7


@dataclass
class Project:
    path: str
    kind: str                                  # file extension without the dot
    props: dict = field(default_factory=dict)
    guid: str | None = None
    parsed: bool = True
    output: str | None = None                  # VB6: built file name (lower case), for DLL-name matching


def db_id(name: str) -> str:
    """A database node id for a name that may contain dots (`Acme.Orders`): quote it so it is one name part."""
    return ids.sql_id("db", f"[{name}]")


class Builder:
    def __init__(self, repo: str, repo_path: Path, index: PathIndex, origins: dict[str, str]):
        self.repo, self.root, self.index, self.origins = repo, repo_path, index, origins
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []
        self.errors: list[dict] = []
        self.unresolved: list[dict] = []
        self.projects: dict[str, Project] = {}                       # path -> Project
        self.by_guid: dict[str, str] = {}                            # project guid -> path
        self.assembly_names: dict[str, str] = {}                     # lower-case -> first-seen spelling
        self.pending_projrefs: list[tuple[str, str, str | None, int, bool]] = []
        self.pending_vb6_dlls: list[tuple[str, str, str, int]] = []  # (project path, dll file, snippet, line)
        self.solutions: dict[str, list[str]] = {}                    # project path -> solution paths
        self.sol_nodes: dict[str, dict] = {}
        self.sol_names: dict[str, str] = {}
        self.stats = {"projects": 0, "solutions": 0, "unparsed_projects": 0}

    # ---- record helpers
    def q(self, path: str) -> str:
        return f"{self.repo}/{path}"

    def node(self, nid: str, label: str, name: str, props: dict | None = None, file: str | None = None, line: int | None = None,
             origin: str | None = None) -> None:
        if nid in self.nodes:
            return
        rec = {"type": "node", "id": nid, "label": label, "props": {"name": name, **(props or {})}, "producer": PRODUCER}
        if file:
            rec["file"] = self.q(file)
        if line:
            rec["line"] = line
        if origin and origin != "first-party":
            rec["origin"] = origin
        self.nodes[nid] = rec

    def edge(self, rel: str, frm: str, to: str, evidence_class: str = "parser", confidence: float = 1.0, file: str | None = None,
             line: int | None = None, snippet: str | None = None) -> None:
        ev = {}
        if file:
            ev["file"] = self.q(file)
        if line:
            ev["line"] = line
        if snippet:
            ev["snippet"] = snippet[:300]
        rec = {"type": "edge", "rel": rel, "from": frm, "to": to, "evidence_class": evidence_class,
               "confidence": confidence, "producer": PRODUCER}
        if ev:
            rec["evidence"] = ev
        self.edges.append(rec)

    def unres(self, frm: str, text: str, kind: str, file: str, line: int | None) -> None:
        rec = {"from": frm, "text": text, "kind": kind, "file": self.q(file), "producer": PRODUCER}
        if line:
            rec["line"] = line
        self.unresolved.append(rec)

    def error(self, path: str, message: str, line: int | None = None) -> None:
        rec = {"producer": PRODUCER, "file": self.q(path), "message": message}
        if line:
            rec["line"] = line
        self.errors.append(rec)

    def read(self, path: str) -> bytes | None:
        try:
            return (self.root / path).read_bytes()
        except OSError as e:
            self.error(path, f"cannot read: {e.strerror or e}")
            return None

    def assembly(self, name: str) -> str:
        spelled = self.assembly_names.setdefault(name.lower(), name)
        nid = ids.assembly_id(name)
        self.node(nid, "Assembly", spelled)
        return nid

    def framework(self, moniker: str) -> str:
        nid = ids.assembly_id(moniker)
        self.node(nid, "Assembly", moniker, {"kind": "framework"})
        return nid

    # ---- projects
    def discover(self) -> None:
        for path in self.index.paths():
            ext = PurePosixPath(path).suffix.lower()
            if ext not in PROJECT_EXTS:
                continue
            prj = Project(path, ext[1:])
            self.projects[path] = prj
            if ext in MSBUILD_LANG:
                self.do_msbuild(prj)
            elif ext == ".vbp":
                self.do_vbp(prj)
            else:
                prj.parsed = False
                prj.props["language"] = OTHER_PROJECTS[ext]
                self.stats["unparsed_projects"] += 1
        for prj in self.projects.values():
            if prj.guid:
                self.by_guid.setdefault(prj.guid, prj.path)

    def members(self, pid: str, path: str, kind: str, include: str, line: int, conditional: bool, snippet: str | None = None) -> None:
        base = str(PurePosixPath(path).parent)
        base = "" if base == "." else base
        found, problem = self.index.resolve(base, include)
        if problem and kind.lower() in REQUIRED_KINDS:
            self.unres(pid, include, {"missing": "missing_file", "outside": "outside_repository", "variable": "unexpanded_variable"}[problem],
                       path, line)
        for f in found:
            self.edge("MEMBER_OF_PROJECT", ids.file_id(self.repo, f), pid, confidence=CONDITIONAL_CONF if conditional else 1.0,
                      file=path, line=line, snippet=snippet or f'<{kind} Include="{include}">')

    def do_msbuild(self, prj: Project) -> None:
        path, pid = prj.path, ids.project_id(self.repo, prj.path)
        data = self.read(path)
        if data is None:
            prj.parsed = False
            return
        try:
            proj = msbuild.parse_msbuild(data, path)
        except msbuild.XmlError as e:
            self.error(path, f"not a readable MSBuild project: {e}", e.line)
            prj.parsed = False
            return
        lang = MSBUILD_LANG[PurePosixPath(path).suffix.lower()]
        base = str(PurePosixPath(path).parent)
        base = "" if base == "." else base
        guid = (proj.prop("ProjectGuid") or "").strip("{} ").lower()
        prj.guid = guid or None
        p = prj.props
        p.update({"language": lang, "sdk_style": proj.sdk_style})
        for key, name in (("RootNamespace", "root_namespace"), ("OutputType", "output_type")):
            if (v := proj.prop(key)) and "$(" not in v:
                p[name] = v
        if guid:
            p["project_guid"] = guid
        frameworks = msbuild.target_frameworks(proj)
        if frameworks:
            p["target_frameworks"] = frameworks
        for fw in frameworks:
            self.edge("TARGETS_FRAMEWORK", pid, self.framework(fw), file=path, line=1)

        if lang == "sql":
            db = proj.prop("Name") or proj.stem
            p["database"] = db
            for key, name in (("DSP", "dsp"), ("DefaultSchema", "default_schema")):
                if v := proj.prop(key):
                    p[name] = v
            did = db_id(db)
            self.node(did, "Database", db.casefold())
            self.edge("CONTAINS", pid, did, "config", CONDITIONAL_CONF, path, 1, f"database name taken from the project name: {db}")
        else:
            an = proj.prop("AssemblyName")
            assumed = an is None
            if an is None:
                an = proj.stem
            if "$(" in an:
                self.unres(pid, an, "unexpanded_property", path, 1)
            else:
                p["assembly_name"] = an
                self.edge("BUILDS", pid, self.assembly(an), confidence=ASSUMED_CONF if assumed else 1.0, file=path, line=1,
                          snippet="AssemblyName not set; the project name is assumed" if assumed else f"AssemblyName={an}")

        explicit: set[str] = set()
        removes: list[str] = []
        for it in proj.items:
            k = it.kind.lower()
            conf = CONDITIONAL_CONF if it.conditional else 1.0
            if "Remove" in it.attrs:
                removes.append(it.attrs["Remove"])
            if it.include is None or "Include" not in it.attrs:
                continue
            inc = it.include
            if k == "reference":
                name, info = msbuild.parse_reference(inc)
                if not name or "$(" in name:
                    continue
                hint = it.get("HintPath")
                self.edge("REFERENCES_ASSEMBLY", pid, self.assembly(name), confidence=conf, file=path, line=it.line,
                          snippet=f"{inc}" + (f" (HintPath {hint})" if hint else ""))
            elif k == "comreference":
                g = it.get("Guid")
                try:
                    cid = ids.typelib_id(g) if g else None
                except ids.IdError:
                    cid = None
                if cid is None:
                    self.unres(pid, inc, "com_reference_without_guid", path, it.line)
                    continue
                self.node(cid, "ComComponent", inc)
                self.edge("REFERENCES_ASSEMBLY", pid, cid, confidence=conf, file=path, line=it.line,
                          snippet=f"COMReference {inc} {it.get('VersionMajor') or ''}.{it.get('VersionMinor') or ''}")
            elif k == "packagereference":
                version = it.get("Version") or ""
                self.edge("REFERENCES_ASSEMBLY", pid, self.assembly(inc), confidence=min(conf, IMPLICIT_CONF), file=path, line=it.line,
                          snippet=f"PackageReference {inc} {version}".strip())
            elif k == "projectreference":
                self.pending_projrefs.append((path, inc, (it.get("Project") or "").strip("{} ").lower() or None, it.line, it.conditional))
            elif k == "artifactreference":
                name = it.get("DatabaseVariableLiteralValue") or PurePosixPath(inc.replace("\\", "/")).stem
                if name and "$(" not in name:
                    did = db_id(name)
                    self.node(did, "Database", name.casefold())
                    self.edge("DEPENDS_ON", pid, did, confidence=conf, file=path, line=it.line, snippet=inc)
            elif k == "sqlcmdvariable":
                p.setdefault("sqlcmd_variables", {})[inc] = it.get("DefaultValue") or it.get("Value") or ""
            elif k not in NOT_MEMBERS:
                self.members(pid, path, it.kind, inc, it.line, it.conditional)
                explicit.update(self.index.resolve(base, inc)[0])

        # SDK-style projects include source files by glob unless switched off
        if (proj.sdk_style and lang in IMPLICIT_ITEMS and (proj.prop("EnableDefaultItems") or "").lower() != "false"
                and (proj.prop("EnableDefaultCompileItems") or "").lower() != "false"):
            skip = {x for r in removes for x in self.index.resolve(base, r)[0]}
            for kind, glob in IMPLICIT_ITEMS[lang]:
                for f in self.index.resolve(base, glob)[0]:
                    rel = f[len(base) + 1:].lower() if base else f.lower()
                    if rel.startswith(("bin/", "obj/")) or f in explicit or f in skip:
                        continue
                    self.edge("MEMBER_OF_PROJECT", ids.file_id(self.repo, f), pid, confidence=IMPLICIT_CONF, file=path, line=1,
                              snippet=f"default {kind} items of an SDK-style project ({glob})")

        for target, line in proj.imports:
            t = proj.expand(target)
            if "$(" in t:
                continue
            found, problem = self.index.resolve(base, t)
            if found:
                for f in found:
                    self.edge("IMPORTS", pid, ids.file_id(self.repo, f), file=path, line=line, snippet=f'<Import Project="{target}">')
            elif problem == "missing" and t.lower().endswith((".targets", ".props")):
                self.unres(pid, target, "missing_import", path, line)

    def do_vbp(self, prj: Project) -> None:
        path, pid = prj.path, ids.project_id(self.repo, prj.path)
        data = self.read(path)
        if data is None:
            prj.parsed = False
            return
        v = vb6.parse_vbp(data)
        base = str(PurePosixPath(path).parent)
        base = "" if base == "." else base
        p = prj.props
        p["language"] = "vb6"
        for key, name in (("name", "vb6_name"), ("type", "project_type"), ("startup", "startup"), ("compatiblemode", "compatible_mode")):
            if v.values.get(key):
                p[name] = v.values[key]
        ver = ".".join(v.values.get(k, "") for k in ("majorver", "minorver", "revisionver"))
        if ver.strip("."):
            p["version"] = ver
        out, assumed = v.output_name
        if out:
            prj.output = out.lower()
            p["output"] = out
            self.edge("BUILDS", pid, self.assembly(out), confidence=ASSUMED_CONF if assumed else 1.0, file=path, line=1,
                      snippet="ExeName32 not set; derived from Name and Type" if assumed else f"ExeName32={out}")
        for m in v.members:
            self.members(pid, path, m.kind, m.path, m.line, False, f"{m.kind.capitalize()}={m.path}")
        for r in v.references:
            cid = ids.typelib_id(r.guid)
            self.node(cid, "ComComponent", r.name or r.guid)
            self.edge("REFERENCES_ASSEMBLY", pid, cid, file=path, line=r.line, snippet=f"{r.name} {r.version}".strip())
            if r.dll:
                self.pending_vb6_dlls.append((path, r.dll.lower(), f"{r.name} -> {r.dll}", r.line))
        for rel, line in v.project_refs:
            self.pending_projrefs.append((path, rel, None, line, False))

    # ---- solutions
    def do_solutions(self) -> None:
        paths = [p for p in self.index.paths() if PurePosixPath(p).suffix.lower() in (".sln", ".vbg")]
        stems: dict[str, int] = {}
        for p in paths:
            stems[PurePosixPath(p).stem.lower()] = stems.get(PurePosixPath(p).stem.lower(), 0) + 1
        names = {p: (PurePosixPath(p).stem if stems[PurePosixPath(p).stem.lower()] == 1 else str(PurePosixPath(p).with_suffix("")))
                 for p in paths}
        self.sol_names = names
        for path in paths:
            data = self.read(path)
            if data is None:
                continue
            sid = ids.solution_id(self.repo, path)
            base = str(PurePosixPath(path).parent)
            base = "" if base == "." else base
            props: dict = {}
            entries: list[tuple[str, str, int, str]] = []        # (project path as written, display, line, snippet)
            if path.lower().endswith(".sln"):
                sol = slnmod.parse_sln(data)
                if sol.format_version:
                    props["format_version"] = sol.format_version
                if sol.visual_studio_version:
                    props["visual_studio_version"] = sol.visual_studio_version
                guid_to_path: dict[str, str] = {}
                for sp in sol.projects:
                    if sp.is_folder:
                        continue
                    entries.append((sp.path, sp.name, sp.line, f'Project("{sp.name}") = "{sp.path}"'))
                    found, problem = self.index.resolve(base, sp.path)
                    if found and found[0] in self.projects:
                        guid_to_path[sp.guid] = found[0]
                        self.by_guid.setdefault(sp.guid, found[0])
                for sp in sol.projects:
                    if sp.guid in guid_to_path:
                        for dep in sp.depends_on:
                            if dep in guid_to_path and dep != sp.guid:
                                self.edge("REFERENCES_PROJECT", ids.project_id(self.repo, guid_to_path[sp.guid]),
                                          ids.project_id(self.repo, guid_to_path[dep]), confidence=0.9, file=path, line=sp.line,
                                          snippet="solution build dependency")
            else:
                grp = vb6.parse_vbg(data)
                if grp.startup:
                    props["startup_project"] = grp.startup
                entries = [(rel, rel, line, f"Project={rel}") for rel, line in grp.projects]
            members = 0
            for written, display, line, snippet in entries:
                found, problem = self.index.resolve(base, written)
                if found and found[0] in self.projects:
                    members += 1
                    self.solutions.setdefault(found[0], []).append(path)
                    self.edge("PART_OF_SOLUTION", ids.project_id(self.repo, found[0]), sid, file=path, line=line, snippet=snippet)
                elif found:
                    self.unres(sid, written, "unsupported_project_type", path, line)
                elif PurePosixPath(written.replace("\\", "/")).suffix.lower() in PROJECT_EXTS:
                    self.unres(sid, written, {"missing": "missing_project_file", "outside": "outside_repository",
                                              "variable": "unexpanded_variable"}[problem or "missing"], path, line)
                else:
                    self.unres(sid, written, "unsupported_project_type", path, line)
            props["project_count"] = members
            self.node(sid, "Solution", names[path], props, file=path, line=1, origin=self.origins.get(path))
            self.stats["solutions"] += 1
            self.edge("CONTAINS", ids.repo_id(self.repo), sid, "structural", 1.0)

    # ---- cross-project references, after every project is known
    def resolve_references(self) -> None:
        by_output: dict[str, list[str]] = {}
        for prj in self.projects.values():
            if prj.output:
                by_output.setdefault(prj.output, []).append(prj.path)
        for src, include, guid, line, conditional in self.pending_projrefs:
            base = str(PurePosixPath(src).parent)
            base = "" if base == "." else base
            found, problem = self.index.resolve(base, include)
            target = found[0] if found and found[0] in self.projects else None
            if target is None and guid:
                target = self.by_guid.get(guid)
            if target is None:
                kind = ("outside_repository" if problem == "outside" else "unexpanded_variable" if problem == "variable"
                        else "unsupported_project_type" if found else "missing_project_reference")
                self.unres(ids.project_id(self.repo, src), include, kind, src, line)
                continue
            self.edge("REFERENCES_PROJECT", ids.project_id(self.repo, src), ids.project_id(self.repo, target),
                      confidence=CONDITIONAL_CONF if conditional else 1.0, file=src, line=line, snippet=f'<ProjectReference Include="{include}">')
        for src, dll, snippet, line in self.pending_vb6_dlls:
            hits = [p for p in by_output.get(dll, []) if p != src]
            if len(hits) == 1:
                self.edge("REFERENCES_PROJECT", ids.project_id(self.repo, src), ids.project_id(self.repo, hits[0]), "parser",
                          CONDITIONAL_CONF, src, line, f"type library DLL name matches the output of that project: {snippet}")

    def finish(self) -> None:
        rid = ids.repo_id(self.repo)
        self.node(rid, "Repository", self.repo)
        for path, prj in self.projects.items():
            sols = sorted({self.sol_names[s] for s in self.solutions.get(path, [])})
            props = dict(prj.props)
            if len(sols) == 1:
                props["solution"] = sols[0]
            if not prj.parsed:
                props["parsed"] = False
            props["kind"] = prj.kind
            self.node(ids.project_id(self.repo, path), "Project", PurePosixPath(path).stem, props, file=path, line=1,
                      origin=self.origins.get(path))
            self.edge("CONTAINS", rid, ids.project_id(self.repo, path), "structural", 1.0)
            self.stats["projects"] += 1


def load_index(repo_path: Path, files_from: Path | None) -> tuple[PathIndex, dict[str, str]]:
    origins: dict[str, str] = {}
    if files_from is not None:
        with open(files_from, encoding="utf-8") as f:
            for line in f:
                rec = json.loads(line)
                if rec.get("label") == "File":
                    origins[rec["props"]["path"]] = rec.get("origin", "first-party")
        return PathIndex(origins), origins
    paths = []
    for cur, dirs, files in os.walk(repo_path, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fn in files:
            ap = Path(cur) / fn
            if not ap.is_symlink():
                paths.append(ap.relative_to(repo_path).as_posix())
    return PathIndex(paths), origins


def run(repo: str, repo_path: Path, out: Path, files_from: Path | None = None) -> dict:
    index, origins = load_index(repo_path, files_from)
    b = Builder(repo, repo_path, index, origins)
    b.discover()
    b.do_solutions()
    b.resolve_references()
    b.finish()
    out.mkdir(parents=True, exist_ok=True)
    write_jsonl(out / "nodes.jsonl", sorted(b.nodes.values(), key=lambda n: n["id"]))
    write_jsonl(out / "edges.jsonl", b.edges)
    write_jsonl(out / "errors.jsonl", b.errors)
    write_jsonl(out / "unresolved.jsonl", b.unresolved)
    return {**b.stats, "nodes": len(b.nodes), "edges": len(b.edges), "errors": len(b.errors), "unresolved": len(b.unresolved)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="project-build")
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files-from", help="the classifier's nodes.jsonl for this repository")
    a = ap.parse_args(argv)
    ff = Path(a.files_from) if a.files_from and Path(a.files_from).is_file() else None
    try:
        stats = run(a.repo_name, Path(a.repo_path), Path(a.out), ff)
    except (OSError, ids.IdError, json.JSONDecodeError) as e:
        print(f"project-build: {e}", file=sys.stderr)
        return 2
    print(f"project-build {a.repo_name}: " + ", ".join(f"{v} {k}" for k, v in stats.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
