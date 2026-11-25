"""pipeline adapter driver.

    python -I -m legacy_graph.adapters.pipeline --repo-name NAME --repo-path DIR --out DIR [--files-from nodes.jsonl] [--projects-from DIR] [--include-vendor]

Reads `.ps1`, `.psm1`, `.bat`, `.cmd` (ScriptFile nodes) and CI YAML (`.yml`, `.yaml`: Pipeline nodes for GitHub Actions, Azure Pipelines, GitLab CI, AppVeyor, Travis CI,
CircleCI, Bitbucket Pipelines) and the build and deployment dependencies in them: the scripts they run, the solutions and projects they build, the SQL files they
execute, the files they copy and the configuration they read. Scripts are never run and nothing is expanded; YAML is read with a safe loader that builds no objects.
Values of variables are never stored (a secret in a script or a pipeline cannot reach the output): only the file names of references that look like paths.
"""
from __future__ import annotations

import argparse
import json
import posixpath
import re
import sys
from pathlib import Path

import yaml

from ... import ids
from ..driver import MAX_SOURCE_BYTES, Builder, load_files, write_outputs
from ..refs import Resolver
from ..web.markup import normalize
from . import ciyaml, commands
from .emit import ROOT_VARS, SCRIPT_KINDS, Emitter

PRODUCER = "pipeline@1.0"
SCRIPT_EXTS = {".ps1", ".psm1", ".bat", ".cmd"}
YAML_EXTS = {".yml", ".yaml"}
MAX_LINES = 200_000
_PS_BLOCK_COMMENT = re.compile(r"<#.*?#>", re.S)


