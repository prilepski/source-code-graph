"""The MCP server: protocol behaviour in process, and the real `legacy-graph mcp` command over pipes."""
from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest

import qgraph as g
from legacy_graph import mcp
from legacy_graph.mcp.server import SUPPORTED_PROTOCOLS, Server
from legacy_graph.query import GraphStore, QueryEngine

EXPECTED_TOOLS = {"get_schema", "graph_stats", "list_scopes", "search_nodes", "get_node", "resolve_name", "callers_of", "callees_of", "dependencies_of",
                  "dependents_of", "neighbors", "trace_path", "impact_of", "table_usage", "where_used_ibatis", "explain_edge", "read_sql"}


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    return g.build_db(tmp_path_factory.mktemp("mcp"))


@pytest.fixture()
def srv(db):
    return Server(QueryEngine(GraphStore(db)))


def rpc(srv, method, params=None, rid=1):
    msg = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        msg["params"] = params
    return srv.handle(msg)


def call(srv, name, **args):
    r = rpc(srv, "tools/call", {"name": name, "arguments": args})["result"]
    assert json.loads(r["content"][0]["text"]) == r["structuredContent"]            # the text block and the structured block agree
    return r["structuredContent"], r["isError"]


# ------------------------------------------------------------------------------------------------------ protocol
def test_initialize_negotiates_the_protocol_version(srv):
    r = rpc(srv, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})["result"]
    assert r["protocolVersion"] == "2024-11-05" and r["serverInfo"]["name"] == "legacy-graph" and "tools" in r["capabilities"] and r["instructions"]
    r = rpc(srv, "initialize", {"protocolVersion": "1999-01-01"})["result"]
    assert r["protocolVersion"] == SUPPORTED_PROTOCOLS[0]


def test_notifications_get_no_answer_and_ping_works(srv):
    assert srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert srv.handle({"jsonrpc": "2.0", "method": "notifications/whatever", "params": {"a": 1}}) is None
    assert rpc(srv, "ping")["result"] == {}


def test_bad_requests_get_json_rpc_errors(srv):
    assert rpc(srv, "no/such")["error"]["code"] == -32601
    assert srv.handle({"jsonrpc": "1.0", "id": 5, "method": "ping"})["error"]["code"] == -32600
    assert srv.handle([1])["error"]["code"] == -32600 and srv.handle("x")["error"]["code"] == -32600
    assert rpc(srv, "tools/call", {"name": "nope"})["error"]["code"] == -32602
    assert srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": [1]})["error"]["code"] == -32602


