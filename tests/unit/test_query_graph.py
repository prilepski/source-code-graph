"""The in-memory CSR graph against plain-Python references on random graphs, and the SQL path against the in-memory path."""
from __future__ import annotations

import random
from collections import deque
from itertools import product
from pathlib import Path

import pytest

import qgraph
from legacy_graph import assemble, loader, schema_def
from legacy_graph.query import GraphStore, QueryEngine
from legacy_graph.query.trust import TrustFilter

ORIGINS = ["first-party", "first-party", "first-party", "vendor", "generated"]
EVID = [("parser", "CALLS"), ("regex", "CALLS"), ("codegraph", "CALLS"), ("llm", "LIKELY_CALLS")]


def random_graph(seed: int, n: int = 40, m: int = 140):
    rnd = random.Random(seed)
    nodes = [qgraph.node(f"dotnet:a:T{i}.M()", "DotnetMethod", f"M{i}", origin=rnd.choice(ORIGINS)) for i in range(n)]
    ids = [x["id"] for x in nodes]
    edges, seen = [], set()
    for _ in range(m):
        a, b = rnd.choice(ids), rnd.choice(ids)
        ev, rel = rnd.choice(EVID)
        conf = rnd.choice([0.5, 0.7, 0.8, 0.9, 1.0])
        key = (a, b, rel, ev, conf)
        if a == b or key in seen:
            continue
        seen.add(key)
        extra = {"model": "m", "prompt_version": "p"} if ev == "llm" else {}
        edges.append(qgraph.edge(rel, a, b, ev, conf, "shop/f.cs", rnd.randint(1, 99), **extra))
    return nodes, edges


def build(tmp: Path, seed: int):
    nodes, edges = random_graph(seed)
    return qgraph.build_db(tmp, nodes=nodes, edges=edges, unresolved=[], errors=[], sub=f"r{seed}"), nodes, edges


def reference_graph(engine, trust: dict):
    """Allowed adjacency computed straight from the database rows with the documented filter semantics."""
    with engine.store.session() as s:
        rows = s.con.execute("SELECT e.src, e.dst, t.name, c.name, e.confidence FROM edges e JOIN rel_types t ON t.id = e.rel_id "
                             "JOIN evidence_classes c ON c.id = e.evidence_class_id ORDER BY e.rowid").fetchall()
        origin = {r[0]: r[1] for r in s.con.execute("SELECT n.id, o.name FROM nodes n JOIN origins o ON o.id = n.origin_id")}
    mc = trust.get("min_confidence", 0.8)
    likely = trust.get("include_likely", False)
    vendor = trust.get("include_vendor", False)
    evs = set(trust.get("evidence_classes") or [x[0] for x in EVID if likely or x[0] != "llm"])
    adj = []
    for src, dst, rel, ev, conf in rows:
        if conf < mc or ev not in evs or (rel.startswith("LIKELY_") and not likely):
            continue
        adj.append((src, dst))
    return adj, origin, vendor


def ref_bfs(adj, origin, vendor, seeds, direction, depth):
    nxt: dict[int, list[int]] = {}
    for a, b in adj:
        u, v = (a, b) if direction == "out" else (b, a)
        nxt.setdefault(u, []).append(v)
    dist = {s: 0 for s in seeds}
    q = deque(seeds)
    while q:
        u = q.popleft()
        if dist[u] >= depth:
            continue
        for v in nxt.get(u, []):
            if v in dist or (origin[v] == "vendor" and not vendor):
                continue
            dist[v] = dist[u] + 1
            q.append(v)
    return dist


