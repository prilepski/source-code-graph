"""Edges from scripts and pipelines to the repository files their commands name.

Which relationship depends on what the source is and how the command uses the file (see commands.py): a script CALLS a script it runs and IMPORTS one it dot-sources
or imports as a module; a pipeline CALLS a script it runs and DEPENDS_ON a module it imports; both DEPEND_ON the solutions, projects, SQL files and files they
copy, and both are CONFIGURED_BY the configuration files they read. A target that is a `.sln` or a project points at the Solution or Project node when the
project-build adapter made one, otherwise at the file.
"""
from __future__ import annotations

import posixpath
import re

from ... import ids
from ..pathindex import glob_to_regex
from ..refs import Resolution, Resolver
from ..xmlfiles.base import Builder
from . import commands

SCRIPT_KINDS = {".ps1": "powershell", ".psm1": "powershell", ".bat": "batch", ".cmd": "batch", ".js": "javascript"}
SOLUTION_EXTS = {".sln", ".vbg"}
PROJECT_EXTS = {".csproj", ".vbproj", ".fsproj", ".vcxproj", ".sqlproj", ".vbp"}
MAX_GLOB_MATCHES = 25
ROOT_VARS = ("@ROOT@", "$(Build.SourcesDirectory)", "$(System.DefaultWorkingDirectory)", "$(Build.Repository.LocalPath)", "$(Agent.BuildDirectory)/s",
             "${{ github.workspace }}", "${{github.workspace}}", "${GITHUB_WORKSPACE}", "$GITHUB_WORKSPACE", "$env:GITHUB_WORKSPACE", "$env:BUILD_SOURCESDIRECTORY",
             "%GITHUB_WORKSPACE%", "%BUILD_SOURCESDIRECTORY%")
MAX_SNIPPET = 160


