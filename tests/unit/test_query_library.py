"""Query library over a hand-built graph (tests/qgraph.py): trust filters, resolution, discovery, traversal, domain tools, provenance, safety."""
from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

import qgraph as g
from legacy_graph.query import DatabaseError, GraphStore, QueryEngine, QueryError
from legacy_graph.query import redact
from legacy_graph.query.trust import TrustFilter


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    return g.build_db(tmp_path_factory.mktemp("query"))


@pytest.fixture(scope="module")
def eng(db):
    return QueryEngine(GraphStore(db))


def ids(res, key="nodes"):
    return [n["id"] for n in res[key]]


def reached(res):
    """Nodes found by an expansion (not the start)."""
    return {n["id"] for n in res["nodes"] if n.get("depth", 0) > 0}


# ------------------------------------------------------------------------------------------------------ trust filters
def test_default_filters_hide_low_confidence_vendor_and_likely_edges(eng):
    r = eng.callers_of(g.SAVE)
    assert reached(r) == {g.POST}                                    # VENDOR (vendor origin) and MYSTERY (LIKELY_CALLS, llm) are hidden
    assert r["filters"] == {"min_confidence": 0.8, "evidence_classes": ["codegraph", "config", "parser", "regex", "structural"],
                            "origins": ["demo", "first-party", "generated"], "include_vendor": False, "include_likely": False}


def test_each_filter_can_be_relaxed_on_its_own(eng):
    assert reached(eng.callers_of(g.SAVE, trust={"include_vendor": True})) == {g.POST, g.VENDOR}
    likely = eng.callers_of(g.SAVE, trust={"include_likely": True, "min_confidence": 0.7}, rels=["CALLS", "LIKELY_CALLS"])
    assert g.MYSTERY not in reached(eng.callers_of(g.SAVE, trust={"include_likely": True}, rels=["CALLS", "LIKELY_CALLS"]))      # 0.7 is below 0.8
    assert reached(likely) == {g.POST, g.MYSTERY}
    e = next(e for e in likely["edges"] if e["src"] == g.MYSTERY)
    assert (e["rel"], e["evidence_class"], e["model"], e["prompt_version"]) == ("LIKELY_CALLS", "llm", "m-1", "p-1")
    assert reached(eng.callers_of(g.PROC, trust={"min_confidence": 0.5})) == {g.LEGACY}
    assert reached(eng.callers_of(g.PROC)) == set()
    assert reached(eng.callers_of(g.SAVE, trust={"evidence_classes": ["parser"]})) == set()        # the CALLS edge is codegraph evidence
    assert reached(eng.callers_of(g.SAVE, trust={"evidence_classes": ["codegraph"]})) == {g.POST}


def test_likely_edges_are_not_followed_unless_asked_even_when_named(eng):
    r = eng.callers_of(g.SAVE, rels=["CALLS", "LIKELY_CALLS"])
    assert g.MYSTERY not in ids(r)                                   # include_likely is false: the relationship is named but still filtered
    default_with_likely = eng.callers_of(g.SAVE, trust={"include_likely": True, "min_confidence": 0.7})
    assert g.MYSTERY in reached(default_with_likely) and "LIKELY_CALLS" in default_with_likely["rels_used"]           # the default set grows LIKELY_ variants


def test_origins_list_overrides_include_vendor(eng):
    assert g.VENDOR not in ids(eng.callers_of(g.SAVE, trust={"include_vendor": True, "origins": ["first-party"]}))
    assert g.VENDOR in ids(eng.callers_of(g.SAVE, trust={"origins": ["vendor", "first-party"]}))


def test_a_vendor_node_can_be_the_start_and_says_so(eng):
    r = eng.callees_of(g.VENDOR)
    assert r["status"] == "ok" and r["start"]["id"] == g.VENDOR and reached(r) == {g.SAVE}
    assert any("origin 'vendor'" in n for n in r["query_notes"])


@pytest.mark.parametrize("bad", [{"min_confidence": 2}, {"min_confidence": "x"}, {"min_confidence": True}, {"evidence_classes": "parser"},
                                  {"include_vendor": "yes"}, {"evidence_classes": ["nope"]}, {"origins": ["alien"]}])
def test_bad_filters_are_rejected(eng, bad):
    with pytest.raises(QueryError):
        eng.callers_of(g.SAVE, trust=bad)


def test_trust_filter_object_roundtrip():
    t = TrustFilter.from_args({"min_confidence": 0.5, "include_likely": True})
    assert t.allowed_evidence(["parser", "llm"]) == ["llm", "parser"] and TrustFilter().allowed_evidence(["parser", "llm"]) == ["parser"]
    assert TrustFilter().allowed_origins(["vendor", "first-party"]) == ["first-party"]


