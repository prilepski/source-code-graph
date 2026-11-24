"""Storage spike: SQLite (+ in-memory graph) at realistic scale. Design doc section 11, Phase 0.

Questions answered:
  1. Is SQLite fast enough for bounded queries (1-hop) and for recursive-CTE impact queries?
  2. How big is the db, and how long does the build take, with TEXT keys (the doc's schema) vs INTEGER keys?
  3. How much memory and time does an in-memory graph (igraph / rustworkx) need, and how fast are
     depth-limited traversals and shortest paths on it?

Synthetic data: heavy-tailed in-degree (a few hub nodes referenced by very many others, like core tables),
uniform out-degree, 8 relationship types. Cycles are possible. Edge payload: rel, confidence, line.
Real edges also carry file/snippet evidence, so real databases will be somewhat larger.

Usage:  python storage_spike.py --nodes 1000000 --edges 5000000 --keys int|text [--db PATH] [--quick]
"""
from __future__ import annotations

import argparse
import os
import random
import sqlite3
import statistics
import time
from pathlib import Path

import numpy as np
import psutil

REL = ["CALLS", "READS", "WRITES", "EXECUTES", "REFERENCES_PROJECT", "INCLUDES", "IMPORTS", "DEPENDS_ON"]
PROC = psutil.Process()


def rss_mb() -> float:
    return PROC.memory_info().rss / 1048576


def timed(label: str, fn, results: dict):
    t = time.perf_counter()
    out = fn()
    dt = time.perf_counter() - t
    results[label] = dt
    print(f"  {label:44s} {dt:9.2f} s")
    return out


def gen_edges(n: int, e: int, seed: int = 1):
    rng = np.random.default_rng(seed)
    src = rng.integers(0, n, e, dtype=np.int64)
    dst = (n * rng.random(e) ** 3).astype(np.int64)       # heavy tail: low ids are hubs
    rel = rng.integers(0, len(REL), e, dtype=np.int8)
    keep = src != dst
    return src[keep], dst[keep], rel[keep], np.round(rng.random(int(keep.sum())), 2), rng.integers(1, 5000, int(keep.sum()))


def node_text_id(i: int) -> str:
    return f"dotnet:Aqs.Module{i % 500}:Ns{i % 97}.Class{i % 1013}.Method{i}(System.String,System.Int32)"


def build(db: Path, n: int, e: int, keys: str, results: dict):
    if db.exists():
        db.unlink()
    con = sqlite3.connect(db)
    con.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY; PRAGMA cache_size=-1000000;")
    text = keys == "text"
    if text:
        con.executescript("""
        CREATE TABLE nodes(id TEXT PRIMARY KEY, label TEXT NOT NULL, name TEXT NOT NULL, repo TEXT, file TEXT, line INTEGER);
        CREATE TABLE edges(src TEXT NOT NULL REFERENCES nodes(id), dst TEXT NOT NULL REFERENCES nodes(id), rel TEXT NOT NULL,
                           confidence REAL, line INTEGER);""")
    else:
        con.executescript("""
        CREATE TABLE nodes(id INTEGER PRIMARY KEY, label INTEGER NOT NULL, name TEXT NOT NULL, repo INTEGER, file INTEGER, line INTEGER);
        CREATE TABLE edges(src INTEGER NOT NULL REFERENCES nodes(id), dst INTEGER NOT NULL REFERENCES nodes(id), rel INTEGER NOT NULL,
                           confidence REAL, line INTEGER);""")
    src, dst, rel, conf, line = gen_edges(n, e)
    m = len(src)

    def ins_nodes():
        B = 200_000
        for a in range(0, n, B):
            if text:
                rows = [(node_text_id(i), "Method", f"Method{i}", "aqs", f"src/f{i % 20000}.cs", i % 3000)
                        for i in range(a, min(n, a + B))]
            else:   # label/repo/file are small integers referring to lookup tables
                rows = [(i, 0, f"Method{i}", 0, i % 20000, i % 3000) for i in range(a, min(n, a + B))]
            con.executemany("INSERT INTO nodes VALUES (?,?,?,?,?,?)", rows)
        con.commit()

    def ins_edges():
        B = 250_000
        for a in range(0, m, B):
            s, d, r, c, l = (x[a:a + B].tolist() for x in (src, dst, rel, conf, line))
            if text:
                rows = zip(map(node_text_id, s), map(node_text_id, d), (REL[x] for x in r), c, l)
            else:
                rows = zip(s, d, r, c, l)
            con.executemany("INSERT INTO edges VALUES (?,?,?,?,?)", rows)
        con.commit()

    timed("insert nodes", ins_nodes, results)
    timed("insert edges", ins_edges, results)
    timed("create index edges(src,rel)", lambda: con.execute("CREATE INDEX ix_src ON edges(src, rel)"), results)
    timed("create index edges(dst,rel)", lambda: con.execute("CREATE INDEX ix_dst ON edges(dst, rel)"), results)
    timed("PRAGMA foreign_key_check", lambda: con.execute("PRAGMA foreign_key_check").fetchall(), results)
    con.commit()
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()
    mb = os.path.getsize(db) / 1048576
    results["db_mb"] = mb
    print(f"  database size: {mb:,.0f} MB  ({n:,} nodes, {m:,} edges)")
    return m


