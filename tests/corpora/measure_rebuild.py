"""Measure a cold and a warm build of one repository: wall time per stage and per adapter, CPU time, peak memory, output size.

Not a test (pytest does not collect it). It is how the numbers in designs/rebuild-performance.md were produced:

    python measure_rebuild.py .cache/repos/<corpus directory> --adapters project-build,tsql,xml,web,generators,pipeline --changed-file Some/File.cs

Each build runs in its own process (`--worker`), so the peak memory is that of one build: `ru_maxrss` of the largest process in the tree (the
orchestrator or one adapter; adapters run one after the other, so this is not a sum). It is measured on POSIX systems (`os.wait4`); elsewhere the
memory column is empty. Cold = a new output directory. Warm = the same output directory again (the content-hash caches under work/cache are kept).
With `--changed-file` the repository is first copied to a scratch directory (the original is never written to) and one more warm build is
timed after that file was edited. Output goes to a scratch directory, never into the repository.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_ADAPTERS = "project-build,tsql,xml,vb6-asp,web,generators,pipeline"


def worker(config_path: str) -> int:
    from legacy_graph import config, orchestrator
    per_adapter: dict[str, float] = {}
    real = orchestrator.run_adapter

    def timed(adapter, repo, layout):
        t0 = time.perf_counter()
        try:
            return real(adapter, repo, layout)
        finally:
            per_adapter[adapter.name] = per_adapter.get(adapter.name, 0.0) + time.perf_counter() - t0
    orchestrator.run_adapter = timed
    res = orchestrator.run_build(config.load_config(config_path))
    stages = {k: round(v, 3) for k, v in res.timings.items()}
    print(json.dumps({"stages": stages, "adapters": {k: round(v, 3) for k, v in per_adapter.items()}, "counts": res.manifest["counts"],
                      "db_bytes": res.manifest["db"]["size_bytes"], "content_hash": res.stats.content_hash,
                      "hash_cache": {n: c.get("hash_cache") for n, c in res.coverage["classification"].items()}}))
    return 0


def run_one(config_path: Path) -> dict:
    t0 = time.perf_counter()
    p = subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve()), "--worker", str(config_path)], stdout=subprocess.PIPE, text=True)
    out = p.stdout.read()
    maxrss = cpu = None
    if hasattr(os, "wait4"):
        _, status, ru = os.wait4(p.pid, 0)
        p.returncode = os.waitstatus_to_exitcode(status)
        maxrss = ru.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
        cpu = ru.ru_utime + ru.ru_stime
    else:
        p.wait()
    wall = time.perf_counter() - t0
    if p.returncode != 0:
        raise SystemExit(f"build failed (exit {p.returncode})")
    r = json.loads(out.strip().splitlines()[-1])
    r.update(wall_seconds=round(wall, 2), peak_rss_mb=None if maxrss is None else round(maxrss / 2**20), cpu_seconds=None if cpu is None else round(cpu, 1))
    return r


def adapter_entry(name: str, no_sqlfluff: bool) -> dict:
    if name == "tsql" and no_sqlfluff:
        from legacy_graph.config import builtin_command
        return {"name": "tsql", "command": [*builtin_command("tsql"), "--parser", "off"]}
    return {"builtin": name}


def line(label: str, r: dict) -> str:
    st = r["stages"]
    top = ", ".join(f"{k} {v:.1f}" for k, v in sorted(r["adapters"].items(), key=lambda kv: -kv[1])[:4])
    return (f"{label:<26} wall {r['wall_seconds']:>6.1f}s  cpu {r['cpu_seconds']}s  peak {r['peak_rss_mb']} MB   classify {st['classify']:.1f}  adapters {st['adapters']:.1f}  "
            f"assemble {st['assemble']:.1f}  link {st['link']:.1f}  load {st['load']:.1f}  verify {st['verify']:.1f}  report {st.get('report', 0):.1f}   [{top}]")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("repo", nargs="?")
    ap.add_argument("--worker", metavar="CONFIG", help=argparse.SUPPRESS)
    ap.add_argument("--name", default="corp")
    ap.add_argument("--adapters", default=DEFAULT_ADAPTERS, help=f"comma separated built-in adapters, in order (default {DEFAULT_ADAPTERS})")
    ap.add_argument("--changed-file", help="a file of the repository to edit before one more warm build (the repository is copied first)")
    ap.add_argument("--no-sqlfluff", action="store_true", help="run the tsql adapter with --parser off: the token scanner only, which is what a default install does (sqlfluff is optional)")
    ap.add_argument("--keep", action="store_true", help="keep the scratch directory and print it")
    a = ap.parse_args()
    if a.worker:
        return worker(a.worker)
    if not a.repo:
        ap.error("the repository path is required")
    scratch = Path(tempfile.mkdtemp(prefix="measure-rebuild-"))
    try:
        repo = Path(a.repo).resolve()
        if a.changed_file:
            repo = scratch / "repo"
            shutil.copytree(a.repo, repo, symlinks=True)
        cfg = {"version": 1, "output": {"dir": str(scratch / "out")}, "repositories": [{"name": a.name, "path": str(repo)}],
               "adapters": [adapter_entry(n, a.no_sqlfluff) for n in a.adapters.split(",") if n]}
        cfgp = scratch / "config.json"
        cfgp.write_text(json.dumps(cfg), encoding="utf-8")
        results = {"cold": run_one(cfgp), "warm": run_one(cfgp)}
        if a.changed_file:
            with open(repo / a.changed_file, "a", encoding="utf-8") as f:
                f.write("\n-- edited by measure_rebuild\n")
            results["warm, one file edited"] = run_one(cfgp)
        for k, r in results.items():
            print(line(k, r))
        c = results["cold"]
        print(f"graph: {c['counts']['nodes']:,} nodes, {c['counts']['edges']:,} edges, {c['counts']['files']:,} files, database {c['db_bytes'] / 2**20:.1f} MB; "
              f"hash cache on the warm build: {results['warm']['hash_cache']}")
        print(json.dumps(results, sort_keys=True))
    finally:
        if a.keep:
            print(f"scratch kept: {scratch}", file=sys.stderr)
        else:
            shutil.rmtree(scratch, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
