"""Assembly names and the project reference graph, from the project-build adapter's output (Phase 2).

codegraph resolves calls by name across the whole code base, with no idea of project boundaries. The project data gives each file
its assembly (the `dotnet:<assembly>:<fqn>` id needs one) and lets cross-assembly edges be checked: a call from assembly A into
assembly B is supported only when A reaches B through project or assembly references (transitively).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ProjectData:
    available: bool = False
    members: dict[str, list[str]] = field(default_factory=dict)       # repo-relative file path -> project ids (sorted)
    builds: dict[str, str] = field(default_factory=dict)              # project id -> assembly name (case-folded)
    refs: dict[str, set[str]] = field(default_factory=dict)           # project id -> project ids it references
    asm_refs: dict[str, set[str]] = field(default_factory=dict)       # project id -> assembly names referenced directly
    _closure: dict[str, set[str]] = field(default_factory=dict)
    multi_member_files: int = 0

    def primary_project(self, path: str) -> str | None:
        ps = self.members.get(path)
        return ps[0] if ps else None

    def assembly_of(self, path: str) -> str | None:
        p = self.primary_project(path)
        return self.builds.get(p) if p else None

    def reachable_assemblies(self, project: str) -> set[str]:
        """Assemblies a project can use: its own, those of referenced projects (transitively) and directly referenced ones."""
        if project in self._closure:
            return self._closure[project]
        seen, todo, out = set(), [project], set()
        while todo:
            p = todo.pop()
            if p in seen:
                continue
            seen.add(p)
            if p in self.builds:
                out.add(self.builds[p])
            out |= self.asm_refs.get(p, set())
            todo.extend(self.refs.get(p, ()))
        self._closure[project] = out
        return out

    def supports(self, src_path: str, dst_path: str) -> bool | None:
        """True/False when both files have an assembly; None when either is unknown. Same assembly is always supported."""
        a, b = self.assembly_of(src_path), self.assembly_of(dst_path)
        if a is None or b is None:
            return None
        if a == b:
            return True
        return b in self.reachable_assemblies(self.primary_project(src_path))


def _strip(node_id: str, prefix: str, repo: str) -> str:
    return node_id[len(prefix) + len(repo) + 1:]


def load_project_data(directory: Path | None, repo: str) -> ProjectData:
    pd = ProjectData()
    if directory is None:
        return pd
    edges = Path(directory) / "edges.jsonl"
    if not edges.is_file():
        return pd
    fprefix, pprefix = "file:", "project:"
    members: dict[str, set[str]] = {}
    with open(edges, encoding="utf-8") as f:
        for line in f:
            e = json.loads(line)
            rel, src, dst = e["rel"], e["from"], e["to"]
            if rel == "MEMBER_OF_PROJECT" and src.startswith(f"{fprefix}{repo}/") and dst.startswith(pprefix):
                members.setdefault(_strip(src, fprefix, repo), set()).add(dst)
            elif rel == "BUILDS" and src.startswith(pprefix) and dst.startswith("assembly:"):
                pd.builds[src] = dst[len("assembly:"):]
            elif rel == "REFERENCES_PROJECT" and src.startswith(pprefix) and dst.startswith(pprefix):
                pd.refs.setdefault(src, set()).add(dst)
            elif rel == "REFERENCES_ASSEMBLY" and src.startswith(pprefix) and dst.startswith("assembly:"):
                pd.asm_refs.setdefault(src, set()).add(dst[len("assembly:"):])
    pd.members = {p: sorted(ps) for p, ps in members.items()}
    pd.multi_member_files = sum(1 for ps in pd.members.values() if len(ps) > 1)
    pd.available = bool(pd.builds)
    return pd
