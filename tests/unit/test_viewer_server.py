"""The viewer's HTTP server: API parity with the MCP tools, read-only, schema-version refusal, and the security properties (hostile text, traversal, Host, Origin, CSP)."""
from __future__ import annotations

import http.client
import json
import os
import socket
import sqlite3
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import pytest

import qgraph as g
from legacy_graph import cli, output
from legacy_graph.mcp.server import Server
from legacy_graph.query import DatabaseError, GraphStore, QueryEngine
from legacy_graph.viewer import install_viewer
from legacy_graph.viewer import server as vserver
from legacy_graph.viewer.api import ENDPOINTS, coerce_arguments
from legacy_graph.viewer.server import CSP, Handler, make_server

HOSTILE = '<img src=x onerror=alert(1)>'


def out_dir_of(db: Path) -> Path:
    out = db.parent.parent
    (out / output.MARKER).write_text("{}\n", encoding="utf-8")                                       # what output.prepare() leaves; the database was built by hand
    install_viewer(out)
    return out


class Client:
    def __init__(self, server):
        self.server = server
        self.port = server.port

    def get(self, path, headers=None, method="GET", raw_host=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, headers=headers or {})
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def json(self, path, **kw):
        status, headers, body = self.get(path, **kw)
        assert headers["content-type"].startswith("application/json"), (path, headers["content-type"])
        return status, json.loads(body)


def start(out: Path, **kw) -> vserver.ViewerServer:
    srv = make_server(out, "127.0.0.1", 0, **kw)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture(scope="module")
def graph_db(tmp_path_factory):
    nodes = list(g.NODES) + [g.node("dotnet:acme.web:Acme.Web.Hostile.Run()", "DotnetMethod", HOSTILE, "shop/src/Web/Hostile.cs", 5)]
    edges = list(g.EDGES) + [g.edge("CALLS", "dotnet:acme.web:Acme.Web.Hostile.Run()", g.PROC, "parser", 1.0, "shop/src/Web/Hostile.cs", 6, HOSTILE)]
    return g.build_db(tmp_path_factory.mktemp("viewer"), nodes=nodes, edges=edges, sub="vs")


@pytest.fixture()
def served(graph_db):
    out = out_dir_of(graph_db)
    srv = start(out)
    try:
        yield Client(srv)
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def engine(graph_db):
    return QueryEngine(GraphStore(graph_db))


# ------------------------------------------------------------------------------------------------------ the API is the MCP tools
def mcp_call(engine, tool_name, /, **args):
    r = Server(engine).handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": args}})["result"]
    return r["structuredContent"]


CASES = [
    ("callers_of", {"node": g.STMT_SAVE, "depth": 3}, "node=ibatis:Orders.SaveOrder&depth=3"),
    ("callers_of", {"node": g.STMT_SAVE, "depth": 3, "min_confidence": 0.5, "include_vendor": True, "include_likely": True},
     "node=ibatis:Orders.SaveOrder&depth=3&min_confidence=0.5&include_vendor=true&include_likely=true"),
    ("impact_of", {"node": g.ORDERS, "depth": 4, "evidence_classes": ["parser", "config"]}, "node=sqltable:shop.dbo.orders&depth=4&evidence_classes=parser,config"),
    ("neighbors", {"node": g.PROC, "direction": "both", "rels": ["READS", "WRITES"], "limit": 2}, "node=sqlproc:shop.dbo.usp_saveorder&direction=both&rels=READS&rels=WRITES&limit=2"),
    ("table_usage", {"node": g.ORDERS}, "node=sqltable:shop.dbo.orders"),
    ("where_used_ibatis", {"node": g.STMT_SAVE}, "node=ibatis:Orders.SaveOrder"),
    ("trace_path", {"source": g.POST, "target": g.ORDERS, "max_depth": 8}, "source=" + urllib.parse.quote(g.POST) + "&target=sqltable:shop.dbo.orders&max_depth=8"),
    ("search_nodes", {"query": "orders", "label": "Table", "origins": ["first-party"]}, "query=orders&label=Table&origins=first-party"),
    ("get_node", {"node": g.ORDERS}, "node=sqltable:shop.dbo.orders"),
    ("resolve_name", {"name": "dbo.Orders"}, "name=dbo.Orders"),
    ("explain_edge", {"src": g.PROC, "dst": g.ORDERS, "rel": "WRITES"}, "src=sqlproc:shop.dbo.usp_saveorder&dst=sqltable:shop.dbo.orders&rel=WRITES"),
    ("graph_stats", {}, ""), ("get_schema", {}, ""), ("list_scopes", {"kind": "solutions"}, "kind=solutions"),
]