def _project_nodes(projects_from: Path | None) -> set[str]:
    out: set[str] = set()
    if projects_from is None or not (Path(projects_from) / "nodes.jsonl").is_file():
        return out
    with open(Path(projects_from) / "nodes.jsonl", encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            if rec.get("label") in ("Project", "Solution"):
                out.add(rec["id"])
    return out


def _logical(lines: list[str]) -> list[tuple[str, int, int]]:
    """(command text, first line, last line), 1-based, with continued lines joined."""
    out: list[tuple[str, int, int]] = []
    cur, start = "", 0
    for i, ln in enumerate(lines, 1):
        s = ln.rstrip()
        if s.endswith((" \\", "\t\\", "`", " ^")):
            if not cur:
                start = i
            cur += s[:-1] + " "
            continue
        out.append((cur + s, start or i, i))
        cur, start = "", 0
    if cur:
        out.append((cur, start, len(lines)))
    return out


def scan_script(em: Emitter, path: str, text: str, lines: list[str]) -> None:
    ext = posixpath.splitext(path)[1].lower()
    flavor = "bat" if ext in (".bat", ".cmd") else "ps"
    src = em.script_node(path)
    em.b.count(f"scripts{ext}")
    if flavor == "ps":
        text = _PS_BLOCK_COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
        lines = text.split("\n")
    sdir = posixpath.dirname(path)
    bases = [sdir] if not sdir else [sdir, ""]
    for line_text, first, last in _logical(lines):
        s = line_text.strip()
        if not s:
            continue
        if flavor == "bat":
            s = s.lstrip("@").strip()
            if s.startswith(":"):                                  # a label, or `::` (a comment)
                continue
        pre = commands.preprocess(s, sdir, flavor)
        em.b.count("command_lines")
        for ref in commands.extract(pre, flavor):
            em.reference(src, "ScriptFile", path, lines, (first, last), ref, bases, 0.9, "regex")


def run(repo: str, repo_path: Path, out: Path, files_from: Path | None = None, projects_from: Path | None = None, include_vendor: bool = False) -> dict:
    paths, origins, known = load_files(repo_path, files_from)
    b = Builder(repo, repo_path, paths, origins, known, PRODUCER)
    rs = Resolver(paths, root_vars=ROOT_VARS)
    todo, vendor_skipped = [], 0
    for p in paths:
        ext = posixpath.splitext(p)[1].lower()
        if ext not in SCRIPT_EXTS | YAML_EXTS:
            continue
        if origins.get(p) == "vendor" and not include_vendor:
            vendor_skipped += 1
            continue
        todo.append(p)

    def read(path: str) -> str | None:
        try:
            size = (repo_path / path).stat().st_size
        except OSError as e:
            b.error(path, f"cannot read: {e.strerror or e}")
            return None
        if size > MAX_SOURCE_BYTES:
            b.error(path, f"file is larger than {MAX_SOURCE_BYTES // (1024 * 1024)} MB, skipped")
            b.count("oversized_files")
            return None
        text = b.read(path)
        return normalize(text) if text is not None else None

    # pass 1: which YAML files are pipelines (their nodes must exist before anything points at them)
    pipelines: dict[str, tuple[str, list, list[str]]] = {}
    for path in todo:
        if posixpath.splitext(path)[1].lower() not in YAML_EXTS:
            continue
        text = read(path)
        if text is None:
            continue
        try:
            docs = ciyaml.compose(text)
        except (yaml.YAMLError, RecursionError, ValueError, MemoryError) as e:
            mark = getattr(e, "problem_mark", None)           # the message of a YAML error can quote the text around the problem: only the kind and the line are kept
            b.error(path, f"not parsed: {type(e).__name__}" + (f" at line {mark.line + 1}" if mark is not None else ""), mark.line + 1 if mark is not None else None)
            b.count("unparsed_yaml")
            continue
        system = next((s for d in docs if (s := ciyaml.system_of(path, d))), None)
        if system is None:
            b.count("yaml_not_pipeline")
            continue
        pid = ids.pipeline_id(repo, path)
        if b.node(pid, "Pipeline", posixpath.basename(path), {"path": path, "system": system}, file=path, line=1):
            b.contain(path, pid)
        b.count(f"pipelines_{system.replace('-', '_')}")
        pipelines[path] = (system, docs, text.split("\n"))
    em = Emitter(b, rs, _project_nodes(projects_from), set(pipelines))
    # pass 2: scripts
    for path in todo:
        if posixpath.splitext(path)[1].lower() not in SCRIPT_EXTS:
            continue
        text = read(path)
        if text is None:
            continue
        lines = text.split("\n")
        if len(lines) > MAX_LINES:
            b.error(path, f"file has more than {MAX_LINES} lines, skipped")
            continue
        try:
            scan_script(em, path, text, lines)
        except (ValueError, IndexError, RecursionError) as e:
            b.error(path, f"not parsed: {type(e).__name__}")
    # pass 3: pipelines
    for path, (system, docs, lines) in sorted(pipelines.items()):
        try:
            for doc in docs:
                ciyaml.Walker(em, path, lines, system).run(doc)
        except (ValueError, IndexError, RecursionError) as e:
            b.error(path, f"not parsed: {type(e).__name__}")
    stats = {"files_read": len(todo), "vendor_files_skipped": vendor_skipped, "include_vendor": include_vendor, "pipelines": len(pipelines)}
    return write_outputs(b, out, stats)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pipeline")
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files-from", help="the classifier's nodes.jsonl for this repository")
    ap.add_argument("--projects-from", help="the project-build adapter's output directory for this repository")
    ap.add_argument("--include-vendor", action="store_true", help="read vendor files too (measurement only)")
    a = ap.parse_args(argv)
    ff = Path(a.files_from) if a.files_from and Path(a.files_from).is_file() else None
    pf = Path(a.projects_from) if a.projects_from else None
    try:
        stats = run(a.repo_name, Path(a.repo_path), Path(a.out), ff, pf, a.include_vendor)
    except (OSError, ids.IdError, json.JSONDecodeError) as e:
        print(f"pipeline: {e}", file=sys.stderr)
        return 2
    print(f"pipeline {a.repo_name}: " + ", ".join(f"{v} {k}" for k, v in stats.items() if k in ("files_read", "pipelines", "nodes", "edges", "errors", "unresolved")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