# ------------------------------------------------------------------------------------------------------ resolution
@pytest.mark.parametrize("text,expected", [
    (g.ORDERS, g.ORDERS), ("shop.dbo.orders", g.ORDERS), ("[shop].[dbo].[Orders]", g.ORDERS), ("SHOP.DBO.ORDERS", g.ORDERS),
    ("usp_SaveOrder", g.PROC), ("dbo.usp_saveorder", g.PROC), ("Acme.Orders.OrderService.Save(Order)", g.SAVE), ("Save(Order,bool)", g.SAVE_OV),
    ("Orders.SaveOrder", g.STMT_SAVE), ("ibatis:Orders.GetOrder", g.STMT_GET), ("OrderSummary", g.VIEW), ("db/Tables/Orders.sql", "file:shop/db/Tables/Orders.sql"),
])
def test_resolve_name_finds_exactly_one(eng, text, expected):
    r = eng.resolve_name(text)
    assert r["status"] == "ok" and r["node"]["id"] == expected, r


def test_ambiguous_names_return_candidates_never_a_pick(eng):
    r = eng.resolve_name("dbo.Orders")
    assert r["status"] == "ambiguous" and sorted(ids(r, "candidates")) == sorted([g.ORDERS, g.ORDERS_B])
    assert "node" not in r
    over = eng.resolve_name("Acme.Orders.OrderService.Save")                            # two overloads
    assert over["status"] == "ambiguous" and sorted(ids(over, "candidates")) == sorted([g.SAVE, g.SAVE_OV])
    tool = eng.callers_of("dbo.Orders")                                                  # every tool reports it the same way
    assert tool["status"] == "ambiguous" and len(tool["candidates"]) == 2 and tool["nodes"] == [] and tool["query_notes"]


def test_unknown_names_are_reported_not_guessed(eng):
    assert eng.resolve_name("dbo.NoSuchThing")["status"] == "not_found"
    r = eng.impact_of("NoSuchThing")
    assert r["status"] == "not_found" and r["candidates"] == []
    assert eng.resolve_name("???")["status"] == "not_found"
    with pytest.raises(QueryError):
        eng.resolve_name("  ")


def test_label_narrows_resolution(eng):
    assert eng.resolve_name("Orders", label="Table")["status"] == "ambiguous"
    assert eng.resolve_name("Orders.SaveOrder", label="StoredProcedure")["status"] == "not_found"
    with pytest.raises(QueryError):
        eng.resolve_name("Orders", label="Nope")


# ------------------------------------------------------------------------------------------------------ discovery
def test_search_nodes_ranks_names_and_filters_origin(eng):
    r = eng.search_nodes("saveorder")
    assert {g.PROC, g.STMT_SAVE} <= set(ids(r)) and r["match_mode"] == "fts"
    assert g.VENDOR not in ids(eng.search_nodes("helper")) and g.VENDOR in ids(eng.search_nodes("helper", trust={"include_vendor": True}))
    assert ids(eng.search_nodes("orders", label="Table")) and all(n["label"] == "Table" for n in eng.search_nodes("orders", label="Table")["nodes"])
    assert all(n["solution"] == "Shop" for n in eng.search_nodes("orders", solution="Shop")["nodes"])
    assert all(n["repo"] == "shop" for n in eng.search_nodes("orders", repo="shop")["nodes"])


def test_search_falls_back_to_substring_and_says_so(eng):
    r = eng.search_nodes("veOrd")
    assert r["match_mode"] == "like" and {g.PROC, g.STMT_SAVE} <= set(ids(r)) and any("substring" in n for n in r["query_notes"])
    assert eng.search_nodes("zzzqqq")["nodes"] == []


def test_search_pagination_is_stable_and_complete(eng):
    full = ids(eng.search_nodes("order", limit=500))
    assert len(full) > 6
    seen, cursor = [], None
    while True:
        page = eng.search_nodes("order", limit=4, cursor=cursor)
        seen += ids(page)
        cursor = page["next_cursor"]
        if not cursor:
            break
        assert page["truncated"] is True
    assert seen == full and len(set(seen)) == len(seen)


def test_cursors_are_checked(eng, tmp_path):
    with pytest.raises(QueryError):
        eng.search_nodes("order", cursor="not-a-cursor")
    other = QueryEngine(GraphStore(g.build_db(tmp_path, nodes=g.NODES[:-1], edges=[e for e in g.EDGES if e["from"] != g.COL_TOTAL and e["to"] != g.COL_TOTAL],
                                              sub="other")))
    cur = eng.search_nodes("order", limit=2)["next_cursor"]
    with pytest.raises(QueryError, match="rebuilt"):
        other.search_nodes("order", cursor=cur)


def test_get_node_details_neighbour_counts_and_unresolved(eng):
    r = eng.get_node(g.PROC)
    n = r["nodes"][0]
    assert n["props"] == {} and n["file"] == "shop/db/StoredProcedures/usp_SaveOrder.sql" and n["solution"] == "Shop" and n["project"] == g.PROJ_DB
    out = {(x["direction"], x["rel"]): (x["count"], x["hidden_by_filters"]) for x in r["neighbours"]}
    assert out[("out", "READS")] == (2, 1) and out[("out", "WRITES")] == (1, 0) and out[("in", "CALLS")] == (0, 1) and out[("in", "MAPS_TO")] == (1, 0)
    lone = eng.get_node(g.STMT_LONE)
    assert lone["unresolved_references"] == [{"ref_text": "Orders.Missing", "kind": "ibatis_include_not_found", "file": "shop/src/Orders/Maps/Orders.xml",
                                              "line": 51, "producer": "fixture@1"}]
    assert eng.get_node("file:shop/db/Tables/Orders.sql")["parse_errors"][0]["message"] == "cannot parse trailing batch"
    assert eng.get_node(g.COL_TOTAL)["nodes"][0]["props"] == {"data_type": "MONEY"}