def pick_starts(n: int, k: int, seed: int = 7):
    rnd = random.Random(seed)
    return [rnd.randrange(n // 2, n) for _ in range(k)]      # high ids = ordinary nodes (low ids are hubs)


def sql_queries(db: Path, n: int, keys: str, results: dict, quick: bool):
    text = keys == "text"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.execute("PRAGMA cache_size=-200000")
    key = (lambda i: node_text_id(i)) if text else (lambda i: i)
    starts = pick_starts(n, 40)
    hub = 3

    def stat(label, vals):
        vals = sorted(vals)
        p50, p95 = vals[len(vals) // 2], vals[int(len(vals) * 0.95) - 1]
        results[label] = (p50, p95)
        print(f"  {label:44s} p50 {p50*1000:9.1f} ms   p95 {p95*1000:9.1f} ms")

    def one_hop(i):
        return con.execute("SELECT e.src, e.rel, n.name FROM edges e JOIN nodes n ON n.id = e.src WHERE e.dst = ? LIMIT 1000", (key(i),)).fetchall()

    ts = []
    for i in starts:
        t = time.perf_counter(); one_hop(i); ts.append(time.perf_counter() - t)
    stat("SQL 1-hop callers (ordinary node)", ts)
    t = time.perf_counter(); r = one_hop(hub); results["hub_1hop"] = time.perf_counter() - t
    print(f"  {'SQL 1-hop callers (hub, LIMIT 1000)':44s} {results['hub_1hop']*1000:9.1f} ms  ({len(r)} rows)")

    cte = """WITH RECURSIVE up(id, d) AS (
               SELECT ?, 0
               UNION
               SELECT e.src, up.d + 1 FROM up JOIN edges e ON e.dst = up.id WHERE up.d < ?
             ) SELECT COUNT(DISTINCT id) FROM up"""
    for depth in (3, 5):
        ts, sizes, timeouts = [], [], 0
        for i in starts[: (10 if quick else 20)]:
            deadline = time.perf_counter() + 20
            con.set_progress_handler(lambda: 1 if time.perf_counter() > deadline else 0, 100_000)
            t = time.perf_counter()
            try:
                sizes.append(con.execute(cte, (key(i), depth)).fetchone()[0])
            except sqlite3.OperationalError:
                timeouts += 1
            ts.append(time.perf_counter() - t)
            con.set_progress_handler(None, 0)
        stat(f"SQL recursive CTE impact depth {depth}", ts)
        print(f"      result sizes: median {statistics.median(sizes) if sizes else 0:,.0f}, max {max(sizes) if sizes else 0:,}; "
              f"timeouts (>20 s): {timeouts}/{len(ts)}")
        results[f"cte{depth}_timeouts"] = timeouts
    for depth in (2, 3):                                       # worst case: start at a hub (core table)
        deadline = time.perf_counter() + 60
        con.set_progress_handler(lambda: 1 if time.perf_counter() > deadline else 0, 100_000)
        t = time.perf_counter()
        try:
            size = con.execute(cte, (key(hub), depth)).fetchone()[0]
            msg = f"{size:,} nodes"
        except sqlite3.OperationalError:
            msg = "TIMEOUT (>60 s)"
        con.set_progress_handler(None, 0)
        results[f"cte_hub{depth}"] = time.perf_counter() - t
        print(f"  {'SQL recursive CTE from hub, depth ' + str(depth):44s} {results[f'cte_hub{depth}']:9.2f} s   {msg}")
    con.close()


def load_arrays(db: Path, n: int, keys: str, results: dict):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    t = time.perf_counter()
    if keys == "text":
        # real loader must map text ids to dense ints: join through nodes.rowid
        q = "SELECT n1.rowid, n2.rowid FROM edges e JOIN nodes n1 ON n1.id = e.src JOIN nodes n2 ON n2.id = e.dst"
        nmax = con.execute("SELECT MAX(rowid) FROM nodes").fetchone()[0]
    else:
        q = "SELECT src, dst FROM edges"
        nmax = n
    arr = np.fromiter((v for row in con.execute(q) for v in row), dtype=np.int64).reshape(-1, 2)
    results["read_edges"] = time.perf_counter() - t
    print(f"  {'read edges from SQLite into numpy':44s} {results['read_edges']:9.2f} s  ({len(arr):,} edges)")
    con.close()
    return arr - (1 if keys == "text" else 0), (nmax if keys != "text" else nmax)


def bfs_levels(a, start: int, maxd: int) -> int:
    """Number of nodes within `maxd` hops of `start` (including start) over a scipy CSR adjacency matrix.
    Vectorised level-synchronous BFS: row i of `a` lists the neighbours reached from i."""
    indptr, indices = a.indptr, a.indices
    seen = np.zeros(a.shape[0], dtype=bool)
    seen[start] = True
    frontier = np.array([start], dtype=np.int64)
    total = 1
    for _ in range(maxd):
        st, en = indptr[frontier], indptr[frontier + 1]
        lens = en - st
        tot = int(lens.sum())
        if tot == 0:
            break
        offs = np.repeat(st - np.cumsum(np.r_[0, lens[:-1]]), lens) + np.arange(tot)
        nb = indices[offs]
        nb = np.unique(nb[~seen[nb]])
        seen[nb] = True
        frontier = nb.astype(np.int64)
        total += len(nb)
    return total


def memory_graphs(db: Path, n: int, keys: str, results: dict, quick: bool):
    import igraph
    import rustworkx as rx

    arr, nn = load_arrays(db, n, keys, results)
    starts = pick_starts(n, 40)
    base = rss_mb()

    # ---------- igraph ----------
    t = time.perf_counter()
    g = igraph.Graph(n=nn, edges=arr.tolist(), directed=True)
    results["igraph_build"] = time.perf_counter() - t
    results["igraph_rss"] = rss_mb() - base
    print(f"  {'igraph build':44s} {results['igraph_build']:9.2f} s   +{results['igraph_rss']:,.0f} MB RSS (incl. temp list)")

    def stat(label, vals):
        vals = sorted(vals)
        p50, p95 = vals[len(vals) // 2], vals[int(len(vals) * 0.95) - 1]
        results[label] = (p50, p95)
        print(f"  {label:44s} p50 {p50*1000:9.2f} ms   p95 {p95*1000:9.2f} ms")

    for depth in (3, 5):
        ts, sizes = [], []
        for i in starts:
            t = time.perf_counter()
            nb = g.neighborhood(i, order=depth, mode="in")
            ts.append(time.perf_counter() - t)
            sizes.append(len(nb))
        stat(f"igraph impact depth {depth}", ts)
        print(f"      result sizes: median {statistics.median(sizes):,.0f}, max {max(sizes):,}")
    for depth in (2, 3):
        t = time.perf_counter(); nb = g.neighborhood(3, order=depth, mode="in"); dt = time.perf_counter() - t
        print(f"  {'igraph impact from hub, depth ' + str(depth):44s} {dt*1000:9.1f} ms   {len(nb):,} nodes")
    rnd = random.Random(3)
    pairs = [(rnd.randrange(nn), rnd.randrange(nn)) for _ in range(30)]
    ts = []
    import warnings
    warnings.simplefilter("ignore")
    for a, b in pairs:
        t = time.perf_counter(); g.get_shortest_paths(a, to=b, mode="out", output="vpath"); ts.append(time.perf_counter() - t)
    stat("igraph shortest path (random pair)", ts)
    del g

    # ---------- rustworkx (reverse graph for upstream traversal) ----------
    base2 = rss_mb()
    t = time.perf_counter()
    rg = rx.PyDiGraph(multigraph=True, check_cycle=False)
    rg.add_nodes_from([None] * nn)
    rg.add_edges_from_no_data([(int(b), int(a)) for a, b in arr])       # reversed: dst -> src, so BFS goes upstream
    results["rx_build"] = time.perf_counter() - t
    results["rx_rss"] = rss_mb() - base2
    print(f"  {'rustworkx build (one direction)':44s} {results['rx_build']:9.2f} s   +{results['rx_rss']:,.0f} MB RSS (incl. temp list)")

    class V(rx.visit.BFSVisitor):
        def __init__(self, start, maxd):
            self.d = {start: 0}; self.maxd = maxd
        def tree_edge(self, e):
            u, v, _ = e
            self.d[v] = self.d[u] + 1
            if self.d[v] >= self.maxd:
                raise rx.visit.PruneSearch

    for depth in (3, 5):
        ts, sizes = [], []
        for i in starts:
            v = V(i, depth)
            t = time.perf_counter(); rx.bfs_search(rg, [i], v); ts.append(time.perf_counter() - t)
            sizes.append(len(v.d))
        stat(f"rustworkx impact depth {depth}", ts)
        print(f"      result sizes: median {statistics.median(sizes):,.0f}, max {max(sizes):,}")
    for depth in (2, 3):
        v = V(3, depth)
        t = time.perf_counter(); rx.bfs_search(rg, [3], v); dt = time.perf_counter() - t
        print(f"  {'rustworkx impact from hub, depth ' + str(depth):44s} {dt*1000:9.1f} ms   {len(v.d):,} nodes")
    ts = []
    for a, b in pairs:
        t = time.perf_counter()
        try:
            rx.dijkstra_shortest_paths(rg, b, a, weight_fn=lambda e: 1.0)
        except Exception:
            pass
        ts.append(time.perf_counter() - t)
    stat("rustworkx shortest path (random pair)", ts)
    del rg

    # ---------- numpy/scipy CSR (BSD): both directions, vectorised depth-limited BFS ----------
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra
    base3 = rss_mb()
    t = time.perf_counter()
    src, dst = arr[:, 0], arr[:, 1]
    ones = np.ones(len(arr), dtype=np.int8)
    a_in = csr_matrix((ones, (dst, src)), shape=(nn, nn))     # row i lists the sources pointing at i  (upstream / callers)
    a_out = csr_matrix((ones, (src, dst)), shape=(nn, nn))    # row i lists the targets of i          (downstream / callees)
    results["csr_build"] = time.perf_counter() - t
    results["csr_rss"] = rss_mb() - base3
    print(f"  {'scipy CSR build (both directions)':44s} {results['csr_build']:9.2f} s   +{results['csr_rss']:,.0f} MB RSS")

    for depth in (3, 5):
        ts, sizes = [], []
        for i in starts:
            t = time.perf_counter(); sizes.append(bfs_levels(a_in, i, depth)); ts.append(time.perf_counter() - t)
        stat(f"numpy-CSR impact depth {depth}", ts)
        print(f"      result sizes: median {statistics.median(sizes):,.0f}, max {max(sizes):,}")
    for depth in (2, 3):
        t = time.perf_counter(); size = bfs_levels(a_in, 3, depth); dt = time.perf_counter() - t
        print(f"  {'numpy-CSR impact from hub, depth ' + str(depth):44s} {dt*1000:9.1f} ms   {size:,} nodes")
    ts = []
    for a, b in pairs:
        t = time.perf_counter()
        dist = dijkstra(a_out, directed=True, indices=a, unweighted=True, limit=12)
        _ = dist[b]
        ts.append(time.perf_counter() - t)
    stat("scipy shortest path (BFS dist, limit 12)", ts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", type=int, default=1_000_000)
    ap.add_argument("--edges", type=int, default=5_000_000)
    ap.add_argument("--keys", choices=["int", "text"], default="int")
    ap.add_argument("--db", default=None)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--skip-build", action="store_true")
    ap.add_argument("--skip-memory", action="store_true")
    ap.add_argument("--skip-sql", action="store_true")
    a = ap.parse_args()
    db = Path(a.db or f"/tmp/storage-spike-{a.keys}-{a.nodes}-{a.edges}.sqlite")
    results: dict = {}
    print(f"== keys={a.keys} nodes={a.nodes:,} edges={a.edges:,}  db={db}")
    print("[build]")
    if not a.skip_build:
        build(db, a.nodes, a.edges, a.keys, results)
    if not a.skip_sql:
        print("[SQLite queries]")
        sql_queries(db, a.nodes, a.keys, results, a.quick)
    if not a.skip_memory:
        print("[in-memory graph]")
        memory_graphs(db, a.nodes, a.keys, results, a.quick)
    print(f"peak process RSS now: {rss_mb():,.0f} MB")


if __name__ == "__main__":
    main()
