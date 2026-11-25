"""The in-memory graph path (design doc 4.3): numpy CSR adjacency, one per direction, and level-synchronous shortest paths (numpy only; see the
decision log in the design doc for why scipy is not used).

Loaded lazily from SQLite and rebuilt when the database content hash changes. Only the structure and the filter columns are held
(source, target, relationship, evidence class, confidence, origin); node and edge details are read from SQLite when a result is built.
Trust filters are applied during traversal: an edge is followed only if it passes the edge mask (confidence, evidence class,
relationship set) and its far endpoint is an allowed origin. The starting nodes are always allowed.

Determinism: frontiers are processed in node-id order and the edge chosen as a node's parent is the best by (confidence, lowest edge
position), so the same database and request always give the same answer.
"""
from __future__ import annotations

import sqlite3
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from .db import ResolvedTrust

HARD_MAX_DEPTH = 12
HARD_MAX_NODES = 20_000


@dataclass
class Bfs:
    """Result of a breadth-first expansion. Arrays are indexed by node id."""
    order: list[int]              # reached nodes (seeds first), in discovery order: by depth, then node id
    depth: dict[int, int]
    parent_edge: dict[int, int]   # node id -> edge POSITION that reached it (absent for seeds)
    truncated: bool
    frontier_open: int            # nodes at the depth limit that still have edges to unvisited nodes (the traversal could go on)