@pytest.mark.parametrize("tool,args,query", CASES, ids=[f"{c[0]}-{i}" for i, c in enumerate(CASES)])
def test_every_endpoint_answers_exactly_as_the_mcp_tool_does(served, engine, tool, args, query):
    status, body = served.json(f"/api/{tool}" + (f"?{query}" if query else ""))
    assert status == 200
    assert body == json.loads(json.dumps(mcp_call(engine, tool, **args)))


def test_the_trust_defaults_are_the_mcp_defaults_and_the_flags_change_the_answer(served):
    _, d = served.json("/api/callers_of?node=sqlproc:shop.dbo.usp_saveorder")
    assert d["filters"]["min_confidence"] == 0.8 and d["filters"]["include_vendor"] is False and d["filters"]["include_likely"] is False
    assert "llm" not in d["filters"]["evidence_classes"] and "vendor" not in d["filters"]["origins"]
    assert g.LEGACY not in {n["id"] for n in d["nodes"]}                          # confidence 0.6 is hidden by default
    _, lo = served.json("/api/callers_of?node=sqlproc:shop.dbo.usp_saveorder&min_confidence=0.5")
    assert g.LEGACY in {n["id"] for n in lo["nodes"]}
    _, s = served.json("/api/callers_of?node=" + urllib.parse.quote(g.SAVE) + "&include_vendor=true&include_likely=true&min_confidence=0.5")
    ids = {n["id"] for n in s["nodes"]}
    assert g.VENDOR in ids and g.MYSTERY in ids
    _, n = served.json("/api/callers_of?node=" + urllib.parse.quote(g.SAVE))
    assert g.VENDOR not in {x["id"] for x in n["nodes"]} and g.MYSTERY not in {x["id"] for x in n["nodes"]}


def test_every_edge_carries_its_evidence_and_llm_edges_carry_model_and_prompt(served):
    _, d = served.json("/api/lineage?node=sqltable:shop.dbo.orders&direction=in&depth=5&include_likely=true&min_confidence=0.5")
    assert d["edges"]
    for e in d["edges"]:
        assert {"edge_id", "src", "rel", "dst", "evidence_class", "confidence", "file", "line", "snippet", "producer"} <= set(e), e
        assert e["producer"] and e["evidence_class"] and isinstance(e["confidence"], float)
        if e["rel"] not in ("HAS_COLUMN", "CONTAINS"):                         # the hand-built graph has no source location for its containment edges
            assert e["file"] and e["line"], e
    _, m = served.json("/api/callers_of?node=" + urllib.parse.quote(g.SAVE) + "&include_likely=true&min_confidence=0.5")
    llm = [e for e in m["edges"] if e["evidence_class"] == "llm"]
    assert llm and llm[0]["model"] == "m-1" and llm[0]["prompt_version"] == "p-1"


def test_lists_are_capped_and_say_when_they_are_truncated(served):
    _, d = served.json("/api/neighbors?node=sqlproc:shop.dbo.usp_saveorder&limit=1")
    assert d["truncated"] is True and d["next_cursor"] and len(d["edges"]) == 1
    _, d2 = served.json("/api/neighbors?node=sqlproc:shop.dbo.usp_saveorder&limit=1&cursor=" + urllib.parse.quote(d["next_cursor"]))
    assert d2["edges"][0]["edge_id"] != d["edges"][0]["edge_id"]
    _, big = served.json("/api/search_nodes?query=orders&limit=500")
    assert len(big["nodes"]) <= 500
    status, over = served.json("/api/search_nodes?query=orders&limit=501")
    assert status == 400 and "between" in over["message"]
    _, lin = served.json("/api/lineage?node=sqltable:shop.dbo.orders&direction=in&depth=6&limit=3")
    assert lin["truncated"] is True and len(lin["nodes"]) <= 3 + 5 and lin["node_cap"] == 3
    assert any("cap" in n or "shown" in n for n in lin["query_notes"])
    _, tree = served.json("/api/hierarchy?parent=file:shop/db/Tables/Orders.sql&limit=1")
    assert len(tree["nodes"]) == 1 and tree["truncated"] is True and tree["next_cursor"]


