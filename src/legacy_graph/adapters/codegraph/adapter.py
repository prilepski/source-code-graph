"""The codegraph adapter driver.

    python -I -m legacy_graph.adapters.codegraph --repo-name N --repo-path DIR --out DIR [--files-from nodes.jsonl]
        [--projects-from DIR] [--codegraph PATH] [--include-vendor] [--timeout SECONDS] [--ext .cs --ext .vb --ext .js]

1. Select the files: the classifier's list (`--files-from`; without it the repository is classified here), extensions .cs .vb .js,
   origin first-party, generated or demo (vendor is left out unless `--include-vendor`: it would dominate the graph).
2. Stage them under `<out>/stage` (hard links where the file system allows, copies otherwise). codegraph writes its index inside the
   directory it indexes, and this project writes only to its output directory, so the repository itself is never touched.
3. Run `codegraph init -y` on the stage with everything that talks to the network or the user's machine switched off: telemetry,
   background daemon, file watcher, update check, and a throw-away HOME. Nothing about the code leaves the machine.
4. Read the database read-only, map it (mapping.py) using the project data of the project-build adapter (`--projects-from`), write
   nodes/edges/errors/unresolved JSONL and stats.json, delete the stage.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ... import ids
from ...classifier import classify_repo
from ...config import RepoCfg
from ...jsonl import write_jsonl
from . import ENGINE_VERSION
from .mapping import PRODUCER, Mapper
from .projects import load_project_data
from .reader import CodegraphDbError, read_db

EXTS = (".cs", ".vb", ".js")
INCLUDED_ORIGINS = ("first-party", "generated", "demo")
DEFAULT_TIMEOUT = 3 * 3600
PINNED_VERSION = "1.6.2"


class CodegraphError(RuntimeError):
    """An infrastructure problem (not installed, crashed, timed out, incompatible database): the adapter exits non-zero."""


def hardened_env(home: Path) -> dict[str, str]:
    """The environment codegraph runs in. Telemetry, the daemon, the watcher and the update check are off; HOME is a throw-away
    directory so nothing is read from or written to the user's profile."""
    env = dict(os.environ)
    env.update({"CODEGRAPH_TELEMETRY": "0", "DO_NOT_TRACK": "1", "CODEGRAPH_NO_DAEMON": "1", "CODEGRAPH_NO_WATCH": "1",
                "CODEGRAPH_NO_UPDATE_CHECK": "1", "HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / "config"),
                "XDG_DATA_HOME": str(home / "data"), "XDG_CACHE_HOME": str(home / "cache"), "APPDATA": str(home / "appdata"),
                "LOCALAPPDATA": str(home / "localappdata"), "CI": "1", "NO_COLOR": "1"})
    for k in ("CODEGRAPH_DIR", "CODEGRAPH_INSTALL_DIR"):               # nothing from the caller's environment may redirect the index
        env.pop(k, None)
    return env


def locate_codegraph(explicit: str | None = None, roots: list[Path] | None = None, use_path: bool = True) -> Path:
    """--codegraph, then $LEGACY_GRAPH_CODEGRAPH, then the copy `install.py --with-codegraph` installs next to this package, then PATH.
    `roots` and `use_path` exist so tests can look somewhere else."""
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit))
    if os.environ.get("LEGACY_GRAPH_CODEGRAPH"):
        cands.append(Path(os.environ["LEGACY_GRAPH_CODEGRAPH"]))
    for up in (roots if roots is not None else Path(__file__).resolve().parents):
        b = up / "tools" / "node" / "node_modules" / ".bin"
        for name in ("codegraph.cmd", "codegraph"):
            cands.append(b / name)
    if use_path and (w := shutil.which("codegraph")):
        cands.append(Path(w))
    for c in cands:
        if c.is_file():
            return c
    raise CodegraphError("codegraph is not installed. Run `python install.py --with-codegraph` (needs Node.js 18+), or pass --codegraph PATH.")


def command(cg: Path) -> list[str]:
    """The argv prefix for codegraph. A `.py` path is run with the current Python (the test suite's fake codegraph)."""
    return [sys.executable, str(cg)] if cg.suffix == ".py" else [str(cg)]