class CsrGraph:
    def __init__(self, con: sqlite3.Connection, content_hash: str):
        self.content_hash = content_hash
        max_node = con.execute("SELECT COALESCE(MAX(id), 0) FROM nodes").fetchone()[0]
        self.n = int(max_node) + 1
        self.node_origin = np.full(self.n, -1, dtype=np.int16)
        self.node_label = np.full(self.n, -1, dtype=np.int16)
        for chunk in _chunks(con.execute("SELECT id, label_id, origin_id FROM nodes ORDER BY id")):
            a = np.array(chunk, dtype=np.int64)
            self.node_label[a[:, 0]] = a[:, 1]
            self.node_origin[a[:, 0]] = a[:, 2]
        m = int(con.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
        self.m = m
        self.rowid = np.empty(m, dtype=np.int64)
        self.src = np.empty(m, dtype=np.int32)
        self.dst = np.empty(m, dtype=np.int32)
        self.rel = np.empty(m, dtype=np.int16)
        self.ev = np.empty(m, dtype=np.int16)
        self.conf = np.empty(m, dtype=np.float64)
        pos = 0
        for chunk in _chunks(con.execute("SELECT rowid, src, dst, rel_id, evidence_class_id, confidence FROM edges ORDER BY rowid")):
            k = len(chunk)
            cols = list(zip(*chunk))
            self.rowid[pos:pos + k] = cols[0]
            self.src[pos:pos + k] = cols[1]
            self.dst[pos:pos + k] = cols[2]
            self.rel[pos:pos + k] = cols[3]
            self.ev[pos:pos + k] = cols[4]
            self.conf[pos:pos + k] = cols[5]
            pos += k
        # CSR in both directions: edge positions sorted by source (forward) and by target (reverse). Stable, so ties keep edge order.
        self.fwd_order = np.argsort(self.src, kind="stable")
        self.fwd_ptr = np.zeros(self.n + 1, dtype=np.int64)
        np.cumsum(np.bincount(self.src, minlength=self.n), out=self.fwd_ptr[1:])
        self.rev_order = np.argsort(self.dst, kind="stable")
        self.rev_ptr = np.zeros(self.n + 1, dtype=np.int64)
        np.cumsum(np.bincount(self.dst, minlength=self.n), out=self.rev_ptr[1:])
        self._masks: OrderedDict[tuple, np.ndarray] = OrderedDict()

    # ------------------------------------------------------------------------------------------------------ masks
    def edge_mask(self, trust: ResolvedTrust, rel_ids: tuple[int, ...] | None) -> np.ndarray:
        """Edges that pass the confidence, evidence-class and relationship filters. Cached (small LRU)."""
        key = (trust.min_confidence, trust.ev_ids, trust.blocked_rel_ids, rel_ids)
        hit = self._masks.get(key)
        if hit is not None:
            self._masks.move_to_end(key)
            return hit
        mask = (self.conf >= trust.min_confidence) & np.isin(self.ev, np.array(trust.ev_ids, dtype=np.int16))
        if trust.blocked_rel_ids:
            mask &= ~np.isin(self.rel, np.array(trust.blocked_rel_ids, dtype=np.int16))
        if rel_ids is not None:
            mask &= np.isin(self.rel, np.array(rel_ids, dtype=np.int16))
        self._masks[key] = mask
        while len(self._masks) > 8:
            self._masks.popitem(last=False)
        return mask

    def allowed_nodes(self, trust: ResolvedTrust, always: list[int] | None = None) -> np.ndarray:
        ok = np.isin(self.node_origin, np.array(trust.origin_ids, dtype=np.int16))
        if always:
            ok[np.array(always, dtype=np.int64)] = True
        return ok

    # ------------------------------------------------------------------------------------------------------ traversal
    def _gather(self, ptr: np.ndarray, order: np.ndarray, nodes: np.ndarray) -> np.ndarray:
        starts, ends = ptr[nodes], ptr[nodes + 1]
        counts = ends - starts
        total = int(counts.sum())
        if total == 0:
            return np.empty(0, dtype=np.int64)
        offsets = np.repeat(starts - (np.cumsum(counts) - counts), counts) + np.arange(total)
        return order[offsets]

    def bfs(self, seeds: list[int], direction: str, mask: np.ndarray, node_ok: np.ndarray, max_depth: int,
            max_nodes: int = HARD_MAX_NODES) -> Bfs:
        """Breadth-first expansion from `seeds` along edges (direction "out") or against them ("in")."""
        ptr, order, near, far = ((self.fwd_ptr, self.fwd_order, self.src, self.dst) if direction == "out"
                                 else (self.rev_ptr, self.rev_order, self.dst, self.src))
        seen = np.zeros(self.n, dtype=bool)
        seed_arr = np.array(sorted(set(seeds)), dtype=np.int64)
        seen[seed_arr] = True
        reached = [int(x) for x in seed_arr]
        depth = {x: 0 for x in reached}
        parent: dict[int, int] = {}
        frontier, truncated, level, open_ = seed_arr, False, 0, 0
        while frontier.size:
            pos = self._gather(ptr, order, frontier)
            pos = pos[mask[pos]]
            nxt = far[pos]
            keep = node_ok[nxt] & ~seen[nxt]
            if level >= max_depth:
                open_ = int(np.unique(near[pos[keep]]).size)
                break
            pos, nxt = pos[keep], nxt[keep]
            if pos.size == 0:
                break
            # best edge per newly reached node: highest confidence, then lowest position
            o = np.lexsort((pos, -self.conf[pos], nxt))
            pos, nxt = pos[o], nxt[o]
            first = np.concatenate(([True], nxt[1:] != nxt[:-1]))
            nodes, edges = nxt[first], pos[first]                 # sorted by node id
            room = max_nodes - len(reached)
            if nodes.size > room:
                nodes, edges, truncated = nodes[:max(room, 0)], edges[:max(room, 0)], True
            level += 1
            seen[nodes] = True
            for nid, e in zip(nodes.tolist(), edges.tolist()):
                reached.append(nid)
                depth[nid] = level
                parent[nid] = e
            if truncated:
                break
            frontier = nodes.astype(np.int64)
        return Bfs(reached, depth, parent, truncated, open_)

    def leaf_flags(self, nodes: list[int], direction: str, mask: np.ndarray, node_ok: np.ndarray) -> dict[int, bool]:
        """For each node: True when it has NO allowed edge in `direction` (so it is where a chain ends)."""
        ptr, order, far = (self.fwd_ptr, self.fwd_order, self.dst) if direction == "out" else (self.rev_ptr, self.rev_order, self.src)
        out = {}
        for v in nodes:
            pos = order[ptr[v]:ptr[v + 1]]
            pos = pos[mask[pos]]
            out[v] = not bool(node_ok[far[pos]].any()) if pos.size else True
        return out

    # ------------------------------------------------------------------------------------------------------ paths
    def _sides(self, direction: str) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
        out = (self.fwd_ptr, self.fwd_order, self.dst)
        inn = (self.rev_ptr, self.rev_order, self.src)
        return [out] if direction == "out" else [inn] if direction == "in" else [out, inn]

    def distances(self, start: int, direction: str, mask: np.ndarray, node_ok: np.ndarray, limit: int) -> np.ndarray:
        """Number of steps from `start` to every node (-1 = not reached within `limit`), over the allowed edges."""
        dist = np.full(self.n, -1, dtype=np.int32)
        dist[start] = 0
        frontier, level = np.array([start], dtype=np.int64), 0
        while frontier.size and level < limit:
            parts = []
            for ptr, order, far in self._sides(direction):
                pos = self._gather(ptr, order, frontier)
                nb = far[pos[mask[pos]]]
                parts.append(nb[node_ok[nb]])
            nb = np.unique(np.concatenate(parts))
            nb = nb[dist[nb] < 0]
            level += 1
            dist[nb] = level
            frontier = nb.astype(np.int64)
        return dist

    def shortest_paths(self, a: int, b: int, direction: str, mask: np.ndarray, node_ok: np.ndarray, max_depth: int,
                       max_paths: int) -> tuple[list[list[int]], int | None, bool]:
        """All shortest paths from `a` to `b` (up to `max_paths`), each a list of edge POSITIONS, plus the length (None if no path
        within `max_depth`) and whether the enumeration was cut at `max_paths`. direction "out" follows edges, "in" follows them
        backwards, "any" ignores direction. Unweighted, so two level-by-level searches (from `a` and from `b`) mark the nodes that lie on
        a shortest path; the paths are then enumerated in that layered graph."""
        ds = self.distances(a, direction, mask, node_ok, max_depth)
        if ds[b] < 0:
            return [], None, False
        length = int(ds[b])
        back = {"out": "in", "in": "out", "any": "any"}[direction]
        dt = self.distances(b, back, mask, node_ok, length)
        on = (ds >= 0) & (dt >= 0) & (ds + dt == length)
        paths: list[list[int]] = []
        cut = False

        def step_edges(u: int) -> list[tuple[int, int]]:
            """(edge position, next node) leaving u in the traversal direction, on a shortest path; the best edge per next node."""
            cands = []
            for ptr, order, far in self._sides(direction):
                p = order[ptr[u]:ptr[u + 1]]
                p = p[mask[p]]
                cands += [(int(e), int(v)) for e, v in zip(p.tolist(), far[p].tolist())]
            good = [(e, v) for e, v in cands if node_ok[v] and on[v] and ds[v] == ds[u] + 1 and dt[v] == dt[u] - 1]
            good.sort(key=lambda ev: (ev[1], -self.conf[ev[0]], ev[0]))
            best: dict[int, tuple[int, int]] = {}
            for e, v in good:                                    # parallel edges are not distinct paths: keep the best one
                best.setdefault(v, (e, v))
            return list(best.values())

        stack: list[tuple[int, list[int]]] = [(a, [])]
        while stack:
            u, path = stack.pop()
            if u == b:
                paths.append(path)
                if len(paths) >= max_paths:
                    cut = bool(stack)
                    break
                continue
            for e, v in reversed(step_edges(u)):
                stack.append((v, path + [e]))
        return paths, length, cut


def _chunks(cursor, size: int = 200_000):
    while True:
        rows = cursor.fetchmany(size)
        if not rows:
            return
        yield rows