def test_hierarchy_walks_repository_solution_project_file_symbol(served):
    _, roots = served.json("/api/hierarchy")
    assert "repo:shop" in [n["id"] for n in roots["nodes"]]
    _, repo = served.json("/api/hierarchy?parent=repo:shop")
    assert g.SOLUTION in {n["id"] for n in repo["nodes"]}
    _, sol = served.json("/api/hierarchy?parent=" + urllib.parse.quote(g.SOLUTION))
    assert {g.PROJ_ORDERS, g.PROJ_WEB, g.PROJ_DB} <= {n["id"] for n in sol["nodes"]}
    _, proj = served.json("/api/hierarchy?parent=" + urllib.parse.quote(g.PROJ_ORDERS))
    files = {n["id"] for n in proj["nodes"]}
    assert "file:shop/src/Orders/OrderService.cs" in files and all(n["label"] == "File" for n in proj["nodes"])
    _, f = served.json("/api/hierarchy?parent=file:shop/src/Orders/OrderService.cs")
    assert g.TYPE_SVC in {n["id"] for n in f["nodes"]} and g.SAVE not in {n["id"] for n in f["nodes"]}       # members are below the type
    _, t = served.json("/api/hierarchy?parent=" + urllib.parse.quote(g.TYPE_SVC))
    assert {g.SAVE, g.SAVE_OV} <= {n["id"] for n in t["nodes"]}
    _, cols = served.json("/api/hierarchy?parent=" + urllib.parse.quote(g.ORDERS))
    assert {g.COL_ID, g.COL_TOTAL} == {n["id"] for n in cols["nodes"]}
    _, db = served.json("/api/hierarchy?parent=sqldb:shop")
    assert {g.PROC, g.VIEW, g.ORDERS} <= {n["id"] for n in db["nodes"]}
    assert all("has_children" in n for n in db["nodes"])


def test_lineage_gives_depth_side_and_the_edges_between_the_nodes_shown(served):
    _, d = served.json("/api/lineage?node=sqltable:shop.dbo.orders&direction=in&depth=6")
    by_id = {n["id"]: n for n in d["nodes"]}
    assert by_id[g.ORDERS]["depth"] == 0 and by_id[g.ORDERS]["role"] == "start"
    assert by_id[g.PROC]["depth"] == 1 and by_id[g.STMT_SAVE]["depth"] == 2 and by_id[g.SAVE]["depth"] == 3 and by_id[g.POST]["depth"] == 4
    assert all(by_id[i]["side"] == "in" for i in (g.PROC, g.STMT_SAVE, g.SAVE, g.POST))
    pairs = {(e["src"], e["rel"], e["dst"]) for e in d["edges"]}
    assert (g.PROC, "WRITES", g.ORDERS) in pairs and (g.STMT_SAVE, "MAPS_TO", g.PROC) in pairs and (g.SAVE, "CALLS", g.STMT_SAVE) in pairs and (g.POST, "CALLS", g.SAVE) in pairs
    assert (g.SAVE, "CALLS", g.STMT_GET) in pairs and (g.STMT_GET, "MAPS_TO", g.VIEW) in pairs                   # the other branch, reached through the view
    _, out = served.json("/api/lineage?node=" + urllib.parse.quote(g.POST) + "&direction=out&depth=5")
    o = {n["id"]: n for n in out["nodes"]}
    assert o[g.SAVE]["side"] == "out" and g.ORDERS in o and o[g.ORDERS]["depth"] == 4
    _, both = served.json("/api/lineage?node=" + urllib.parse.quote(g.SAVE) + "&direction=both&depth=2")
    assert {n["side"] for n in both["nodes"]} >= {"in", "out", "start"}
    status, bad = served.json("/api/lineage?node=sqltable:shop.dbo.orders&direction=sideways")
    assert status == 400 and "direction" in bad["message"]
    _, amb = served.json("/api/lineage?node=Orders")
    assert amb["status"] == "ambiguous" and len(amb["candidates"]) >= 2                                         # never a silent pick


