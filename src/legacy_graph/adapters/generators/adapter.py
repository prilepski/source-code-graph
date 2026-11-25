"""generators adapter driver.

    python -I -m legacy_graph.adapters.generators --repo-name NAME --repo-path DIR --out DIR [--files-from nodes.jsonl] [--projects-from DIR] [--include-vendor]

Reads T4 (`.tt`, `.ttinclude`) and CodeSmith (`.cst`) templates and the generator metadata of project files. See templates.py and projectmeta.py for what becomes an
edge and why. Templates are never run; nothing is evaluated or fetched.
"""
from __future__ import annotations

import argparse
import json
import posixpath
import sys
from pathlib import Path

from ... import ids
from ..codegraph.projects import load_project_data
from ..driver import MAX_SOURCE_BYTES, Builder, load_files, write_outputs
from ..refs import Resolver
from ..web.markup import normalize
from . import projectmeta, templates

PRODUCER = "generators@1.0"


def _project_nodes(projects_from: Path | None) -> set[str]:
    ids_: set[str] = set()
    if projects_from is None or not (Path(projects_from) / "nodes.jsonl").is_file():
        return ids_
    with open(Path(projects_from) / "nodes.jsonl", encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            if rec.get("label") == "Project":
                ids_.add(rec["id"])
    return ids_


def run(repo: str, repo_path: Path, out: Path, files_from: Path | None = None, projects_from: Path | None = None, include_vendor: bool = False) -> dict:
    paths, origins, known = load_files(repo_path, files_from)
    b = Builder(repo, repo_path, paths, origins, known, PRODUCER)
    rs = Resolver(paths)
    pdata = load_project_data(projects_from, repo)
    project_ids = _project_nodes(projects_from)
    primary = {p: ps[0] for p, ps in pdata.members.items() if ps and ps[0] in project_ids}
    extra: dict = {}
    todo, vendor_skipped = [], 0
    for p in paths:
        if not templates.is_template(p):
            continue
        if origins.get(p) == "vendor" and not include_vendor:
            vendor_skipped += 1
            continue
        todo.append(p)
    tpls: dict[str, dict] = {}
    texts: dict[str, list[str]] = {}
    for path in todo:
        try:
            size = (repo_path / path).stat().st_size
        except OSError as e:
            b.error(path, f"cannot read: {e.strerror or e}")
            continue
        if size > MAX_SOURCE_BYTES:
            b.error(path, f"file is larger than {MAX_SOURCE_BYTES // (1024 * 1024)} MB, skipped")
            continue
        text = b.read(path)
        if text is None:
            continue
        text = normalize(text)
        lines = text.split("\n")
        try:
            tpl = templates.scan_template(b, rs, path, text, lines, primary, extra)
        except (ValueError, IndexError, RecursionError) as e:
            b.error(path, f"not parsed: {type(e).__name__}: {str(e)[:150]}")
            continue
        if tpl is not None:
            tpls[path] = tpl
            texts[path] = lines
    for path, tpl in sorted(tpls.items()):
        templates.generates(b, rs, tpl, texts[path], extra)
    projectmeta.scan_projects(b, rs, paths, tpls, project_ids, extra)
    projectmeta.scan_csp(b, rs, paths, tpls, extra)
    stats = {"files_read": len(todo), "vendor_files_skipped": vendor_skipped, "include_vendor": include_vendor,
             "templates": len(tpls), **extra}
    return write_outputs(b, out, stats)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="generators")
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files-from", help="the classifier's nodes.jsonl for this repository")
    ap.add_argument("--projects-from", help="the project-build adapter's output directory for this repository")
    ap.add_argument("--include-vendor", action="store_true", help="read vendor templates too (measurement only)")
    a = ap.parse_args(argv)
    ff = Path(a.files_from) if a.files_from and Path(a.files_from).is_file() else None
    pf = Path(a.projects_from) if a.projects_from else None
    try:
        stats = run(a.repo_name, Path(a.repo_path), Path(a.out), ff, pf, a.include_vendor)
    except (OSError, ids.IdError, json.JSONDecodeError) as e:
        print(f"generators: {e}", file=sys.stderr)
        return 2
    print(f"generators {a.repo_name}: " + ", ".join(f"{v} {k}" for k, v in stats.items() if k in ("templates", "nodes", "edges", "errors", "unresolved")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