def test_neighbors_lists_edges_with_evidence_in_both_directions(eng):
    r = eng.neighbors(g.PROC)
    got = {(e["direction"], e["rel"], e["src"] if e["direction"] == "in" else e["dst"]) for e in r["edges"]}
    assert ("out", "WRITES", g.ORDERS) in got and ("out", "READS", g.ORDERS) in got and ("in", "MAPS_TO", g.STMT_SAVE) in got
    assert ("out", "READS", g.LINES) not in got and not any(e["src"] == g.LEGACY for e in r["edges"])       # 0.6 hidden by default
    assert all(e["file"] and e["line"] and e["producer"] and e["evidence_class"] for e in r["edges"])
    only = eng.neighbors(g.PROC, direction="out", rels=["WRITES"])
    assert [e["rel"] for e in only["edges"]] == ["WRITES"]
    paged = [eng.neighbors(g.PROC, limit=2)]
    while paged[-1]["next_cursor"]:
        paged.append(eng.neighbors(g.PROC, limit=2, cursor=paged[-1]["next_cursor"]))
    assert [e["edge_id"] for p in paged for e in p["edges"]] == [e["edge_id"] for e in r["edges"]]
    with pytest.raises(QueryError):
        eng.neighbors(g.PROC, direction="sideways")
    with pytest.raises(QueryError):
        eng.neighbors(g.PROC, rels=["NOPE"])


# ------------------------------------------------------------------------------------------------------ traversal
def test_callers_and_callees_direct_and_transitive(eng):
    assert reached(eng.callers_of(g.STMT_SAVE)) == {g.SAVE, g.SAVE_OV}
    two = eng.callers_of(g.STMT_SAVE, depth=2)
    assert reached(two) == {g.SAVE, g.SAVE_OV, g.POST}
    depth = {n["id"]: n["depth"] for n in two["nodes"]}
    assert depth[g.SAVE] == 1 and depth[g.POST] == 2
    post_edge = next(e for e in two["edges"] if e["src"] == g.POST)
    assert (post_edge["rel"], post_edge["dst"], post_edge["file"], post_edge["line"], post_edge["snippet"]) == (
        "CALLS", g.SAVE, "shop/src/Web/OrderController.cs", 14, "_svc.Save(order);")
    assert reached(eng.callees_of(g.SAVE)) == {g.STMT_SAVE, g.STMT_GET}
    assert reached(eng.callees_of(g.SAVE, depth=3, rels=["CALLS", "MAPS_TO"])) == {g.STMT_SAVE, g.STMT_GET, g.PROC, g.VIEW}
    assert eng.callers_of(g.POST)["query_notes"]                        # explains the empty result


def test_every_reached_node_comes_with_the_edge_that_reached_it(eng):
    r = eng.callers_of(g.STMT_GET, depth=5)
    by_id = {e["edge_id"]: e for e in r["edges"]}
    for n in r["nodes"]:
        if n["depth"] > 0:
            e = by_id[n["via_edge"]]
            assert n["id"] in (e["src"], e["dst"]) and e["file"] and e["line"] and e["producer"]


def test_dependencies_and_dependents(eng):
    assert reached(eng.dependents_of(g.PROJ_ORDERS)) == {g.PROJ_WEB}
    assert reached(eng.dependencies_of(g.PROJ_WEB)) == {g.PROJ_ORDERS}
    assert reached(eng.dependencies_of(g.ORDERS, rels=["HAS_COLUMN"])) == {g.COL_ID, g.COL_TOTAL}


def test_expansion_depth_and_limits_are_validated(eng):
    for bad in (0, -1, True, "2"):
        with pytest.raises(QueryError):
            eng.callers_of(g.SAVE, depth=bad)
    assert eng.callers_of(g.SAVE, depth=99)["depth"] == 12            # capped, not rejected
    with pytest.raises(QueryError):
        eng.callers_of(g.SAVE, limit=0)


def test_transitive_pagination(eng):
    full = eng.callers_of(g.STMT_SAVE, depth=3)
    p1 = eng.callers_of(g.STMT_SAVE, depth=3, limit=1)
    assert p1["truncated"] and p1["next_cursor"]
    p2 = eng.callers_of(g.STMT_SAVE, depth=3, limit=5, cursor=p1["next_cursor"])
    assert reached(p1) | reached(p2) == reached(full) and not reached(p1) & reached(p2)


def test_trace_path_returns_every_shortest_path_with_evidence(eng):
    r = eng.trace_path(g.POST, g.ORDERS)
    assert r["shortest_length"] == 4 and len(r["paths"]) == 2
    kinds = {tuple(p["nodes"][2:4]) for p in r["paths"]}
    assert kinds == {(g.STMT_SAVE, g.PROC), (g.STMT_GET, g.VIEW)}
    by_id = {e["edge_id"]: e for e in r["edges"]}
    for p in r["paths"]:
        chain = [by_id[i] for i in p["edges"]]
        assert chain[0]["src"] == g.POST and chain[-1]["dst"] == g.ORDERS and all(c["file"] for c in chain)
        assert all(a["dst"] == b["src"] for a, b in zip(chain, chain[1:]))
    one = eng.trace_path(g.POST, g.ORDERS, max_paths=1)
    assert len(one["paths"]) == 1 and one["truncated"] and any("max_paths" in n for n in one["query_notes"])


