"""The build pipeline (design doc section 4): validate, classify, adapters, assemble, load, verify, report, manifest.

Adapters are subprocesses behind a strict contract (section 7): they receive the repository and an output directory and write
nodes.jsonl / edges.jsonl (and optionally errors.jsonl, unresolved.jsonl). Per-file parse failures belong in errors.jsonl; a non-zero
exit code means infrastructure failure and fails the build.
"""
from __future__ import annotations

import json
import logging
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import SCHEMA_VERSION, __version__, classifier, output
from .assemble import Assembled, assemble, find_inputs
from .cache import HashCache
from .config import AdapterCfg, Config, RepoCfg
from .jsonl import write_jsonl
from .linkers import run_linkers
from .loader import LoadStats, build_database, open_readonly
from .query.breakdown import coverage_breakdown
from .report import write_reports
from .review import write_review
from .schema_def import load_schema
from .verify import verify_database
from .viewer import install_viewer, write_mcp_config

log = logging.getLogger("legacy_graph")


class BuildError(RuntimeError):
    pass


@dataclass
class BuildResult:
    layout: output.Layout
    manifest: dict
    stats: LoadStats
    assembled: Assembled
    coverage: dict
    timings: dict[str, float] = field(default_factory=dict)


def git_commit(repo_path: Path) -> str | None:
    try:
        p = subprocess.run(["git", "-C", str(repo_path), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = p.stdout.strip()
    return sha if p.returncode == 0 and len(sha) == 40 else None


def _format_command(adapter: AdapterCfg, repo: RepoCfg, out_dir: Path, work_dir: Path) -> list[str]:
    values = {"repo_name": repo.name, "repo_path": str(repo.path), "out_dir": str(out_dir), "work_dir": str(work_dir),
              "scope": ",".join(repo.scopes)}
    return [part.format(**values) for part in adapter.command]


def run_adapter(adapter: AdapterCfg, repo: RepoCfg, layout: output.Layout) -> Path:
    out_dir = layout.work / "adapters" / adapter.name / repo.name
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = _format_command(adapter, repo, out_dir, layout.work)
    log.info("adapter %s on %s", adapter.name, repo.name)
    try:
        p = subprocess.run(cmd, cwd=repo.path, capture_output=True, text=True, timeout=adapter.timeout_seconds)
    except subprocess.TimeoutExpired:
        raise BuildError(f"adapter '{adapter.name}' timed out after {adapter.timeout_seconds}s on repository '{repo.name}'") from None
    except OSError as e:
        raise BuildError(f"adapter '{adapter.name}' could not be started ({cmd[0]!r}): {e}") from None
    (out_dir / "adapter.log").write_text(f"$ {' '.join(cmd)}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}\n", encoding="utf-8")
    if p.returncode != 0:
        tail = "\n".join((p.stderr or p.stdout).strip().splitlines()[-8:])
        raise BuildError(f"adapter '{adapter.name}' failed on repository '{repo.name}' (exit code {p.returncode}):\n{tail}")
    return out_dir


def run_build(cfg: Config) -> BuildResult:
    t_start = time.perf_counter()
    timings: dict[str, float] = {}
    schema = load_schema()
    repo_names = [r.name for r in cfg.repositories]

    def stage(name: str, t0: float) -> float:
        timings[name] = time.perf_counter() - t0
        log.info("stage %-9s %6.2fs", name, timings[name])
        return time.perf_counter()

    t = time.perf_counter()
    layout = output.prepare(cfg.output.dir)
    # Only the intermediates of an earlier run are removed here. The previous database, reports and manifest stay in place until the new ones
    # are complete and verified (they are built under work/stage/ and then published), so a failed build leaves the last good graph untouched
    # and a running `serve` or `mcp` keeps answering from it while this build runs.
    output.clean_work(layout)
    layout.work.mkdir(parents=True, exist_ok=True)
    stage_db, stage_reports = layout.stage / "codegraph.sqlite", layout.stage / "reports"
    t = stage("prepare", t)

    # ---- classify (built-in first-pass stage)
    cache = HashCache(layout.cache / "file-hashes.json")
    classification: dict[str, dict] = {}
    classified: dict[str, classifier.ClassificationResult] = {}
    for repo in cfg.repositories:
        res = classifier.classify_repo(repo, cfg.classification, exclude=[layout.root], cache=cache)
        nodes, edges = classifier.to_records(repo, res)
        d = layout.work / "classify" / repo.name
        write_jsonl(d / "nodes.jsonl", nodes)
        write_jsonl(d / "edges.jsonl", edges)
        summary = res.summary()
        summary["hash_cache"] = {"hits": res.cache_hits, "misses": res.cache_misses}
        if res.unreadable:
            write_jsonl(d / "errors.jsonl", ({"producer": classifier.PRODUCER, "message": m} for m in res.unreadable))
        classification[repo.name] = summary
        classified[repo.name] = res
        log.info("classified %s: %d files", repo.name, summary["files"])
    cache.save()
    t = stage("classify", t)

    # ---- adapters (an adapter may leave a stats.json next to its JSONL; it is shown in the coverage report)
    adapter_stats: dict[str, dict[str, dict]] = {}
    for adapter in cfg.adapters:
        for repo in cfg.repositories:
            if adapter.repos is None or repo.name in adapter.repos:
                out_dir = run_adapter(adapter, repo, layout)
                sp = out_dir / "stats.json"
                if sp.is_file():
                    try:
                        adapter_stats.setdefault(adapter.name, {})[repo.name] = json.loads(sp.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        log.warning("ignoring unreadable %s", sp)
    t = stage("adapters", t)

    # ---- assemble
    data = assemble(find_inputs(layout.work), schema, repo_names, cfg.output.include_snippets, base=layout.work)
    t = stage("assemble", t)

    # ---- link (deterministic linkers resolve what adapters could only name: statement ids, SQL names, class names)
    link_stats = run_linkers(data, schema, repo_names, cfg.output.include_snippets)
    t = stage("link", t)

    # ---- llm (optional, off by default): replay stored verdicts and reviewer decisions as LIKELY_* edges; never calls a model
    if cfg.llm.enabled:
        from .llmlink.loading import replay_into
        link_stats["llm-linker"] = replay_into(data, schema, repo_names, cfg.llm, layout.root, cfg.output.include_snippets)
        t = stage("llm", t)

    # ---- load and verify
    meta = {"include_snippets": str(cfg.output.include_snippets).lower()}
    stats = build_database(stage_db, data, schema, repo_names, meta)
    t = stage("load", t)
    problems = verify_database(stage_db, stats)
    if problems:
        stage_db.unlink(missing_ok=True)
        raise BuildError("verification failed; the new database was discarded and the previous one (if any) was left untouched:\n  " + "\n  ".join(problems))
    t = stage("verify", t)
    con = open_readonly(stage_db)
    try:
        breakdown = coverage_breakdown(con)               # per adapter and per technology, from the verified database (the viewer shows the same numbers)
    finally:
        con.close()

    # ---- reports and manifest
    timings["total"] = time.perf_counter() - t_start
    cov = write_reports(stage_reports, data, classification, timings, adapter_stats, link_stats, breakdown)
    review_pages = [f"reports/{write_review(stage_reports, r.name, classified[r.name], r.path, classifier.default_rules(), cfg.classification.rules).name}"
                    for r in cfg.repositories]
    if cfg.llm.enabled:
        from .llmlink.queue import write_queue
        write_queue(layout.root, cfg.llm, reports_dir=stage_reports)
        review_pages += [p for p in ("reports/review/queue.jsonl", "reports/review/queue.md") if (stage_reports / p.removeprefix("reports/")).is_file()]
    install_viewer(layout.root)                      # the static viewer (legacy-graph serve) and the ready-to-use MCP client configuration
    write_mcp_config(layout.root)
    manifest = {
        "manifest_version": 1,
        "tool": {"name": "legacy-graph", "version": __version__},
        "schema_version": SCHEMA_VERSION,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repositories": [{"name": r.name, "ref": r.ref, "commit": git_commit(r.path)} for r in cfg.repositories],
        "options": {"include_snippets": cfg.output.include_snippets, "keep_intermediate": cfg.output.keep_intermediate},
        "counts": {"nodes": stats.nodes, "edges": stats.edges, "files": stats.files, "unresolved": stats.unresolved,
                   "parse_errors": stats.errors, "rejected": len(data.rejections)},
        "db": {"path": layout.db.relative_to(layout.root).as_posix(), "size_bytes": stats.size_bytes, "content_hash": stats.content_hash},
        "reports": ["reports/coverage.json", "reports/coverage.md", "reports/rejected.jsonl", *review_pages],
        "viewer": "viewer/index.html",
        "mcp": "mcp/mcp.json",
    }
    # ---- publish: everything above succeeded, so the new graph replaces the old one (database first, manifest last)
    output.publish_file(stage_db, layout.db, "database")
    output.publish_dir(stage_reports, layout.reports, "reports directory")
    output.atomic_write_text(layout.manifest, json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    output.rmtree(layout.stage)
    if not cfg.output.keep_intermediate:
        output.clean_work(layout)
    stage("report", t)
    return BuildResult(layout, manifest, stats, data, cov, dict(timings))