class Emitter:
    def __init__(self, b: Builder, rs: Resolver, project_nodes: set[str], pipeline_paths: set[str]):
        self.b, self.rs = b, rs
        self.project_nodes = project_nodes
        self.pipeline_paths = pipeline_paths

    # ------------------------------------------------------------------ nodes
    def script_node(self, path: str) -> str:
        nid = ids.script_id(self.b.repo, path)
        kind = SCRIPT_KINDS[posixpath.splitext(path)[1].lower()]
        if self.b.node(nid, "ScriptFile", posixpath.basename(path), {"path": path, "kind": kind}, file=path, line=1):
            self.b.contain(path, nid)
        return nid

    def target_id(self, path: str) -> str:
        ext = posixpath.splitext(path)[1].lower()
        if ext in SCRIPT_KINDS:
            return self.script_node(path)
        if path in self.pipeline_paths:
            return ids.pipeline_id(self.b.repo, path)
        if ext in SOLUTION_EXTS and (sid := ids.solution_id(self.b.repo, path)) in self.project_nodes:
            return sid
        if ext in PROJECT_EXTS and (pid := ids.project_id(self.b.repo, path)) in self.project_nodes:
            return pid
        return ids.file_id(self.b.repo, path)

    @staticmethod
    def relationship(src_label: str, kind: str, target: str) -> str:
        if kind == "call":
            return "CALLS"
        if kind == "import":
            return "IMPORTS" if src_label == "ScriptFile" else "DEPENDS_ON"
        if kind == "read":
            return "CONFIGURED_BY" if posixpath.splitext(target)[1].lower() not in commands.SCRIPT_EXT else "DEPENDS_ON"       # a test that reads a script as text depends on it
        return "DEPENDS_ON"

    # ------------------------------------------------------------------ resolution
    def resolve(self, src: str, token: str, bases: list[str]) -> Resolution:
        """The token against each base directory in turn; one distinct file is a find, two are ambiguous, none is missing."""
        anchored = token.startswith(("@ROOT@",)) or any(token.lower().startswith(v.lower()) for v in ROOT_VARS)
        if anchored:
            return self.rs.resolve(src, token, roots=False)
        seen: list[Resolution] = []
        found: dict[str, tuple[int, Resolution]] = {}
        for i, base in enumerate(dict.fromkeys(bases or [""])):
            r = self.rs.resolve(src, token, base_dir=base, roots=False)
            seen.append(r)
            if r.status == "found":
                found.setdefault(r.path, (i, r))
        if len(found) == 1:
            i, r = next(iter(found.values()))
            return r if i == 0 else Resolution("found", r.path, 0.8, "repository root", clean=r.clean)     # only the repository root has it: a little less sure
        if len(found) > 1:
            return Resolution("ambiguous", candidates=sorted(found), how="several base directories", clean=token)
        for r in seen:
            if r.status != "missing":
                return r
        return seen[0] if seen else Resolution("missing", clean=token)

    def glob(self, base: str, pattern: str) -> list[str]:
        pat = posixpath.normpath(posixpath.join(base, pattern.replace("\\", "/"))) if base else pattern.replace("\\", "/")
        rx = glob_to_regex(pat.lower())
        return sorted(p for low, p in self.rs.lower.items() if rx.match(low))

    # ------------------------------------------------------------------ edges
    def reference(self, src_id: str, src_label: str, src_path: str, lines: list[str], span: tuple[int, int], ref: commands.CmdRef, bases: list[str],
                  conf_cap: float = 0.9, evidence_class: str = "regex") -> None:
        """`span`: the physical lines (1-based, inclusive) the command was read from; the cited line is the first of them that holds the file's name."""
        b = self.b
        token = ref.token
        shown = token.replace("@ROOT@/", "").replace("@ROOT@", "")
        name = posixpath.basename(shown.replace("\\", "/")).split("?")[0]
        line = next((n for n in range(span[0], span[1] + 1) if 0 < n <= len(lines) and name.lower() in lines[n - 1].lower()), span[0])
        snippet = f"{ref.tool} {shown}"[:MAX_SNIPPET]
        b.count(f"refs_{ref.kind}")
        if commands.is_variable_path(token) and not commands.is_path_word(token) and not token.startswith(ROOT_VARS):
            b.count("unexpanded_variable")
            b.unres(src_id, shown, "unexpanded_variable", src_path, line)
            return
        if "*" in token or "?" in token:
            if ref.kind == "build":                                        # `msbuild **/*.sln`; a pattern in any other command is a filter, not a dependency
                self._glob(src_id, src_label, src_path, line, ref, shown, snippet, bases, conf_cap, evidence_class)
            else:
                b.count("refs_glob_skipped")
            return
        r = self.resolve(src_path, token, bases)
        self._outcome(src_id, src_label, src_path, line, ref, shown, snippet, r, conf_cap, evidence_class)

    def _outcome(self, src_id, src_label, src_path, line, ref, shown, snippet, r: Resolution, conf_cap: float, evidence_class: str, rel: str | None = None) -> None:
        b = self.b
        if r.status == "found":
            if r.path == src_path:
                return
            target = self.target_id(r.path)
            b.edge(rel or self.relationship(src_label, ref.kind, r.path), src_id, target, evidence_class, round(min(r.confidence, conf_cap), 3), src_path, line, snippet)
            b.count("refs_resolved")
        elif r.status == "missing":
            if r.how.startswith(("absolute", "root-relative")):
                b.count("absolute_paths")
                if re.match(r"^(?:[A-Za-z]:|\\\\)", shown):
                    b.unres(src_id, shown, "outside_repository", src_path, line)
            else:
                b.count("refs_missing")
                b.unres(src_id, shown, "missing_file", src_path, line)
        elif r.status == "ambiguous":
            b.count("refs_ambiguous")
            b.unres(src_id, shown, "reference_ambiguous", src_path, line)
        elif r.status == "dynamic":
            b.count("unexpanded_variable")
            b.unres(src_id, shown, "unexpanded_variable", src_path, line)
        elif r.status == "external":
            b.count("refs_external")

    def _glob(self, src_id, src_label, src_path, line, ref, shown, snippet, bases, conf_cap, evidence_class) -> None:
        b = self.b
        hits: list[str] = []
        for base in dict.fromkeys(bases or [""]):
            hits = self.glob(base, ref.token.replace("@ROOT@/", ""))
            if hits:
                break
        b.count("refs_glob")
        if not hits:
            b.count("refs_glob_empty")
        elif len(hits) > MAX_GLOB_MATCHES:
            b.count("refs_glob_too_broad")
        else:
            for h in hits:
                self._outcome(src_id, src_label, src_path, line, ref, shown, snippet, Resolution("found", h, 0.7, "glob", clean=shown), conf_cap, evidence_class)
            b.count("refs_glob_resolved")

    def structured(self, src_id: str, src_label: str, src_path: str, line: int, token: str, rel: str, bases: list[str], tool: str, listed: bool = True,
                   conf: float = 0.95) -> Resolution:
        """A reference from a structured YAML field (`solution: x.sln`, `template: y.yml`, `uses: ./a`): evidence class `config`."""
        b = self.b
        shown = token[:MAX_TOKEN]
        b.count(f"refs_{tool}")
        if "*" in token or "?" in token:
            hits = []
            for base in dict.fromkeys(bases or [""]):
                hits = self.glob(base, token)
                if hits:
                    break
            if hits and len(hits) <= MAX_GLOB_MATCHES:
                for h in hits:
                    self._outcome(src_id, src_label, src_path, line, commands.CmdRef("depends", token, tool), shown, f"{tool}: {shown}", Resolution("found", h, 0.7, "glob"), conf, "config", rel)
                b.count("refs_glob_resolved")
            else:
                b.count("refs_glob_empty" if not hits else "refs_glob_too_broad")
            return Resolution("ambiguous" if hits else "missing")
        r = self.resolve(src_path, token, bases)
        if r.status == "missing" and not listed:
            b.count("refs_missing")
            return r
        self._outcome(src_id, src_label, src_path, line, commands.CmdRef("depends", token, tool), shown, f"{tool}: {shown}", r, conf, "config", rel)
        return r


MAX_TOKEN = commands.MAX_TOKEN_LEN