def test_trace_path_direction_and_no_path_are_reported_honestly(eng):
    back = eng.trace_path(g.ORDERS, g.POST)
    assert back["paths"] == [] and back["shortest_length"] is None and any("does not prove" in n for n in back["query_notes"])
    assert eng.trace_path(g.ORDERS, g.POST, direction="in")["shortest_length"] == 4
    assert eng.trace_path(g.ORDERS, g.POST, direction="any")["shortest_length"] == 4
    assert eng.trace_path(g.POST, g.ORDERS, max_depth=3)["paths"] == []
    assert eng.trace_path(g.POST, g.PROC)["shortest_length"] == 3
    same = eng.trace_path(g.POST, g.POST)
    assert same["paths"] == [{"length": 0, "nodes": [g.POST], "edges": []}]
    assert eng.trace_path(g.LEGACY, g.PROC)["paths"] == []                                        # 0.6 edge hidden
    assert eng.trace_path(g.LEGACY, g.PROC, trust={"min_confidence": 0.5})["shortest_length"] == 1
    structural = eng.trace_path(g.TYPE_SVC, g.SAVE)                                              # CONTAINS is not code or data flow
    assert structural["paths"] == [] and eng.trace_path(g.TYPE_SVC, g.SAVE, rels=["*"])["shortest_length"] == 1
    with pytest.raises(QueryError):
        eng.trace_path(g.POST, g.ORDERS, direction="up")


# ------------------------------------------------------------------------------------------------------ impact_of
def test_impact_of_a_table_groups_by_solution_and_kind(eng):
    r = eng.impact_of(g.ORDERS)
    assert reached(r) == {g.PROC, g.VIEW, g.LINES, g.STMT_SAVE, g.STMT_GET, g.SAVE, g.SAVE_OV}
    assert r["total_impacted"] == 7 and r["members"] == [g.COL_ID, g.COL_TOTAL]
    assert r["by_solution"] == [{"solution": "Shop", "count": 7, "by_kind": {"DotnetMethod": 2, "IbatisStatement": 2, "StoredProcedure": 1, "Table": 1, "View": 1}}]
    d = {n["id"]: n["depth"] for n in r["nodes"] if n.get("role") is None}
    assert d[g.PROC] == 1 and d[g.STMT_SAVE] == 2 and d[g.SAVE] == 3
    roles = {n["id"]: n.get("role") for n in r["nodes"] if n.get("role")}
    assert roles == {g.ORDERS: "start", g.COL_ID: "member", g.COL_TOTAL: "member"}
    assert next(n for n in r["nodes"] if n["id"] == g.SAVE)["project"] == g.PROJ_ORDERS
    assert eng.impact_of(g.ORDERS, depth=4)["total_impacted"] == 8 and g.POST in reached(eng.impact_of(g.ORDERS, depth=4))
    assert any("depth 3 have further edges" in n for n in r["query_notes"])


def test_impact_of_respects_filters_and_member_switch(eng):
    low = eng.impact_of(g.LINES, trust={"min_confidence": 0.5})
    assert g.PROC in reached(low) and g.SAVE in reached(low)
    assert reached(eng.impact_of(g.LINES)) == set()                                              # only the regex 0.6 read, and the FK points at ORDERS
    no_members = eng.impact_of(g.ORDERS, include_members=False)
    assert no_members["members"] == [] and not any("starting points" in n for n in no_members["query_notes"])


def test_impact_of_a_method_and_a_type_use_members(eng):
    t = eng.impact_of(g.TYPE_SVC)
    assert t["members"] == [g.SAVE, g.SAVE_OV] and g.POST in reached(t)
    assert reached(eng.impact_of(g.TYPE_SVC, include_members=False)) == set()


def test_impact_of_a_column_points_at_the_table(eng):
    r = eng.impact_of(g.COL_TOTAL)
    assert g.PROC in reached(r) and any(g.ORDERS in n for n in r["query_notes"])


def test_impact_of_a_vendor_dependency_is_hidden_unless_included(eng):
    assert g.VENDOR not in reached(eng.impact_of(g.SAVE, depth=3))
    assert g.VENDOR in reached(eng.impact_of(g.SAVE, depth=3, trust={"include_vendor": True}))