def ref_paths(adj, origin, vendor, a, b, direction, maxd):
    """All shortest paths as node sequences."""
    nxt: dict[int, set[int]] = {}
    for x, y in adj:
        if direction in ("out", "any"):
            nxt.setdefault(x, set()).add(y)
        if direction in ("in", "any"):
            nxt.setdefault(y, set()).add(x)
    allowed = lambda v: v in (a, b) or origin[v] != "vendor" or vendor
    dist = {a: 0}
    q = deque([a])
    while q:
        u = q.popleft()
        for v in sorted(nxt.get(u, ())):
            if v not in dist and allowed(v) and dist[u] < maxd:
                dist[v] = dist[u] + 1
                q.append(v)
    if b not in dist:
        return None, []
    L = dist[b]
    out: list[list[int]] = []

    def walk(u, path):
        if u == b:
            out.append(path)
            return
        for v in sorted(nxt.get(u, ())):
            if allowed(v) and dist.get(v) == dist[u] + 1:
                walk(v, path + [v])
    walk(a, [a])
    return L, [p for p in out if len(p) == L + 1]


TRUSTS = [{}, {"min_confidence": 0.5}, {"include_vendor": True}, {"include_likely": True, "min_confidence": 0.5},
          {"evidence_classes": ["parser"], "min_confidence": 0.5}, {"min_confidence": 1.0}]


@pytest.mark.parametrize("seed", range(6))
def test_csr_expansion_matches_a_python_bfs(tmp_path, seed):
    path, _, _ = build(tmp_path, seed)
    eng = QueryEngine(GraphStore(path))
    rnd = random.Random(seed)
    for trust, direction, depth in product(TRUSTS, ("out", "in"), (1, 2, 4)):
        adj, origin, vendor = reference_graph(eng, trust)
        with eng.store.session(TrustFilter.from_args(trust)) as s:
            g = eng._csr(s)
            seeds = sorted(rnd.sample(sorted(origin), 3))
            mask = g.edge_mask(s.trust, None)
            res = g.bfs(seeds, direction, mask, g.allowed_nodes(s.trust, seeds), depth)
            want = ref_bfs(adj, origin, vendor, seeds, direction, depth)
            # seeds are always allowed even when vendor; the reference lets seeds in by construction
            assert {n: res.depth[n] for n in res.order} == want, (trust, direction, depth, seeds)
            # every parent edge really connects the node to something one level closer, and passes the filters
            for node, pos in res.parent_edge.items():
                a, b = int(g.src[pos]), int(g.dst[pos])
                near = a if direction == "out" else b
                far = b if direction == "out" else a
                assert far == node and res.depth[near] == res.depth[node] - 1 and mask[pos]
            assert res.order == sorted(res.order, key=lambda n: (res.depth[n], n))


@pytest.mark.parametrize("seed", range(6))
def test_sql_one_hop_path_agrees_with_the_in_memory_path(tmp_path, seed):
    path, nodes, _ = build(tmp_path, seed)
    eng = QueryEngine(GraphStore(path))
    for trust in TRUSTS:
        with eng.store.session(TrustFilter.from_args(trust)) as s:
            g = eng._csr(s)
            rel_ids = sorted(s.lk.rels.values())
            for node_id in range(1, len(nodes) + 1, 3):
                for direction in ("out", "in"):
                    via_sql = eng._expand(s, [node_id], direction, rel_ids, 1)
                    mask = g.edge_mask(s.trust, tuple(rel_ids))
                    res = g.bfs([node_id], direction, mask, g.allowed_nodes(s.trust, [node_id]), 1)
                    want = [n for n in res.order if n != node_id]
                    assert via_sql.found == want
                    # the evidence edge chosen for each node is the same one (best confidence, then lowest edge id)
                    assert {n: via_sql.via[n] for n in want} == {n: int(g.rowid[res.parent_edge[n]]) for n in want}