def codegraph_version(cg: Path, env: dict[str, str]) -> str:
    try:
        p = subprocess.run([*command(cg), "--version"], capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        raise CodegraphError(f"cannot run codegraph ({cg}): {e}") from None
    return (p.stdout or "").strip().splitlines()[-1] if p.returncode == 0 and p.stdout.strip() else "unknown"


def select_files(repo_path: Path, files_from: Path | None, exts: tuple[str, ...], include_vendor: bool) -> tuple[dict[str, str], dict[str, str], dict]:
    """(selected path -> origin, all origins, counts). Without `files_from` the repository is classified here."""
    origins: dict[str, str] = {}
    if files_from is not None:
        with open(files_from, encoding="utf-8") as f:
            for line in f:
                rec = json.loads(line)
                if rec.get("label") == "File":
                    origins[rec["props"]["path"]] = rec.get("origin", "first-party")
    else:
        res = classify_repo(RepoCfg("x", repo_path))
        origins = {fi.path: fi.origin for fi in res.files}
    allowed = INCLUDED_ORIGINS + (("vendor",) if include_vendor else ())
    chosen = {p: o for p, o in origins.items() if p.lower().endswith(exts) and o in allowed}
    counts = {"candidates": sum(1 for p in origins if p.lower().endswith(exts)), "staged": len(chosen),
              "vendor_left_out": sum(1 for p, o in origins.items() if p.lower().endswith(exts) and o == "vendor" and not include_vendor)}
    return chosen, origins, counts


# Directory names codegraph skips by default as dependency or build output. The staged files are already first-party (the classifier
# removed vendor code), so a directory of that name that holds staged files is re-included with a .gitignore negation (documented
# codegraph behaviour); otherwise first-party code in a folder called `Build` would silently be missing from the graph.
DEFAULT_EXCLUDED_DIRS = {"node_modules", "vendor", "dist", "build", "target", "out", "bin", "obj", "pods", "packages", ".next", ".venv", "venv"}


def reinclude_rules(chosen: dict[str, str]) -> list[str]:
    segs = {part for rel in chosen for part in rel.split("/")[:-1] if part.lower() in DEFAULT_EXCLUDED_DIRS}
    return sorted(f"!{s}/" for s in segs) + sorted(f"!/{s}/" for s in segs)


MINIFIED_LINE = 1500


def looks_minified(path: Path) -> bool:
    """A JavaScript file with a very long line anywhere in its first 2 MB: minified or bundled, not source. Its single-letter function names resolve
    to each other by name (2 of 12 reviewed JavaScript name-matched calls were such cases) and add nothing a reader could use."""
    try:
        with open(path, "rb") as f:
            head = f.read(2 * 1024 * 1024).decode("utf-8", "replace")
    except OSError:
        return False
    return any(len(line) >= MINIFIED_LINE for line in head.split("\n"))


def stage_files(repo_path: Path, chosen: dict[str, str], stage: Path) -> dict:
    """Stage the files. A file with Windows line endings is copied with `\\n` instead: codegraph's JavaScript call extraction loses a method
    call whose receiver and `.method()` are on different lines when the lines end in `\\r\\n` (found because the same sample gave different
    results on Windows and Linux, then reproduced locally by converting the files). The repository file is never changed."""
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    rules = reinclude_rules(chosen)
    if rules:
        (stage / ".gitignore").write_text("\n".join(rules) + "\n", encoding="utf-8")
    linked = copied = normalized = 0
    for rel in sorted(chosen):
        src, dst = repo_path / rel, stage / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        if b"\r\n" in data:
            dst.write_bytes(data.replace(b"\r\n", b"\n"))
            normalized += 1
            continue
        try:
            os.link(src, dst)
            linked += 1
        except OSError:
            shutil.copy2(src, dst)
            copied += 1
    return {"linked": linked, "copied": copied, "line_endings_normalized": normalized, "reincluded_directories": len(rules) // 2}


def run_codegraph(cg: Path, stage: Path, out: Path, timeout: int) -> tuple[Path, float]:
    home = out / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = hardened_env(home)
    log = out / "codegraph.log"
    t = time.perf_counter()
    try:
        p = subprocess.run([*command(cg), "init", "-y", str(stage)], cwd=stage, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise CodegraphError(f"codegraph did not finish within {timeout} s") from None
    except OSError as e:
        raise CodegraphError(f"cannot run codegraph ({cg}): {e}") from None
    log.write_text(f"$ {cg} init -y {stage}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}\n", encoding="utf-8")
    db = stage / ".codegraph" / "codegraph.db"
    if p.returncode != 0 or not db.is_file():
        tail = "\n".join((p.stderr or p.stdout).strip().splitlines()[-6:])
        raise CodegraphError(f"codegraph failed (exit {p.returncode}):\n{tail}")
    return db, time.perf_counter() - t


def run(repo: str, repo_path: Path, out: Path, files_from: Path | None = None, projects_from: Path | None = None,
        codegraph: str | None = None, include_vendor: bool = False, timeout: int = DEFAULT_TIMEOUT, exts: tuple[str, ...] = EXTS,
        keep_stage: bool = False) -> dict:
    t0 = time.perf_counter()
    out.mkdir(parents=True, exist_ok=True)
    cg = locate_codegraph(codegraph)
    env = hardened_env(out / "home")
    version = codegraph_version(cg, env)
    chosen, origins, counts = select_files(repo_path, files_from, exts, include_vendor)
    minified = [p for p in chosen if p.lower().endswith(".js") and looks_minified(repo_path / p)]
    for p in minified:
        del chosen[p]
    counts["minified_js_left_out"] = len(minified)
    counts["staged"] = len(chosen)
    stage = out / "stage"
    staged = stage_files(repo_path, chosen, stage)
    projects = load_project_data(projects_from, repo)
    t1 = time.perf_counter()
    if not chosen:
        db_stats = {"nodes": 0, "edges": 0}
        res = None
        index_seconds = 0.0
        data = None
    else:
        db, index_seconds = run_codegraph(cg, stage, out, timeout)
        try:
            data = read_db(db)
        except CodegraphDbError as e:
            raise CodegraphError(str(e)) from None
        res = Mapper(repo, data, stage, origins, projects).run()
    t2 = time.perf_counter()
    nodes = sorted(res.nodes.values(), key=lambda n: n["id"]) if res else []
    edges = sorted(res.edges.values(), key=lambda e: (e["rel"], e["from"], e["to"])) if res else []
    unresolved = sorted(res.unresolved.values(), key=lambda r: (r["from"], r["text"], r["kind"])) if res else []
    errors = []
    indexed = set()
    if data is not None:
        indexed = {p for p, f in data.files.items()}
        for f in data.files.values():
            for msg in f.errors:
                errors.append({"producer": PRODUCER, "file": f"{repo}/{f.path}", "message": f"codegraph reported: {msg}"})
        for p in sorted(set(chosen) - indexed):
            errors.append({"producer": PRODUCER, "file": f"{repo}/{p}", "message": "codegraph did not index this file (too large, or in a directory it excludes)"})
    stats = {
        "adapter": PRODUCER, "codegraph_version": version, "pinned_version": PINNED_VERSION, **counts, **staged,
        "files_indexed": len(indexed), "files_not_indexed": len(set(chosen) - indexed) if data is not None else 0,
        "files_with_parse_errors": sum(1 for f in (data.files.values() if data else []) if f.errors),
        "codegraph_nodes": len(data.nodes) if data else 0, "codegraph_edges": len(data.edges) + len(data.contains) if data else 0,
        "project_data": {"available": projects.available, "files_in_several_projects": projects.multi_member_files, "files_with_project": len(projects.members)},
        "mapped": res.stats if res else {}, "include_vendor": include_vendor,
        "nodes": len(nodes), "edges": len(edges), "unresolved": len(unresolved), "errors": len(errors),
        "seconds": {"stage": round(t1 - t0, 2), "codegraph": round(index_seconds, 2), "map": round(t2 - t1 - index_seconds, 2)},
    }
    write_jsonl(out / "nodes.jsonl", nodes)
    write_jsonl(out / "edges.jsonl", edges)
    write_jsonl(out / "errors.jsonl", errors)
    write_jsonl(out / "unresolved.jsonl", unresolved)
    (out / "stats.json").write_text(json.dumps(stats, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if not keep_stage:
        shutil.rmtree(stage, ignore_errors=True)
    shutil.rmtree(out / "home", ignore_errors=True)
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="codegraph")
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files-from")
    ap.add_argument("--projects-from", help="the project-build adapter's output directory for this repository")
    ap.add_argument("--codegraph", help="path to the codegraph executable")
    ap.add_argument("--include-vendor", action="store_true")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--ext", action="append")
    ap.add_argument("--keep-stage", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.chdir(out)                                       # never leave the repository as the working directory
    ff = Path(a.files_from) if a.files_from and Path(a.files_from).is_file() else None
    pf = Path(a.projects_from) if a.projects_from else None
    try:
        s = run(a.repo_name, Path(a.repo_path).resolve(), out, ff, pf, a.codegraph, a.include_vendor, a.timeout,
                tuple(e.lower() for e in a.ext) if a.ext else EXTS, a.keep_stage or bool(os.environ.get("LEGACY_GRAPH_KEEP_STAGE")))
    except (CodegraphError, OSError, ids.IdError, json.JSONDecodeError) as e:
        print(f"codegraph adapter: {e}", file=sys.stderr)
        return 2
    print(f"codegraph {a.repo_name}: {s['files_indexed']}/{s['staged']} files, {s['nodes']} nodes, {s['edges']} edges, "
          f"{s['unresolved']} unresolved, {s['errors']} errors, codegraph {s['codegraph_version']} in {s['seconds']['codegraph']}s")
    return 0