# ------------------------------------------------------------------------------------------------------ table_usage
def test_table_usage_names_readers_writers_and_chains(eng):
    r = eng.table_usage(g.ORDERS)
    usage = {u["accessor"]: u for u in r["usage"]}
    assert set(usage) == {g.PROC, g.VIEW} and r["summary"] == {"accessors_total": 2, "readers": 2, "writers": 1}
    assert usage[g.PROC]["access"] == ["READS", "WRITES"] and usage[g.VIEW]["access"] == ["READS"]
    assert {(v["rel"], v["target"]) for v in usage[g.PROC]["via"]} == {("READS", g.ORDERS), ("WRITES", g.ORDERS), ("READS", g.COL_TOTAL)}
    roots = {c["root"]: c for c in usage[g.PROC]["chains"]}
    assert set(roots) == {g.SAVE_OV, g.POST} and roots[g.SAVE_OV]["length"] == 2 and roots[g.POST]["length"] == 3
    by_id = {e["edge_id"]: e for e in r["edges"]}
    for acc in usage.values():
        for c in acc["chains"]:
            chain = [by_id[i] for i in c["edge_ids"]]
            assert chain[0]["src"] == c["root"] and chain[-1]["dst"] == acc["accessor"] and all(a["dst"] == b["src"] for a, b in zip(chain, chain[1:]))
    assert [c["root"] for c in usage[g.VIEW]["chains"]] == [g.POST]
    write = next(e for e in r["edges"] if e["rel"] == "WRITES")
    assert (write["file"], write["line"], write["snippet"]) == ("shop/db/StoredProcedures/usp_SaveOrder.sql", 6, "INSERT INTO dbo.Orders (OrderId, Total) VALUES (1, @t);")
    assert any("root" in n for n in r["query_notes"])


def test_table_usage_by_column_view_and_filters(eng):
    col = eng.table_usage(g.COL_TOTAL)
    assert [u["accessor"] for u in col["usage"]] == [g.PROC] and col["usage"][0]["access"] == ["READS"]
    assert [u["accessor"] for u in eng.table_usage(g.VIEW)["usage"]] == [g.STMT_GET]               # the iBATIS statement maps to the view
    assert eng.table_usage(g.LINES)["usage"] == [] and any("no readers" in n for n in eng.table_usage(g.LINES)["query_notes"])
    low = eng.table_usage(g.LINES, trust={"min_confidence": 0.5})
    assert [u["accessor"] for u in low["usage"]] == [g.PROC]
    no_cols = eng.table_usage(g.ORDERS, include_columns=False)
    assert {v["target"] for u in no_cols["usage"] for v in u["via"]} == {g.ORDERS}


def test_table_usage_chain_limits(eng):
    one = eng.table_usage(g.ORDERS, max_chains=1)
    assert all(len(u["chains"]) <= 1 for u in one["usage"]) and any("max_chains" in n for n in one["query_notes"])
    shallow = eng.table_usage(g.ORDERS, chain_depth=1)
    proc = next(u for u in shallow["usage"] if u["accessor"] == g.PROC)
    assert proc["chains"] == [] and any("chain end(s) at depth 1" in n for n in shallow["query_notes"])      # STMT_SAVE still has callers: not a root
    with pytest.raises(QueryError):
        eng.table_usage(g.ORDERS, max_chains=0)


def test_table_usage_refuses_other_kinds(eng):
    r = eng.table_usage(g.PROC)
    assert r["status"] == "not_found" and any("Table" in n or "label" in n for n in r["query_notes"])


# ------------------------------------------------------------------------------------------------------ where_used_ibatis
def test_where_used_ibatis_maps_to_sql_and_lists_callers(eng):
    r = eng.where_used_ibatis("Orders.SaveOrder")
    assert r["sql_objects"] == [{"rel": "MAPS_TO", "node": g.PROC, "label": "StoredProcedure", "edge_id": r["sql_objects"][0]["edge_id"]}]
    callers = {n["id"]: n["depth"] for n in r["nodes"] if n.get("depth", 0) > 0}
    assert callers == {g.SAVE: 1, g.SAVE_OV: 1, g.POST: 2} and r["total_callers"] == 3
    edges = {e["edge_id"]: e for e in r["edges"]}
    maps = edges[r["sql_objects"][0]["edge_id"]]
    assert (maps["file"], maps["line"], maps["evidence_class"]) == ("shop/src/Orders/Maps/Orders.xml", 12, "config") and "usp_SaveOrder" in maps["snippet"]
    assert reached(eng.where_used_ibatis("Orders.SaveOrder", caller_depth=1)) == {g.SAVE, g.SAVE_OV}


def test_where_used_ibatis_reports_gaps_instead_of_guessing(eng):
    r = eng.where_used_ibatis(g.STMT_LONE)
    assert r["sql_objects"] == [] and r["total_callers"] == 0 and len(r["unresolved_references"]) == 1
    assert any("no edge to a SQL object" in n for n in r["query_notes"]) and any("no caller" in n for n in r["query_notes"])
    assert eng.where_used_ibatis(g.PROC)["status"] == "not_found"                                # not an iBATIS statement
    view = eng.where_used_ibatis(g.STMT_GET)
    assert [o["node"] for o in view["sql_objects"]] == [g.VIEW]


