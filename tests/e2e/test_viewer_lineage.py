"""Phase 6b exit evidence: on the baseline fixture graph (built by the real adapters: project-build, tsql, xml, codegraph and the link stage), start the viewer's
server on an ephemeral port, call its API the way the Lineage view does, and trace a table to its callers (table, procedure, iBATIS statement, .NET method)
with evidence. The build output carries the viewer and mcp/mcp.json.

The .NET hops need codegraph (CI installs it); the SQL and iBATIS hops run everywhere.
"""
from __future__ import annotations

import http.client
import json
import threading
import urllib.parse
from pathlib import Path

import pytest

from baseline import runner
from legacy_graph import __version__, cli
from legacy_graph.viewer.server import make_server

TABLE = "sqltable:shop.dbo.orders"
PROC = "sqlproc:shop.dbo.usp_saveorder"
STMT = "ibatis:Orders.SaveOrder"
SAVE = "dotnet:shop.orders:Shop.Orders.OrderRepository.Save(Order)"
PLACE = "dotnet:shop.orders:Shop.Orders.OrderService.Place(Order)"
POST = "dotnet:shop.web:Shop.Web.OrderController.Post(Order)"


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    return runner.build_fixture(tmp_path_factory.mktemp("viewer_full"), with_dotnet=True)


@pytest.fixture(scope="module")
def sql_only(tmp_path_factory):
    return runner.build_fixture(tmp_path_factory.mktemp("viewer_sql"), with_dotnet=False)