def test_coverage_combines_database_totals_and_details(served):
    status, c = served.json("/api/coverage")
    assert status == 200 and c["stats"]["nodes"]["total"] > 0 and c["stats"]["coverage"]["unresolved_references"]
    assert c["details"]["parse_errors"][0]["message"] == "cannot parse trailing batch"
    assert c["details"]["unresolved_examples"][0]["kind"] == "ibatis_include_not_found"
    assert c["report"] is None and c["manifest"] is None and any("coverage.json does not exist" in n for n in c["query_notes"])


def test_meta_lists_the_endpoints_and_defaults(served):
    _, m = served.json("/api/meta")
    assert m["trust_defaults"] == {"min_confidence": 0.8, "evidence_classes": ["codegraph", "config", "parser", "regex", "structural"], "include_vendor": False, "include_likely": False}
    assert {"lineage", "hierarchy", "explain_edge", "neighbors"} <= set(m["endpoints"]) and "read_sql" not in m["endpoints"]
    assert "Table" in m["labels"] and "READS" in m["relationships"] and m["database"]["content_hash"]
    assert m["endpoints"]["lineage"]["arguments"]["min_confidence"]["maximum"] == 1


def test_read_sql_is_not_exposed_and_only_known_endpoints_exist(served):
    assert "read_sql" not in ENDPOINTS
    for p in ("/api/read_sql?sql=select%201", "/api/nope", "/api/", "/api", "/api/a/b", "/api/..", "/api/%2e%2e"):
        status, body = served.json(p)
        assert status == 404 and body["status"] == "error", p


def test_bad_parameters_are_refused_with_a_message(served):
    for path, text in (("/api/callers_of", "missing required"), ("/api/callers_of?node=x&depth=abc", "integer"), ("/api/callers_of?node=x&depth=99", "between"),
                       ("/api/callers_of?node=x&min_confidence=2", "between"), ("/api/callers_of?node=x&bogus=1", "unknown argument"),
                       ("/api/callers_of?node=a&node=b", "given 2 times"), ("/api/callers_of?node=x&include_vendor=maybe", "true or false"),
                       ("/api/callers_of?node=" + "x" * 2001, "too long"), ("/api/callers_of?" + "&".join(f"a{i}=1" for i in range(40)), "too many"),
                       ("/api/callers_of?node=x&evidence_classes=bogus", "unknown evidence class"), ("/api/meta?x=1", "no parameters")):
        status, body = served.json(path)
        assert status == 400 and text in body["message"], (path, body)


def test_coerce_arguments_follows_the_tool_schemas():
    tool = ENDPOINTS["lineage"]
    a = coerce_arguments(tool, "node=a&depth=2&include_members=false&rels=READS,WRITES&rels=CALLS&limit=5&min_confidence=0.5&origins=first-party")
    assert a == {"node": "a", "depth": 2, "include_members": False, "rels": ["READS", "WRITES", "CALLS"], "limit": 5, "min_confidence": 0.5, "origins": ["first-party"]}
    assert coerce_arguments(tool, "node=a&depth=&limit=") == {"node": "a"}                            # an empty value is "not given"


# ------------------------------------------------------------------------------------------------------ untrusted text
def test_a_hostile_node_name_travels_as_data_never_as_markup(served):
    status, headers, body = served.get("/api/search_nodes?query=img&limit=50")
    text = body.decode("ascii")
    assert status == 200 and "<" not in text and ">" not in text and "&" not in text                       # escaped as \u003c in the JSON text
    data = json.loads(text)
    assert HOSTILE in {n["name"] for n in data["nodes"]}                                                     # and it round-trips as the exact string
    status, headers, body = served.get("/api/callers_of?node=" + urllib.parse.quote(g.PROC) + "&depth=2")
    assert b"<img" not in body
    _, edge = served.json("/api/lineage?node=sqlproc:shop.dbo.usp_saveorder&direction=in&depth=1")
    assert HOSTILE in {e["snippet"] for e in edge["edges"]}
    assert headers["content-type"].startswith("application/json") and headers["x-content-type-options"] == "nosniff"


def test_secrets_in_snippets_are_redacted_by_the_query_layer(served):
    _, d = served.json("/api/callers_of?node=sqlproc:shop.dbo.usp_saveorder&min_confidence=0.5")
    blob = json.dumps(d)
    assert g.FAKE_PASSWORD not in blob and "redacted" in blob