# ------------------------------------------------------------------------------------------------------ provenance
def test_explain_edge_by_id_and_by_endpoints(eng):
    r = eng.callers_of(g.SAVE, trust={"include_likely": True, "min_confidence": 0.7}, rels=["LIKELY_CALLS"])
    eid = r["edges"][0]["edge_id"]
    x = eng.explain_edge(edge_id=eid)                                       # default filters: 0.7 < 0.8 and LIKELY_ is off
    ex = x["explanations"][0]
    assert len(ex["filtered_because"]) == 3                                  # confidence, evidence class llm, LIKELY_ relationship
    assert eng.explain_edge(edge_id=eid, trust={"include_likely": True, "min_confidence": 0.7})["explanations"][0]["passes_current_filters"]
    assert not ex["passes_current_filters"] and "llm evidence from fixture@1" in ex["text"] and "model m-1, prompt p-1" in ex["text"]
    strict = eng.explain_edge(edge_id=eid, trust={"include_likely": False, "min_confidence": 0.7})
    assert not strict["explanations"][0]["passes_current_filters"] and any("LIKELY" in f for f in strict["explanations"][0]["filtered_because"])
    by = eng.explain_edge(src=g.PROC, dst=g.ORDERS)
    assert {e["rel"] for e in by["edges"]} == {"READS", "WRITES"} and all(e["snippet"] for e in by["edges"])
    one = eng.explain_edge(src=g.PROC, rel="WRITES", dst="shop.dbo.orders")
    assert len(one["edges"]) == 1 and one["edges"][0]["line"] == 6
    low = eng.explain_edge(src=g.LEGACY, dst=g.PROC)
    assert not low["explanations"][0]["passes_current_filters"] and "below min_confidence" in low["explanations"][0]["filtered_because"][0]
    assert eng.explain_edge(edge_id=10_000)["status"] == "not_found"
    with pytest.raises(QueryError):
        eng.explain_edge()


def test_every_edge_in_every_traversal_result_carries_evidence(eng):
    results = [eng.callers_of(g.SAVE, depth=3), eng.callees_of(g.SAVE, depth=3, rels=["CALLS", "MAPS_TO"]), eng.impact_of(g.ORDERS, depth=4),
               eng.table_usage(g.ORDERS), eng.where_used_ibatis(g.STMT_SAVE), eng.trace_path(g.POST, g.ORDERS), eng.neighbors(g.PROC)]
    structural = {"CONTAINS", "HAS_COLUMN", "MEMBER_OF_PROJECT"}
    for r in results:
        assert r["edges"]
        for e in r["edges"]:
            assert e["producer"] and e["evidence_class"] and 0 <= e["confidence"] <= 1
            assert e["rel"] in structural or (e["file"] and e["line"] and e["snippet"]), e


# ------------------------------------------------------------------------------------------------------ orientation
def test_schema_stats_and_scopes(eng):
    s = eng.get_schema()
    labels = {x["label"]: x for x in s["labels"]}
    assert labels["IbatisStatement"]["nodes"] == 3 and labels["IbatisStatement"]["id_prefix"] == "ibatis" and labels["Table"]["nodes"] == 3
    assert {r["rel"] for r in s["relationships"]} >= {"CALLS", "READS", "WRITES", "MAPS_TO", "LIKELY_CALLS"}
    assert s["id_rules"]["formats"]["Table"] == "sqltable:<db>.<schema>.<name>" and "v_nodes" in s["sql"]
    assert s["property_keys_by_label"]["IbatisStatement"] == ["namespace", "statement"]
    assert s["default_relationships"]["impact_of/trace_path"][0] == "CALLS"
    st = eng.graph_stats()
    assert st["nodes"]["total"] == st["database"]["nodes"] == len(g.NODES) and st["edges"]["total"] == st["database"]["edges"] == len(g.EDGES)
    assert st["nodes"]["by_origin"]["vendor"] == 1 and st["edges"]["by_evidence_class"]["llm"] == 1
    assert st["edges"]["by_confidence"] == {"0.8_and_above": len(g.EDGES) - 3, "0.5_to_0.8": 3, "below_0.5": 0}
    assert st["coverage"]["parse_failures_by_producer"] == {"fixture@1": 1}
    assert st["coverage"]["unresolved_references"] == [{"kind": "ibatis_include_not_found", "producer": "fixture@1", "count": 1}]
    sc = eng.list_scopes()
    assert [r["name"] for r in sc["repos"]] == ["billing", "shop"] and sc["solutions"][0]["name"] == "Shop" and sc["solutions"][0]["projects"] == 3
    assert {p["id"]: p["members"] for p in sc["projects"]}[g.PROJ_ORDERS] >= 2
    assert sc["databases"][0]["id"] == "sqldb:shop" and sc["databases"][0]["objects"]["Table"] == 2
    assert list(eng.list_scopes(kind="repos")) and "projects" not in eng.list_scopes(kind="repos")
    with pytest.raises(QueryError):
        eng.list_scopes(kind="nope")


# ------------------------------------------------------------------------------------------------------ read_sql
def test_read_sql_runs_selects_with_limits_and_params(eng):
    r = eng.read_sql("SELECT key, label FROM v_nodes WHERE label = ? ORDER BY key", ["IbatisStatement"])
    assert r["columns"] == ["key", "label"] and [x[0] for x in r["rows"]] == [g.STMT_GET, g.STMT_SAVE, g.STMT_LONE]
    cut = eng.read_sql("SELECT key FROM nodes ORDER BY key", limit=3)
    assert cut["row_count"] == 3 and cut["truncated"] is True
    cte = eng.read_sql("WITH r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 5) SELECT x FROM r")
    assert [x[0] for x in cte["rows"]] == [1, 2, 3, 4, 5]
    assert eng.read_sql("SELECT COUNT(*) FROM nodes_fts WHERE nodes_fts MATCH 'saveorder'")["rows"][0][0] >= 2


