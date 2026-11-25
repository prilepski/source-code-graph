"""Coverage by adapter and by technology (design doc 9.6 and 10): the numbers add up to the database's totals, the build report and the viewer's
Coverage view carry the same numbers, and unresolved references are broken down by reason."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

import qgraph as g
from legacy_graph import config, orchestrator
from legacy_graph.query import GraphStore, QueryEngine
from legacy_graph.query.breakdown import NO_SOURCE, coverage_breakdown

sys.path.insert(0, str(Path(__file__).parent.parent / "e2e"))
from test_build_pipeline import build, world  # noqa: E402,F401  (the two-repository fixture and its helper)


def two_producers(tmp_path):
    """The shared fixture graph, with CALLS edges and the unresolved reference attributed to other adapters."""
    edges = [dict(e, producer="codegraph@1") if e["rel"] == "CALLS" else e for e in g.EDGES]
    unresolved = [dict(u, producer="xml@1") for u in g.UNRESOLVED]
    unresolved.append({"text": "ProgId.Late", "kind": "late_bound_createobject", "file": "shop/src/Orders/OrderService.cs", "line": 3, "producer": "vb6-asp@1"})   # no node it came from
    errors = g.ERRORS + [{"producer": "tsql@1", "file": "shop/db/Tables/Orders.sql", "line": 2, "message": "x"}] * 2
    return g.build_db(tmp_path, edges=edges, unresolved=unresolved, errors=errors, sub="bd")


def test_every_count_adds_up_to_the_database_totals(tmp_path):
    db = two_producers(tmp_path)
    con = sqlite3.connect(db)
    bd = coverage_breakdown(con)
    n_nodes, n_edges, n_unres, n_err = (con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("nodes", "edges", "unresolved", "errors"))
    con.close()
    ad, tech = bd["by_adapter"], bd["by_technology"]
    assert sum(a["nodes"] for a in ad.values()) == sum(t["nodes"] for t in tech.values()) == n_nodes
    assert sum(a["edges"] for a in ad.values()) == sum(t["edges"] for t in tech.values()) == n_edges
    assert sum(a["unresolved"]["total"] for a in ad.values()) == sum(t["unresolved"]["total"] for t in tech.values()) == n_unres
    assert sum(a["parse_errors"] for a in ad.values()) == n_err
    for group in (ad, tech):
        for row in group.values():
            assert sum(row["unresolved"]["by_kind"].values()) == row["unresolved"]["total"]


def test_adapters_and_technologies_are_attributed_correctly(tmp_path):
    con = sqlite3.connect(two_producers(tmp_path))
    bd = coverage_breakdown(con)
    con.close()
    ad, tech = bd["by_adapter"], bd["by_technology"]
    assert set(ad) == {"fixture@1", "codegraph@1", "xml@1", "vb6-asp@1", "tsql@1"}
    assert ad["codegraph@1"]["nodes"] == 0 and ad["codegraph@1"]["edges"] == sum(1 for e in g.EDGES if e["rel"] == "CALLS")
    assert ad["xml@1"]["unresolved"] == {"total": 1, "by_kind": {"ibatis_include_not_found": 1}}
    assert ad["vb6-asp@1"]["unresolved"]["by_kind"] == {"late_bound_createobject": 1} and ad["tsql@1"]["parse_errors"] == 2
    assert ad["fixture@1"]["parse_errors"] == 1
    # the unresolved reference found in an iBATIS statement belongs to that technology; one without a source node is not attributed to any
    assert tech["iBATIS / XML / services"]["unresolved"]["by_kind"] == {"ibatis_include_not_found": 1}
    assert tech[NO_SOURCE]["unresolved"]["by_kind"] == {"late_bound_createobject": 1} and tech[NO_SOURCE]["nodes"] == 0
    assert tech["SQL"]["nodes"] > 0 and tech[".NET"]["nodes"] > 0
    # an edge is counted under the technology of its source node: all CALLS start at .NET methods
    assert tech[".NET"]["edges"] >= sum(1 for e in g.EDGES if e["rel"] == "CALLS")


def test_the_viewer_query_returns_the_breakdown_next_to_the_totals(tmp_path):
    e = QueryEngine(GraphStore(two_producers(tmp_path)))
    details, stats = e.coverage_details(), e.graph_stats()
    assert details["breakdown"]["by_adapter"]["tsql@1"]["parse_errors"] == 2
    assert sum(a["nodes"] for a in details["breakdown"]["by_adapter"].values()) == stats["nodes"]["total"]
    assert {p for p in stats["nodes"]["by_producer"]} <= set(details["breakdown"]["by_adapter"])


def test_the_build_report_and_the_viewer_carry_the_same_numbers(world, tmp_path):
    res = build(world, tmp_path / "out", tmp_path)
    cov = json.loads((res.layout.reports / "coverage.json").read_text(encoding="utf-8"))
    e = QueryEngine(GraphStore.from_output_dir(res.layout.root))
    assert cov["by_adapter"] == e.coverage_details()["breakdown"]["by_adapter"]
    assert cov["by_technology"] == e.coverage_details()["breakdown"]["by_technology"]
    fixture = cov["by_adapter"]["fixture-sql@1.0"]
    assert fixture["parse_errors"] == 1 and fixture["nodes"] > 0 and fixture["edges"] > 0
    assert sum(a["nodes"] for a in cov["by_adapter"].values()) == cov["nodes"] and sum(a["edges"] for a in cov["by_adapter"].values()) == cov["edges"]
    md = (res.layout.reports / "coverage.md").read_text(encoding="utf-8")
    assert "## By adapter" in md and "## By technology" in md and "| fixture-sql@1.0 |" in md and "| SQL |" in md


def test_the_coverage_view_shows_the_breakdown():
    """The page itself is not run in CI (no browser); this keeps the view wired to the API field."""
    src = (Path(__file__).parents[2] / "src" / "legacy_graph" / "viewer" / "web" / "js" / "views" / "coverage.mjs").read_text(encoding="utf-8")
    assert "details.breakdown" in src and "'By adapter'" in src and "'By technology'" in src and "by_kind" in src
