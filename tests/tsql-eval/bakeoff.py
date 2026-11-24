"""T-SQL parser bake-off on a real open-source corpus (default: tsql_ssdt = WideWorldImporters SSDT projects).

Usage (from tests/tsql-eval, inside the project venv):
    python bakeoff.py [--tech tsql_ssdt] [--libs sqlfluff,sqlglot,sqloxide,tokscan] [--cap-kb 200] [--workers 8] [--out results.json]

Measures, per library: files parsed cleanly vs degraded, hard failures, throughput, and (against the
scanner) agreement on the set of referenced objects. Files larger than --cap-kb are skipped by the
parsers (the scanner handles them) and reported: parser throughput makes huge data-seeding scripts
impractical (design doc section 3.4).

There is no independent oracle in this environment (no SQL Server). The numbers show robustness and
cross-agreement, not accuracy; disagreements are listed for manual review.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "corpora"))

import harness  # noqa: E402

DECL_RE = re.compile(r"CREATE\s+(?:OR\s+ALTER\s+)?(?:PROCEDURE|PROC|FUNCTION|VIEW|TRIGGER|SYNONYM|SEQUENCE|TYPE|SCHEMA)\s+([\w\[\].$]+)", re.I)
DYN_RE = re.compile(r"\bsp_executesql\b|\bEXEC(?:UTE)?\s*\(", re.I)


def work(args):
    lib, path, cap_bytes = args
    p = Path(path)
    raw = p.read_bytes()
    text = raw.decode("utf-8-sig", "replace") if not raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw.decode("utf-16", "replace")
    out = {"file": str(p), "bytes": len(raw), "skipped": False}   # full path: file names repeat across folders
    if len(raw) > cap_bytes and lib != "tokscan":
        out["skipped"] = True
        return lib, out
    sql = harness.preprocess(text)
    t = time.perf_counter()
    try:
        r = harness.LIBS[lib](sql)
    except Exception as e:                      # a crash is a hard failure, never silently ignored
        r = harness.result()
        r["degraded"] = 1
        r["errors"].append("CRASH " + type(e).__name__ + ": " + str(e)[:80])
    out["secs"] = time.perf_counter() - t
    decl = {harness.norm(m) for m in DECL_RE.findall(sql)} | {"inserted", "deleted"}
    out["refs"] = sorted(r["refs"] - decl)
    out["writes"] = sorted(r["writes"] - decl)
    out["degraded"] = r["degraded"]
    out["error"] = r["errors"][0][:100] if r["errors"] else ""
    out["dynamic_sql"] = bool(DYN_RE.search(sql))
    return lib, out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tech", default="tsql_ssdt")
    ap.add_argument("--libs", default="sqlfluff,sqlglot,sqloxide,tokscan")
    ap.add_argument("--cap-kb", type=int, default=200)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    import fetch
    corpus = fetch.fetch_technology(a.tech)
    files = [str(p) for p in corpus.abs_files() if p.suffix.lower() == ".sql"]
    libs = a.libs.split(",")
    cap = a.cap_kb * 1024
    print(f"corpus {a.tech}: {len(files)} .sql files, {sum(Path(f).stat().st_size for f in files)/1024:.0f} KB; cap {a.cap_kb} KB; workers {a.workers}")

    results: dict[str, list[dict]] = {}
    wall: dict[str, float] = {}
    with ProcessPoolExecutor(a.workers) as ex:
        for lib in libs:
            t0 = time.perf_counter()
            results[lib] = [o for _, o in ex.map(work, [(lib, f, cap) for f in files], chunksize=4)]
            wall[lib] = time.perf_counter() - t0

    print(f"\n{'library':10s} {'parsed':>7s} {'clean':>6s} {'degraded':>9s} {'skipped':>8s} {'cpu s':>7s} {'KB/s/core':>10s}")
    for lib in libs:
        rs = results[lib]
        done = [r for r in rs if not r["skipped"]]
        clean = sum(1 for r in done if not r["degraded"])
        cpu = sum(r["secs"] for r in done)
        kb = sum(r["bytes"] for r in done) / 1024
        print(f"{lib:10s} {len(done):7d} {clean:6d} {len(done)-clean:9d} {len(rs)-len(done):8d} {cpu:7.1f} {kb/cpu if cpu else 0:10.1f}")
    print("wall seconds:", {k: round(v, 1) for k, v in wall.items()})

    if "tokscan" in results:
        base = {r["file"]: r for r in results["tokscan"]}
        for lib in libs:
            if lib == "tokscan":
                continue
            same = diff = 0
            jac = []
            for r in results[lib]:
                if r["skipped"]:
                    continue
                A, B = set(r["refs"]), set(base[r["file"]]["refs"])
                same += A == B
                diff += A != B
                jac.append(len(A & B) / len(A | B) if A | B else 1.0)
            print(f"agreement {lib} vs tokscan: identical ref sets {same}/{same+diff} files; mean Jaccard {sum(jac)/len(jac):.3f}")

    dyn = sum(1 for r in results[libs[-1]] if r.get("dynamic_sql"))
    print(f"files with dynamic SQL markers (EXEC(...) / sp_executesql): {dyn}")
    errs: dict[str, int] = {}
    for lib in libs:
        for r in results[lib]:
            if r.get("error"):
                errs[f"{lib}: {re.sub(r'[0-9]+', 'N', r['error'])[:70]}"] = errs.get(f"{lib}: {re.sub(r'[0-9]+', 'N', r['error'])[:70]}", 0) + 1
    print("most common errors:")
    for k, v in sorted(errs.items(), key=lambda kv: -kv[1])[:8]:
        print(f"  {v:4d}  {k}")
    skipped = [(r["file"], r["bytes"]) for r in results[libs[0]] if r["skipped"]]
    print(f"skipped by parsers (> {a.cap_kb} KB): {len(skipped)} files, {sum(b for _, b in skipped)/1024:.0f} KB:", [f"{Path(n).name} ({b//1024} KB)" for n, b in skipped[:6]])

    if a.out:
        Path(a.out).write_text(json.dumps(results))
        print("wrote", a.out)


if __name__ == "__main__":
    main()
