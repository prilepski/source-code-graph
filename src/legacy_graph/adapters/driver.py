"""Plumbing shared by the web, generators and pipeline adapters: the file list, the project membership, the output files."""
from __future__ import annotations

import json
from pathlib import Path

from ..jsonl import write_jsonl
from .codegraph.projects import load_project_data
from .refs import project_dirs_by_file
from .xmlfiles.adapter import load_files
from .xmlfiles.base import Builder

__all__ = ["load_files", "load_members", "write_outputs", "Builder", "MAX_SOURCE_BYTES"]

MAX_SOURCE_BYTES = 5 * 1024 * 1024        # a markup, script or template file larger than this is reported, not parsed


def load_members(projects_from: Path | None, repo: str) -> dict[str, list[str]]:
    """File path -> directories of the projects that contain it (the project-build adapter's MEMBER_OF_PROJECT edges); {} when unavailable."""
    if projects_from is None:
        return {}
    return project_dirs_by_file(load_project_data(projects_from, repo).members, repo)


def write_outputs(b: Builder, out: Path, stats: dict) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    write_jsonl(out / "nodes.jsonl", sorted(b.nodes.values(), key=lambda n: n["id"]))
    write_jsonl(out / "edges.jsonl", sorted(b.edges.values(), key=lambda e: (e["rel"], e["from"], e["to"])))
    write_jsonl(out / "errors.jsonl", sorted(b.errors, key=lambda r: (r["file"], r.get("line", 0), r["message"])))
    write_jsonl(out / "unresolved.jsonl", sorted(b.unresolved, key=lambda r: (r["file"], r.get("line", 0), r["kind"], r["text"])))
    full = {**dict(sorted(b.stats.items())), **stats, "nodes": len(b.nodes), "edges": len(b.edges), "errors": len(b.errors),
            "unresolved": len(b.unresolved)}
    (out / "stats.json").write_text(json.dumps(full, indent=2, sort_keys=True), encoding="utf-8", newline="\n")
    return full