# ------------------------------------------------------------------------------------------------------ the static files
def test_the_page_and_its_files_are_served_with_the_security_headers(served):
    status, h, body = served.get("/")
    assert status == 200 and h["content-type"] == "text/html; charset=utf-8" and b"<title>Legacy code graph</title>" in body
    assert h["content-security-policy"] == CSP and "unsafe-inline" not in CSP and "unsafe-eval" not in CSP and "default-src 'none'" in CSP
    assert "script-src 'self'" in CSP and "connect-src 'self'" in CSP and "frame-ancestors 'none'" in CSP
    assert h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "no-referrer"
    assert not [k for k in h if k.startswith("access-control-")]                                            # no CORS headers: the page is same-origin only
    for p, ctype in (("/app.mjs", "text/javascript"), ("/style.css", "text/css"), ("/theme.json", "application/json"), ("/vendor/cytoscape.min.js", "text/javascript"),
                     ("/js/views/lineage.mjs", "text/javascript"), ("/vendor/MANIFEST.json", "application/json"), ("/vendor/licenses/cytoscape-3.34.4.LICENSE.txt", "text/plain")):
        status, h, body = served.get(p)
        assert status == 200 and h["content-type"].startswith(ctype) and body, p
        assert h["content-security-policy"] == CSP and h["x-content-type-options"] == "nosniff"


def test_head_has_no_body_and_other_methods_are_refused(served):
    status, h, body = served.get("/", method="HEAD")
    assert status == 200 and body == b"" and int(h["content-length"]) > 100
    for m in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"):
        status, h, body = served.get("/api/meta", method=m)
        assert status == 405 and h["allow"] == "GET, HEAD", m
        assert not [k for k in h if k.startswith("access-control-")]


def test_path_traversal_is_not_possible(served, graph_db):
    secret = graph_db.read_bytes()[:16]
    attempts = ["/..%2f..%2fdb%2fcodegraph.sqlite", "/%2e%2e/db/codegraph.sqlite", "/..%2fmanifest.json", "/vendor/..%2f..%2f..%2fdb%2fcodegraph.sqlite",
                "/../db/codegraph.sqlite", "/vendor/../../db/codegraph.sqlite", "/%2e%2e%2f%2e%2e%2fdb%2fcodegraph.sqlite", "/..%5c..%5cdb%5ccodegraph.sqlite",
                "/vendor%2f..%2f..%2fdb%2fcodegraph.sqlite", "/%252e%252e/db/codegraph.sqlite", "/db/codegraph.sqlite", "/index.html%00.png", "/%00", "/./index.html",
                "/vendor/./cytoscape.min.js", "//etc/passwd", "/\\..\\x", "/.codegraph-output", "/vendor/", "/js", "/js/", "/vendor", "/..", "/%2e%2e", "/C:/Windows/win.ini",
                "/vendor/cytoscape.min.js::$DATA", "/vendor/cytoscape.min.js:x", "/index.html.", "/index.html%20", "/index.html/", "/index.html%2f..%2f..%2fdb%2fcodegraph.sqlite"]
    for p in attempts:
        status, h, body = served.get(p)
        assert status in (400, 404), (p, status)
        assert secret not in body and b"SQLite format 3" not in body, p


def test_dot_files_unknown_types_and_symlinks_are_not_served(served, graph_db):
    v = graph_db.parent.parent / "viewer"
    (v / ".hidden.json").write_text("{}", encoding="utf-8")
    (v / "copy.sqlite").write_bytes(graph_db.read_bytes())
    (v / "notes").write_text("x", encoding="utf-8")
    for p in ("/.hidden.json", "/copy.sqlite", "/notes"):
        assert served.get(p)[0] == 404, p
    try:
        os.symlink(graph_db, v / "linked.json")
    except (OSError, NotImplementedError):
        return                                                                                       # no symlink privilege (Windows): the resolve() check is covered above
    assert served.get("/linked.json")[0] == 404                                                      # resolves outside the viewer directory


def test_a_foreign_host_header_is_refused(served):
    port = served.port
    for host in ("evil.example", f"evil.example:{port}", f"127.0.0.1.evil.example:{port}", f"127.0.0.1:{port + 1}", "127.0.0.1", f"localhost.evil.example:{port}",
                 f"[::1]:{port}", f"0.0.0.0:{port}", f"192.168.1.5:{port}", ""):
        for path in ("/", "/api/meta", "/app.mjs"):
            status, _, body = served.get(path, headers={"Host": host})
            assert status == 403 and b"Host" in body, (host, path, status)
    for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"):
        assert served.get("/api/health", headers={"Host": host})[0] == 200, host