@pytest.mark.parametrize("sql", [
    "DELETE FROM nodes", "INSERT INTO meta VALUES ('a','b')", "DROP TABLE nodes", "UPDATE nodes SET name='x'", "PRAGMA writable_schema=ON",
    "ATTACH DATABASE 'x.db' AS x", "SELECT 1; DELETE FROM nodes", "WITH x AS (SELECT 1) DELETE FROM nodes", "CREATE TABLE t(a)", "VACUUM",
    "SELECT load_extension('x')", "", "   ", "EXPLAIN SELECT 1",
])
def test_read_sql_refuses_everything_but_one_select(eng, sql):
    with pytest.raises(QueryError):
        eng.read_sql(sql)


def test_read_sql_stops_runaway_queries(eng):
    with pytest.raises(QueryError, match="ran longer"):
        eng.read_sql("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c", timeout_ms=300)


def test_the_database_is_never_modified_and_nothing_is_written(db, eng):
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    listing = sorted(p.name for p in db.parent.iterdir())
    for fn in (lambda: eng.impact_of(g.ORDERS), lambda: eng.table_usage(g.ORDERS), lambda: eng.search_nodes("order"), lambda: eng.graph_stats(),
               lambda: eng.read_sql("SELECT * FROM edges")):
        fn()
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before and sorted(p.name for p in db.parent.iterdir()) == listing
    with GraphStore(db).raw_connection() as con:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("DELETE FROM nodes")
    with GraphStore(db, immutable=True).session() as s:
        assert s.con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == len(g.NODES)


# ------------------------------------------------------------------------------------------------------ secrets
def test_secrets_and_connection_strings_never_appear_in_results(eng):
    r = eng.callers_of(g.PROC, trust={"min_confidence": 0.5})
    text = json.dumps(r)
    assert "hunter2" not in text and "Server=db1" not in text and "User Id=sa" not in text
    snip = next(e["snippet"] for e in r["edges"] if e["src"] == g.LEGACY)
    assert "[connection string redacted]" in snip and 'cmd.CommandText = "usp_SaveOrder"' in snip         # the rest of the code stays
    sql = eng.read_sql("SELECT snippet FROM edges WHERE snippet LIKE '%hunter2%'")
    assert "hunter2" not in json.dumps(sql) and sql["row_count"] == 1
    assert "hunter2" not in json.dumps(eng.explain_edge(src=g.LEGACY, dst=g.PROC))


@pytest.mark.parametrize("text,gone", [
    ("Data Source=db;Initial Catalog=x;User ID=u;Pass" + "word=p4ss;", "p4ss"),
    ("connectionString=\"Server=a;Database=b;Trusted_Connection=True;\"", "Server=a"),
    ("pwd = 'swordfish'", "swordfish"), ("pass" + "word: hunter2", "hunter2"), ("apikey=abcdef123456", "abcdef123456"),
    ("https://user:secret@example.com/path", "secret"), ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456", "abcdefghijklmnopqrstuvwxyz123456"),
    ("AKIA" + "ABCDEFGHIJKLMNOP", "ABCDEFGHIJKLMNOP"), ("-----BEGIN RSA PRIV" + "ATE KEY-----\nMIIE\n-----END RSA PRIV" + "ATE KEY-----", "MIIE"),
])
def test_redaction_patterns(text, gone):
    assert gone not in redact.redact_text(text)


@pytest.mark.parametrize("text", ["SELECT * FROM dbo.Orders WHERE Total > 0", "var token = GetToken();", "mapper.Update(\"Orders.SaveOrder\", order);",
                                   "database = Foo", "EXEC dbo.usp_Audit @Kind = 'ORDER';"])
def test_redaction_leaves_ordinary_code_alone(text):
    assert redact.redact_text(text) == text


def test_redact_obj_walks_structures():
    assert redact.redact_obj({"a": ["password=zzzzzz", {"b": "ok"}], "n": 3}) == {"a": ["password=[redacted]", {"b": "ok"}], "n": 3}


# ------------------------------------------------------------------------------------------------------ determinism, refusal, refresh
def test_results_are_deterministic(db, eng):
    again = QueryEngine(GraphStore(db))
    for call in (lambda e: e.impact_of(g.ORDERS), lambda e: e.table_usage(g.ORDERS), lambda e: e.trace_path(g.POST, g.ORDERS),
                 lambda e: e.callers_of(g.STMT_GET, depth=4), lambda e: e.search_nodes("order"), lambda e: e.graph_stats()):
        assert call(eng) == call(again) == call(eng)


