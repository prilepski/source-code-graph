"""Helpers for the Phase 8 tests (web, generators, pipeline): write a small repository, classify it, run an adapter, read what it wrote."""
from __future__ import annotations

import importlib
import json
from dataclasses import dataclass
from pathlib import Path

from legacy_graph import classifier, config
from legacy_graph.adapters import project_build
from legacy_graph.jsonl import write_jsonl


def write_repo(root: Path, files: dict[str, str | bytes]) -> Path:
    """Bytes are written as they are (line endings and encodings under test); text is written as UTF-8 with LF."""
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return root


@dataclass
class Result:
    stats: dict
    nodes: list[dict]
    edges: list[dict]
    errors: list[dict]
    unresolved: list[dict]
    out: Path

    def edge_set(self, rel: str | None = None) -> set[tuple[str, str, str]]:
        return {(e["rel"], e["from"], e["to"]) for e in self.edges if rel is None or e["rel"] == rel}

    def edge(self, rel: str, frm: str, to: str) -> dict:
        return next(e for e in self.edges if (e["rel"], e["from"], e["to"]) == (rel, frm, to))

    def node(self, nid: str) -> dict:
        return next(n for n in self.nodes if n["id"] == nid)

    def kinds(self) -> list[tuple[str, str]]:
        return sorted((u["kind"], u["text"]) for u in self.unresolved)


def _read(p: Path) -> list[dict]:
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()] if p.is_file() else []


def classify(repo_path: Path, name: str, out: Path, rules: dict | None = None) -> Path:
    repo = config.RepoCfg(name, repo_path)
    res = classifier.classify_repo(repo, classifier=classifier.Classifier(rules=rules) if rules else None)
    nodes, edges = classifier.to_records(repo, res)
    d = out / "classify"
    write_jsonl(d / "nodes.jsonl", nodes)
    write_jsonl(d / "edges.jsonl", edges)
    return d / "nodes.jsonl"


def run_adapter(adapter: str, repo_path: Path, out: Path, name: str = "r", project_build_first: bool = False, **kw) -> Result:
    """adapter: `web`, `generators` or `pipeline`. The repository is classified first (vendor files are recognised, File nodes exist)."""
    files_from = classify(repo_path, name, out)
    if project_build_first:
        project_build.run(name, repo_path, out / "project-build", files_from)
        kw["projects_from"] = out / "project-build"
    mod = importlib.import_module(f"legacy_graph.adapters.{adapter}.adapter")
    stats = mod.run(name, repo_path, out / adapter, files_from, **kw)
    d = out / adapter
    return Result(stats, _read(d / "nodes.jsonl"), _read(d / "edges.jsonl"), _read(d / "errors.jsonl"), _read(d / "unresolved.jsonl"), d)