@pytest.mark.parametrize("seed", range(6))
def test_shortest_paths_match_a_python_enumeration(tmp_path, seed):
    path, nodes, _ = build(tmp_path, seed)
    eng = QueryEngine(GraphStore(path))
    rnd = random.Random(100 + seed)
    for trust, direction in product(TRUSTS[:4], ("out", "in", "any")):
        adj, origin, vendor = reference_graph(eng, trust)
        with eng.store.session(TrustFilter.from_args(trust)) as s:
            g = eng._csr(s)
            mask = g.edge_mask(s.trust, None)
            for _ in range(6):
                a, b = rnd.sample(sorted(origin), 2)
                ok = g.allowed_nodes(s.trust, [a, b])
                paths, length, cut = g.shortest_paths(a, b, direction, mask, ok, 6, 1000)
                if direction == "in":                      # "in" follows edges backwards: the reference walks the transposed graph
                    rl, rp = ref_paths([(y, x) for x, y in adj], origin, vendor, a, b, "out", 6)
                else:
                    rl, rp = ref_paths(adj, origin, vendor, a, b, direction, 6)
                assert length == rl, (trust, direction, a, b)
                got = set()
                for p in paths:
                    seq, cur = [a], a
                    for pos in p:
                        s_, t_ = int(g.src[pos]), int(g.dst[pos])
                        assert mask[pos]
                        cur = t_ if direction == "out" else s_ if direction == "in" else (t_ if s_ == cur else s_)
                        seq.append(cur)
                    got.add(tuple(seq))
                assert got == {tuple(p) for p in rp} and not cut


def test_a_larger_graph_gives_the_same_answers_on_both_paths(tmp_path):
    """Scale smoke test: 12,000 nodes, 60,000 edges, a hub. Built straight through the loader (no JSONL)."""
    rnd = random.Random(7)
    n, m = 12_000, 60_000
    nodes = [{"type": "node", "id": f"dotnet:a:T{i}.M()", "label": "DotnetMethod", "props": {"name": f"M{i}"}, "file": None, "line": None,
              "origin": "first-party", "producer": "gen@1"} for i in range(n)]
    nodes.sort(key=lambda x: x["id"])
    ids = [x["id"] for x in nodes]
    seen, edges = set(), []
    hub = ids[0]
    while len(edges) < m:
        a, b = (rnd.choice(ids), hub) if rnd.random() < 0.05 else (rnd.choice(ids), rnd.choice(ids))
        if a == b or (a, b) in seen:
            continue
        seen.add((a, b))
        edges.append({"rel": "CALLS", "from": a, "to": b, "evidence_class": "parser", "confidence": 1.0, "producer": "gen@1", "file": None,
                      "line": None, "snippet": None, "model": None, "prompt_version": None})
    edges.sort(key=lambda e: (e["rel"], e["from"], e["to"]))
    data = assemble.Assembled(nodes=nodes, edges=edges)
    path = tmp_path / "big" / "codegraph.sqlite"
    loader.build_database(path, data, schema_def.load_schema(), ["shop"])
    eng = QueryEngine(GraphStore(path))
    r = eng.callers_of(hub, depth=3, limit=500)
    adj_in: dict[str, list[str]] = {}
    for e in edges:
        adj_in.setdefault(e["to"], []).append(e["from"])
    dist = {hub: 0}
    q = deque([hub])
    while q:
        u = q.popleft()
        if dist[u] >= 3:
            continue
        for v in adj_in.get(u, []):
            if v not in dist:
                dist[v] = dist[u] + 1
                q.append(v)
    assert r["total_found"] == len(dist) - 1 and r["total_found"] > 1000
    assert eng.graph_loaded()
    one = eng.callers_of(hub, depth=1, limit=500)
    assert one["total_found"] == len(adj_in[hub]) == sum(1 for d in dist.values() if d == 1)
    far = max(dist, key=lambda k: (dist[k], k))
    assert eng.trace_path(far, hub, max_depth=3)["shortest_length"] == dist[far]


def test_the_traversal_cap_truncates_and_says_so(tmp_path):
    path, _, _ = build(tmp_path, 3)
    eng = QueryEngine(GraphStore(path))
    with eng.store.session(TrustFilter.from_args({"min_confidence": 0.5})) as s:
        g = eng._csr(s)
        mask = g.edge_mask(s.trust, None)
        ok = g.allowed_nodes(s.trust, [1])
        full = g.bfs([1], "out", mask, ok, 6)
        capped = g.bfs([1], "out", mask, ok, 6, max_nodes=5)
        assert len(full.order) > 5 and not full.truncated
        assert capped.truncated and capped.order == full.order[:5]          # the cut keeps the nodes closest to the start, in id order
