"""Smoke and correctness tests for the storage spike at tiny scale (so the script cannot silently rot)."""
from __future__ import annotations

import sqlite3

import numpy as np
import pytest
from scipy.sparse import csr_matrix

import storage_spike as sp

N, E = 3000, 15000


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("spike") / "g.sqlite"
    sp.build(path, N, E, "int", {})
    return path


def test_build_creates_consistent_database(db):
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == N
    assert con.execute("SELECT COUNT(*) FROM edges").fetchone()[0] > E * 0.99          # self-loops are dropped
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_csr_bfs_matches_recursive_cte_on_sqlite(db):
    """The in-memory traversal and the SQL recursive CTE must report the same impact set size."""
    con = sqlite3.connect(db)
    arr = np.array(con.execute("SELECT src, dst FROM edges").fetchall(), dtype=np.int64)
    a_in = csr_matrix((np.ones(len(arr), dtype=np.int8), (arr[:, 1], arr[:, 0])), shape=(N, N))   # callers of i
    cte = """WITH RECURSIVE up(id, d) AS (SELECT ?, 0 UNION SELECT e.src, up.d + 1 FROM up JOIN edges e ON e.dst = up.id WHERE up.d < ?)
             SELECT COUNT(DISTINCT id) FROM up"""
    for start in (3, 100, 2500, 2999):
        for depth in (1, 2, 4):
            assert sp.bfs_levels(a_in, start, depth) == con.execute(cte, (start, depth)).fetchone()[0], (start, depth)


def test_bfs_on_a_tiny_known_graph():
    # 0 -> 1 -> 2 -> 3 and 4 -> 2 ; callers of 3 within 1, 2, 3 hops
    src, dst = np.array([0, 1, 2, 4]), np.array([1, 2, 3, 2])
    a_in = csr_matrix((np.ones(4, dtype=np.int8), (dst, src)), shape=(5, 5))
    assert sp.bfs_levels(a_in, 3, 1) == 2            # {3, 2}
    assert sp.bfs_levels(a_in, 3, 2) == 4            # {3, 2, 1, 4}
    assert sp.bfs_levels(a_in, 3, 5) == 5            # everything


def test_text_key_variant_builds(tmp_path):
    results: dict = {}
    sp.build(tmp_path / "t.sqlite", 500, 2500, "text", results)
    assert results["db_mb"] > 0