def test_the_tool_list_is_complete_read_only_and_well_formed(srv):
    tools = rpc(srv, "tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == EXPECTED_TOOLS and len(tools) == len(EXPECTED_TOOLS) == len(mcp.TOOLS)
    for t in tools:
        assert re.fullmatch(r"[a-z]+(_[a-z]+)*", t["name"]) and len(t["description"]) > 40
        assert t["annotations"]["readOnlyHint"] is True and t["annotations"]["destructiveHint"] is False
        sch = t["inputSchema"]
        assert sch["type"] == "object" and sch["additionalProperties"] is False and set(sch.get("required", [])) <= set(sch["properties"])
        json.dumps(sch)
    by = {t["name"]: t for t in tools}
    for name in ("callers_of", "callees_of", "dependencies_of", "dependents_of", "neighbors", "trace_path", "impact_of", "table_usage", "where_used_ibatis", "get_node"):
        assert {"min_confidence", "evidence_classes", "include_vendor", "include_likely"} <= set(by[name]["inputSchema"]["properties"]), name
    assert "include_vendor" in by["search_nodes"]["inputSchema"]["properties"] and "min_confidence" not in by["search_nodes"]["inputSchema"]["properties"]
    assert by["impact_of"]["inputSchema"]["required"] == ["node"] and by["trace_path"]["inputSchema"]["required"] == ["source", "target"]


# ------------------------------------------------------------------------------------------------------ calls
def test_tools_return_text_and_structured_content(srv):
    out, err = call(srv, "callers_of", node=g.SAVE)
    assert not err and out["status"] == "ok" and [n["id"] for n in out["nodes"] if n.get("depth") == 1] == [g.POST]
    out, err = call(srv, "table_usage", node="dbo.Orders")
    assert not err and out["status"] == "ambiguous" and len(out["candidates"]) == 2                  # ambiguity is an answer, not an error
    out, err = call(srv, "table_usage", node=g.ORDERS, include_columns=False)
    assert {u["accessor"] for u in out["usage"]} == {g.PROC, g.VIEW}


def test_trust_arguments_reach_the_library(srv):
    out, _ = call(srv, "callers_of", node=g.PROC, min_confidence=0.5)
    assert any(n["id"] == g.LEGACY for n in out["nodes"]) and out["filters"]["min_confidence"] == 0.5
    out, _ = call(srv, "callers_of", node=g.SAVE, include_vendor=True)
    assert any(n["id"] == g.VENDOR for n in out["nodes"])


@pytest.mark.parametrize("name,args,fragment", [
    ("callers_of", {}, "missing required"), ("callers_of", {"node": g.SAVE, "bogus": 1}, "unknown argument"),
    ("callers_of", {"node": 5}, "must be of type string"), ("callers_of", {"node": g.SAVE, "depth": 0}, "between 1 and 12"),
    ("callers_of", {"node": g.SAVE, "depth": 99}, "between 1 and 12"), ("callers_of", {"node": g.SAVE, "min_confidence": 1.5}, "between 0 and 1"),
    ("callers_of", {"node": g.SAVE, "include_vendor": "yes"}, "type boolean"), ("neighbors", {"node": g.SAVE, "direction": "up"}, "one of"),
    ("callers_of", {"node": g.SAVE, "rels": ["NOPE"]}, "unknown relationship"), ("read_sql", {"sql": "DELETE FROM nodes"}, "only SELECT"),
    ("list_scopes", {"kind": "x"}, "one of"), ("callers_of", {"node": g.SAVE, "evidence_classes": ["nope"]}, "unknown evidence class"),
])
def test_bad_arguments_are_tool_errors_with_a_message(srv, name, args, fragment):
    out, err = call(srv, name, **args)
    assert err is True and out["status"] == "error" and fragment in out["message"], out


def test_no_secret_or_stack_trace_in_errors_and_results(srv, monkeypatch):
    out, _ = call(srv, "callers_of", node=g.PROC, min_confidence=0.5)
    assert "hunter2" not in json.dumps(out)
    monkeypatch.setattr(srv.engine, "graph_stats", lambda: (_ for _ in ()).throw(RuntimeError("boom with Pass" + "word=hunter2")))
    out, err = call(srv, "graph_stats")
    assert err and "hunter2" not in json.dumps(out) and "Traceback" not in json.dumps(out) and "RuntimeError" in out["message"]


def test_resources_and_prompts(srv):
    res = rpc(srv, "resources/list")["result"]["resources"]
    assert {r["uri"] for r in res} == {"graph://schema", "graph://id-rules"}
    schema = json.loads(rpc(srv, "resources/read", {"uri": "graph://schema"})["result"]["contents"][0]["text"])
    assert schema["id_rules"] and any(x["label"] == "IbatisStatement" for x in schema["labels"])
    rules = json.loads(rpc(srv, "resources/read", {"uri": "graph://id-rules"})["result"]["contents"][0]["text"])
    assert rules["formats"]["IbatisStatement"].startswith("ibatis:")
    assert rpc(srv, "resources/read", {"uri": "graph://nope"})["error"]["code"] == -32602
    assert rpc(srv, "resources/templates/list")["result"] == {"resourceTemplates": []}
    prompts = {p["name"] for p in rpc(srv, "prompts/list")["result"]["prompts"]}
    assert prompts == {"impact_analysis", "trace_request"}
    msg = rpc(srv, "prompts/get", {"name": "impact_analysis", "arguments": {"node": "dbo.Orders"}})["result"]["messages"][0]
    assert "dbo.Orders" in msg["content"]["text"] and "{node}" not in msg["content"]["text"]
    assert rpc(srv, "prompts/get", {"name": "impact_analysis"})["error"]["code"] == -32602
    t = rpc(srv, "prompts/get", {"name": "trace_request", "arguments": {"from": "A", "to": "B"}})["result"]["messages"][0]["content"]["text"]
    assert "Trace how A reaches B" in t


def test_serve_loop_handles_garbage_blank_lines_and_batches(srv):
    import io
    lines = [b"", b"not json", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
             json.dumps([{"jsonrpc": "2.0", "id": 2, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}]).encode(),
             b"\xff\xfe", json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}).encode()]
    out = io.BytesIO()
    srv.serve(io.BytesIO(b"\n".join(lines) + b"\n"), out)
    got = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [x.get("id") for x in got] == [None, 1, 2, None, 3] and got[0]["error"]["code"] == -32700 and got[3]["error"]["code"] == -32700


# ------------------------------------------------------------------------------------------------------ the real command
def _run(args, requests, cwd=None):
    inp = "".join(json.dumps(r) + "\n" for r in requests).encode()
    return subprocess.run([sys.executable, "-m", "legacy_graph", "mcp", *args], input=inp, capture_output=True, timeout=120, cwd=cwd)


REQS = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "impact_of", "arguments": {"node": g.ORDERS}}}]


def _check(p):
    assert p.returncode == 0, p.stderr.decode()[-500:]
    lines = p.stdout.decode("utf-8").splitlines()
    msgs = [json.loads(x) for x in lines]                                  # stdout carries nothing but JSON-RPC messages
    assert [m["id"] for m in msgs] == [1, 2, 3] and all(m["jsonrpc"] == "2.0" for m in msgs)
    assert len(msgs[1]["result"]["tools"]) == len(EXPECTED_TOOLS)
    sc = msgs[2]["result"]["structuredContent"]
    assert sc["status"] == "ok" and sc["total_impacted"] == 7 and not msgs[2]["result"]["isError"]


def test_command_serves_an_output_directory(db):
    out = db.parent.parent
    before = sorted(p.relative_to(out).as_posix() for p in out.rglob("*"))
    _check(_run(["--out", str(out)], REQS))
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == before                  # nothing written, not even a journal


def test_command_reads_output_dir_from_the_config(db, tmp_path):
    out = db.parent.parent
    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"version": 1, "output": {"dir": str(out)}, "repositories": [{"name": "shop", "path": str(repo)}]}), encoding="utf-8")
    _check(_run(["--config", str(cfg)], REQS))


def test_command_immutable_flag(db):
    _check(_run(["--out", str(db.parent.parent), "--immutable"], REQS))


def test_command_fails_cleanly_without_a_database(tmp_path):
    p = _run(["--out", str(tmp_path)], REQS)
    assert p.returncode == 1 and p.stdout == b"" and b"no database" in p.stderr
    bad = tmp_path / "config.json"
    bad.write_text("{not json", encoding="utf-8")
    p = _run(["--config", str(bad)], REQS)
    assert p.returncode == 2 and p.stdout == b""
    assert _run([], REQS).returncode == 2                                                          # one of --config / --out is required