def test_a_request_without_a_host_header_is_refused(served):
    s = socket.create_connection(("127.0.0.1", served.port), timeout=5)
    s.sendall(b"GET /api/health HTTP/1.0\r\n\r\n")
    data = b""
    while chunk := s.recv(4096):
        data += chunk
    s.close()
    assert data.startswith(b"HTTP/1.0 403") or data.startswith(b"HTTP/1.1 403")


def test_a_foreign_origin_is_refused_and_no_cors_header_is_ever_sent(served):
    port = served.port
    for origin in ("http://evil.example", f"http://evil.example:{port}", "null", "https://127.0.0.1:%d" % port, "http://localhost.evil.example"):
        assert served.get("/api/health", headers={"Origin": origin})[0] == 403, origin
    status, h, _ = served.get("/api/health", headers={"Origin": f"http://127.0.0.1:{port}"})
    assert status == 200 and not [k for k in h if k.startswith("access-control-")]
    assert served.get("/api/health", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert served.get("/api/health", headers={"Sec-Fetch-Site": "same-origin"})[0] == 200


def test_request_limits(served):
    assert served.get("/api/health?" + "a" * 5000)[0] == 414
    assert served.get("/x" * 3000)[0] == 414
    assert served.get("/api/health", headers={"Content-Length": "5"})[0] == 400                      # a GET with a body is refused
    assert served.get("/api/health", headers={"Transfer-Encoding": "chunked"})[0] == 400


def test_a_busy_server_answers_503_instead_of_queueing_without_limit(served):
    held = []
    while served.server.slots.acquire(blocking=False):
        held.append(1)
    try:
        assert served.get("/api/health")[0] == 503
    finally:
        for _ in held:
            served.server.slots.release()
    assert served.get("/api/health")[0] == 200


def test_an_idle_connection_is_dropped(graph_db, monkeypatch):
    monkeypatch.setattr(Handler, "timeout", 0.3)
    out = out_dir_of(graph_db)
    srv = start(out)
    try:
        s = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
        s.sendall(b"GET /api/health HTTP/1.0\r\nHost: x")                                          # never finishes the request
        t0 = time.time()
        try:
            data = s.recv(1024)
        except ConnectionResetError:                                                                 # Windows reports a closed connection this way
            data = b""
        assert data == b"" and time.time() - t0 < 3                                                  # the server closed it
        s.close()
        assert Client(srv).get("/api/health")[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_server_binds_to_loopback_by_default_and_warns_otherwise(graph_db, capsys, monkeypatch):
    out = out_dir_of(graph_db)
    srv = make_server(out, port=0)
    try:
        assert srv.server_address[0] == "127.0.0.1" and srv.url.startswith("http://127.0.0.1:")
    finally:
        srv.server_close()
    seen = {}

    class Stub:
        url = "http://0.0.0.0:1/"

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            seen["closed"] = True

    monkeypatch.setattr(vserver, "make_server", lambda *a, **k: seen.setdefault("args", (a, k)) and Stub())
    assert cli.main(["serve", "--out", str(out), "--host", "0.0.0.0", "--port", "0"]) == cli.EXIT_OK
    err = capsys.readouterr().err
    assert "WARNING" in err and "0.0.0.0" in err and "no authentication" in err and seen["closed"]
    assert cli.main(["serve", "--out", str(out), "--port", "0"]) == cli.EXIT_OK
    assert "WARNING" not in capsys.readouterr().err


def test_there_is_no_write_path_in_the_server_code():
    """The handler defines GET and HEAD only; everything else is 405. A source check, so a later change cannot add one unnoticed."""
    import inspect
    src = inspect.getsource(vserver)
    assert "def do_GET" in src and "def do_HEAD" in src
    assert "def do_POST" not in src and "wfile.write" in src
    assert "open(" not in src.replace("urlopen", "") and "write_text" not in src and "write_bytes" not in src and "sqlite3" not in src
    from legacy_graph.viewer import api
    assert "sqlite3" not in inspect.getsource(api) and "execute(" not in inspect.getsource(api)             # the API reads only through the query library


# ------------------------------------------------------------------------------------------------------ schema version, rebuilds
def set_pragma(path: Path, **pragmas):
    con = sqlite3.connect(path)
    for k, v in pragmas.items():
        con.execute(f"PRAGMA {k}={v}")
    con.commit()
    con.close()


def test_an_incompatible_schema_version_is_refused(tmp_path, capsys):
    db = g.build_db(tmp_path, sub="old")
    out = out_dir_of(db)
    set_pragma(db, user_version=99)
    with pytest.raises(DatabaseError, match="schema version 99"):
        make_server(out, port=0)
    assert cli.main(["serve", "--out", str(out), "--port", "0"]) == cli.EXIT_BUILD_FAILED
    err = capsys.readouterr().err
    assert "cannot serve" in err and "schema version 99" in err and "supports version 1" in err


def test_a_foreign_application_id_is_refused(tmp_path, capsys):
    db = g.build_db(tmp_path, sub="foreign")
    out = out_dir_of(db)
    set_pragma(db, application_id=12345)
    with pytest.raises(DatabaseError, match="not a legacy-graph database"):
        make_server(out, port=0)
    assert cli.main(["serve", "--out", str(out), "--port", "0"]) == cli.EXIT_BUILD_FAILED
    assert "not a legacy-graph database" in capsys.readouterr().err


def test_a_missing_database_and_a_foreign_directory_are_refused(tmp_path, capsys):
    out = output.prepare(tmp_path / "empty").root
    assert cli.main(["serve", "--out", str(out), "--port", "0"]) == cli.EXIT_BUILD_FAILED and "no database" in capsys.readouterr().err
    plain = tmp_path / "plain"
    (plain / "db").mkdir(parents=True)
    assert cli.main(["serve", "--out", str(plain), "--port", "0"]) == cli.EXIT_BUILD_FAILED
    assert "marker" in capsys.readouterr().err and not (plain / "viewer").exists()                  # nothing is copied into a directory this tool did not create


def test_the_real_command_exits_non_zero_on_a_schema_mismatch(tmp_path):
    import subprocess
    db = g.build_db(tmp_path, sub="proc")
    out = out_dir_of(db)
    set_pragma(db, user_version=7)
    p = subprocess.run([sys.executable, "-m", "legacy_graph", "serve", "--out", str(out), "--port", "0"], capture_output=True, text=True, timeout=60)
    assert p.returncode != 0 and "schema version 7" in p.stderr and p.stdout == ""


def test_a_database_replaced_by_an_incompatible_one_while_serving_is_reported_by_the_api_and_the_page_is_still_served(tmp_path):
    db = g.build_db(tmp_path, sub="live")
    out = out_dir_of(db)
    srv = start(out)
    c = Client(srv)
    try:
        assert c.json("/api/meta")[0] == 200
        old = c.json("/api/health")[1]["content_hash"]
        fewer = [x for x in g.EDGES if not (x["rel"] == "CALLS" and x["from"] == g.POST)]
        g.build_db(tmp_path, edges=fewer, sub="live")                                                 # rebuilt: picked up without a restart
        _, h = c.json("/api/health")
        assert h["content_hash"] != old
        _, d = c.json("/api/callers_of?node=" + urllib.parse.quote(g.SAVE) + "&depth=2")
        assert g.POST not in {n["id"] for n in d["nodes"]}
        set_pragma(db, user_version=99)
        for p in ("/api/meta", "/api/health", "/api/lineage?node=x", "/api/coverage"):
            status, body = c.json(p)
            assert status == 503 and body["kind"] == "database" and "schema version 99" in body["message"], p
        assert c.get("/")[0] == 200 and c.get("/app.mjs")[0] == 200                                    # the page loads and shows the reason
        db.unlink()
        status, body = c.json("/api/meta")
        assert status == 503 and body["kind"] == "database"
    finally:
        srv.shutdown()
        srv.server_close()


def test_unsafe_segment_refuses_windows_spellings_on_every_platform():
    from legacy_graph.viewer.server import unsafe_segment
    for bad in ("", ".", "..", ".hidden", "cytoscape.min.js::$DATA", "a.js:stream", "index.html.", "index.html ", "C:"):
        assert unsafe_segment(bad), bad
    for good in ("index.html", "cytoscape.min.js", "app.mjs", "theme.json", "a-b_c.css"):
        assert not unsafe_segment(good), good