class Viewer:
    """The page's side of the conversation: GET JSON from the running server."""

    def __init__(self, out_dir: Path):
        self.server = make_server(out_dir, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def get(self, path: str) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
        try:
            conn.request("GET", path)
            r = conn.getresponse()
            return r.status, json.loads(r.read())
        finally:
            conn.close()

    def call(self, name: str, **params) -> dict:
        q = urllib.parse.urlencode({k: ",".join(v) if isinstance(v, list) else str(v).lower() if isinstance(v, bool) else v for k, v in params.items() if v is not None})
        status, body = self.get(f"/api/{name}" + (f"?{q}" if q else ""))
        assert status == 200, body
        return body

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def viewer_full(full):
    v = Viewer(full.out_dir)
    yield v
    v.close()


@pytest.fixture(scope="module")
def viewer_sql(sql_only):
    v = Viewer(sql_only.out_dir)
    yield v
    v.close()


def chain(edges: list[dict], start: str, goal: str) -> list[dict]:
    """The edges of one path from `start` to `goal` following the edges against their direction (callers of the table)."""
    callers: dict[str, list[dict]] = {}
    for e in edges:
        callers.setdefault(e["dst"], []).append(e)
    stack = [(goal, [])]
    seen = set()
    while stack:
        node, path = stack.pop()
        if node == start:
            return list(reversed(path))
        if node in seen:
            continue
        seen.add(node)
        for e in sorted(callers.get(node, []), key=lambda e: e["edge_id"]):
            stack.append((e["src"], path + [e]))
    return []


def assert_cited(fx, edge: dict):
    assert edge["file"] and edge["line"] and edge["producer"] and edge["evidence_class"] and 0 < edge["confidence"] <= 1, edge
    assert runner.citation_problem(fx.repo_root, edge) is None, runner.citation_problem(fx.repo_root, edge)


# ------------------------------------------------------------------------------------------------------ the build output
def test_the_build_output_carries_the_viewer_and_the_mcp_config(sql_only):
    out = sql_only.out_dir
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["viewer"] == "viewer/index.html" and manifest["mcp"] == "mcp/mcp.json"
    for rel in ("viewer/index.html", "viewer/app.mjs", "viewer/theme.json", "viewer/vendor/cytoscape.min.js", "viewer/vendor/MANIFEST.json", "mcp/mcp.json"):
        assert (out / rel).is_file(), rel
    cfg = json.loads((out / "mcp" / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["legacy-graph"]
    assert cfg["args"] == ["mcp", "--out", str(out.resolve()), "--require-version", __version__] == ["mcp", "--out", str(out.resolve()), "--require-version", manifest["tool"]["version"]]
    assert manifest["schema_version"] == 1


def test_a_rebuild_keeps_a_current_viewer_and_mcp_config(tmp_path):
    fx = runner.build_fixture(tmp_path, with_dotnet=False)
    before = (fx.out_dir / "viewer" / "index.html").read_bytes()
    from legacy_graph import config, orchestrator
    orchestrator.run_build(config.load_config(tmp_path / "config.json"))
    assert (fx.out_dir / "viewer" / "index.html").read_bytes() == before and (fx.out_dir / "mcp" / "mcp.json").is_file()


# ------------------------------------------------------------------------------------------------------ table to callers, as the Lineage view asks
def trace_like_the_page(v: Viewer, fx, goal_label_text: str):
    meta = v.call("meta")                                                         # 1. the page starts
    assert meta["trust_defaults"]["min_confidence"] == 0.8 and "lineage" in meta["endpoints"]
    found = v.call("search_nodes", query="orders", label="Table")                  # 2. the user searches for the table and picks it
    table = next(n for n in found["nodes"] if n["id"] == TABLE)
    lin = v.call("lineage", node=table["id"], direction="in", depth=6)             # 3. "show lineage": what reaches the table
    assert lin["status"] == "ok" and lin["start"]["id"] == TABLE and lin["filters"]["min_confidence"] == 0.8
    return lin


def test_sql_and_ibatis_hops_from_a_table_to_its_callers(viewer_sql, sql_only):
    lin = trace_like_the_page(viewer_sql, sql_only, "orders")
    nodes = {n["id"]: n for n in lin["nodes"]}
    assert nodes[PROC]["depth"] == 1 and nodes[STMT]["depth"] == 2                                # table <- procedure <- iBATIS statement
    path = chain(lin["edges"], STMT, TABLE)
    assert [(e["src"], e["rel"], e["dst"]) for e in path] == [(STMT, "MAPS_TO", PROC), (PROC, "WRITES", TABLE)]
    for e in path:
        assert_cited(sql_only, e)
    # clicking the edge shows its evidence (the Edge inspector)
    ex = viewer_sql.call("explain_edge", edge_id=path[1]["edge_id"])
    assert ex["explanations"][0]["passes_current_filters"] is True and "dbo.Orders" in ex["edges"][0]["snippet"]
    # clicking the node shows its details
    node = viewer_sql.call("get_node", node=PROC)
    assert node["nodes"][0]["file"].endswith("usp_SaveOrder.sql") and any(n["rel"] == "WRITES" for n in node["neighbours"])


@pytest.mark.codegraph
def test_a_table_traces_to_procedure_ibatis_statement_net_method_and_controller(viewer_full, full):
    lin = trace_like_the_page(viewer_full, full, "orders")
    nodes = {n["id"]: n for n in lin["nodes"]}
    expected = [(TABLE, PROC), (PROC, STMT), (STMT, SAVE), (SAVE, PLACE), (PLACE, POST)]
    assert [nodes[a]["depth"] for a, _ in expected][:1] == [0] and [nodes[b]["depth"] for _, b in expected] == [1, 2, 3, 4, 5]
    path = chain(lin["edges"], POST, TABLE)
    assert [(e["src"], e["rel"], e["dst"]) for e in path] == [(POST, "CALLS", PLACE), (PLACE, "CALLS", SAVE), (SAVE, "CALLS", STMT), (STMT, "MAPS_TO", PROC), (PROC, "WRITES", TABLE)]
    assert [nodes[i]["label"] for i in (PROC, STMT, SAVE)] == ["StoredProcedure", "IbatisStatement", "DotnetMethod"]
    for e in path:
        assert_cited(full, e)
        ex = viewer_full.call("explain_edge", edge_id=e["edge_id"])
        assert ex["status"] == "ok" and ex["explanations"][0]["passes_current_filters"] is True
        assert ex["edges"][0]["file"] == e["file"] and ex["edges"][0]["line"] == e["line"]
    # the other branch (through the view) is there too, and the lineage never invents one
    assert "ibatis:Orders.GetOrder" in nodes and "dotnet:shop.web:Shop.Web.OrderController.Show(int)" in nodes
    assert "dotnet:shop.billing:Shop.Billing.InvoiceWriter.Write(int)" not in nodes
    # the same chain downstream, from the controller down to the table
    down = viewer_full.call("lineage", node=POST, direction="out", depth=6)
    assert TABLE in {n["id"] for n in down["nodes"]} and {n["id"]: n["depth"] for n in down["nodes"]}[TABLE] == 5
    # the Explorer's tree reaches the same method: repository, solution, project, file, type, method
    repo = viewer_full.call("hierarchy")["nodes"][0]
    sol = next(n for n in viewer_full.call("hierarchy", parent=repo["id"])["nodes"] if n["label"] == "Solution")
    proj = next(n for n in viewer_full.call("hierarchy", parent=sol["id"])["nodes"] if n["name"] == "Orders")
    f = next(n for n in viewer_full.call("hierarchy", parent=proj["id"])["nodes"] if n["name"] == "Orders.cs")
    typ = next(n for n in viewer_full.call("hierarchy", parent=f["id"])["nodes"] if n["name"] == "OrderRepository")
    assert SAVE in {n["id"] for n in viewer_full.call("hierarchy", parent=typ["id"])["nodes"]}


def test_default_filters_hide_what_the_mcp_hides_and_the_trust_controls_show_it(viewer_sql):
    default = viewer_sql.call("lineage", node="sqlview:shop.dbo.ordersummary", direction="in", depth=2)
    low = viewer_sql.call("lineage", node="sqlview:shop.dbo.ordersummary", direction="in", depth=2, min_confidence=0.5)
    stmts = lambda d: {n["id"] for n in d["nodes"] if n["label"] == "IbatisStatement"}
    assert "ibatis:Orders.GetOrder" in stmts(default) | stmts(low)
    maps_to = lambda d: [e for e in d["edges"] if e["rel"] == "MAPS_TO" and e["dst"].endswith("ordersummary")]
    assert not maps_to(default) and maps_to(low)                                    # the MAPS_TO of confidence 0.7 shows only when the threshold is lowered (agent-baseline limit)
    assert viewer_sql.call("lineage", node=TABLE, include_vendor=True)["filters"]["include_vendor"] is True


def test_coverage_reads_the_database_and_the_build_report(viewer_sql, sql_only):
    c = viewer_sql.call("coverage")
    assert c["stats"]["nodes"]["total"] == c["manifest"]["counts"]["nodes"] and c["report_matches_database"] is True
    assert c["report"]["nodes"] == c["stats"]["nodes"]["total"] and "unresolved_by_kind" in c["report"]
    assert {"tsql@1", "project-build@1.0", "xml@1.0"} <= set(c["stats"]["nodes"]["by_producer"])
    assert c["stats"]["coverage"]["files"].get("vendor") == 1 and c["stats"]["nodes"]["by_origin"]["vendor"] >= 1


def test_serve_from_a_config_file_uses_its_output_dir(sql_only, tmp_path, monkeypatch, capsys):
    from legacy_graph.viewer import server as vserver
    seen = {}

    class Stub:
        url = "http://127.0.0.1:1/"

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(vserver, "make_server", lambda out, *a, **k: seen.setdefault("out", out) and Stub())
    cfg = sql_only.out_dir.parent / "config.json"
    assert cli.main(["serve", "--config", str(cfg), "--port", "0"]) == cli.EXIT_OK
    assert Path(seen["out"]) == sql_only.out_dir