def test_incompatible_or_foreign_files_are_refused(tmp_path):
    with pytest.raises(DatabaseError, match="no database"):
        GraphStore(tmp_path / "missing.sqlite")
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"this is not sqlite" * 100)
    with pytest.raises(DatabaseError):
        GraphStore(junk)
    plain = tmp_path / "plain.sqlite"
    con = sqlite3.connect(plain)
    con.execute("CREATE TABLE t(a)")
    con.commit()
    con.close()
    with pytest.raises(DatabaseError, match="not a legacy-graph database"):
        GraphStore(plain)
    good = g.build_db(tmp_path, sub="ver")
    con = sqlite3.connect(good)
    con.execute("PRAGMA user_version=99")
    con.commit()
    con.close()
    with pytest.raises(DatabaseError, match="schema version 99"):
        GraphStore(good)


def test_a_rebuilt_database_is_picked_up_without_restarting(tmp_path):
    path = g.build_db(tmp_path, sub="swap")
    e = QueryEngine(GraphStore(path))
    assert g.POST in reached(e.callers_of(g.STMT_SAVE, depth=2)) and e.graph_loaded()
    old_hash = e._graph.content_hash
    fewer = [x for x in g.EDGES if not (x["rel"] == "CALLS" and x["from"] == g.POST)]
    g.build_db(tmp_path, edges=fewer, sub="swap")                                        # replaces the file while the engine is alive
    assert g.POST not in reached(e.callers_of(g.STMT_SAVE, depth=2))
    assert e._graph.content_hash != old_hash


def test_the_server_holds_no_file_open_between_calls(tmp_path):
    path = g.build_db(tmp_path, sub="open")
    e = QueryEngine(GraphStore(path))
    e.impact_of(g.ORDERS)
    path.unlink()                                                                         # would fail on Windows if a connection were left open
    assert not path.exists()


# ------------------------------------------------------------------------------------------------------ the full-text index under the guard
def test_read_sql_can_query_the_full_text_index(eng):
    r = eng.read_sql("SELECT rowid FROM nodes_fts WHERE nodes_fts MATCH 'saveorder' ORDER BY rowid")
    assert r["row_count"] >= 2 and not r["truncated"]
    j = eng.read_sql("SELECT n.key FROM nodes_fts f JOIN nodes n ON n.id = f.rowid WHERE nodes_fts MATCH ? ORDER BY n.key", ["usp_saveorder"])
    assert g.PROC in [x[0] for x in j["rows"]]


def test_virtual_tables_are_connected_before_the_authorizer_is_installed(db):
    """Some SQLite builds (bundled with older Pythons) run statements of their own when a virtual table is first connected; the authorizer would
    refuse them ("vtable constructor failed: nodes_fts"). The guard must therefore touch the index before it installs the authorizer."""
    from legacy_graph.query import sqlguard
    events: list[str] = []

    class Spy(sqlite3.Connection):
        def execute(self, sql, *a):
            if "nodes_fts" in sql and "sqlite_master" not in sql:
                events.append("user-query" if "MATCH" in sql else "connect-fts")
            return super().execute(sql, *a)

        def set_authorizer(self, cb):
            events.append("authorizer-on" if cb else "authorizer-off")
            return super().set_authorizer(cb)

    con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, factory=Spy)
    try:
        sqlguard.run_select(con, "SELECT COUNT(*) FROM nodes_fts WHERE nodes_fts MATCH 'saveorder'", None, 10, 2000)
    finally:
        con.close()
    assert events.index("connect-fts") < events.index("authorizer-on") < events.index("user-query")


@pytest.mark.parametrize("sql", ["SELECT 1 FROM nodes_fts; DELETE FROM nodes", "INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild')", "DELETE FROM nodes_fts",
                                  "WITH x AS (SELECT 1) INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild')", "SELECT * FROM nodes_fts WHERE nodes_fts MATCH 'a'; PRAGMA query_only=OFF"])
def test_the_guard_is_not_loosened_by_the_full_text_support(eng, sql):
    with pytest.raises(QueryError):
        eng.read_sql(sql)


def test_search_and_resolution_degrade_to_a_substring_scan_when_the_index_is_unusable(tmp_path):
    path = g.build_db(tmp_path, sub="nofts")
    con = sqlite3.connect(path)
    con.execute("DROP TABLE nodes_fts")                                   # an index that cannot be used: the same code path as a failing FTS5 connect
    con.commit()
    con.close()
    e = QueryEngine(GraphStore(path))
    note = "full-text index could not be used"
    s = e.search_nodes("saveorder")
    assert {g.PROC, g.STMT_SAVE} <= set(ids(s)) and s["match_mode"] == "like" and any(note in n for n in s["query_notes"])
    r = e.resolve_name("usp_SaveOrder")
    assert r["status"] == "ok" and r["node"]["id"] == g.PROC and any(note in n for n in r["query_notes"])
    assert e.resolve_name("dbo.Orders")["status"] == "ambiguous"                                  # never a pick, with or without the index
    assert e.resolve_name("Acme.Orders.OrderService.Save(Order)")["node"]["id"] == g.SAVE
    t = e.callers_of("Orders.SaveOrder", depth=2)
    assert {n["id"] for n in t["nodes"] if n.get("depth")} == {g.SAVE, g.SAVE_OV, g.POST} and any(note in n for n in t["query_notes"])
    assert e.callers_of("NoSuchThing")["status"] == "not_found"
