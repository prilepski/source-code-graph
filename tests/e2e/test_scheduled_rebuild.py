"""Scheduled rebuilds (design doc Phase 10): a nightly full rebuild into the same output directory must be safe to run while people use the graph.

* the new database replaces the old one only when it is complete and verified, in one step, and a running `serve` or `mcp` keeps answering across it;
* a failed build leaves the previous good database, reports and manifest untouched;
* `manifest.json` (and `legacy-graph status`) carry a content hash that tells a script whether the rebuild changed anything;
* `legacy-graph status` is read-only and exits with code 2 when the output is missing or inconsistent.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_build_pipeline import cfg_dict, world  # noqa: E402,F401  (the two-repository fixture)

from legacy_graph import cli, config, loader, orchestrator  # noqa: E402
from legacy_graph.mcp.server import Server  # noqa: E402
from legacy_graph.query import GraphStore, QueryEngine  # noqa: E402
from legacy_graph.status import StatusError, read_status  # noqa: E402
from legacy_graph.viewer.server import make_server  # noqa: E402

sys.path.insert(0, str(Path(__file__).parents[1] / "unit"))
from test_viewer_server import Client, start  # noqa: E402


def write_config(world, out, tmp_path, mode="ok") -> Path:
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg_dict(world, out, mode)), encoding="utf-8")
    return p


def rebuild(cfgp: Path):
    return orchestrator.run_build(config.load_config(cfgp))


def add_table(world, name="Invoices"):
    (world / "aqs" / "db" / f"{name}.sql").write_text(f"CREATE TABLE dbo.{name} (Id INT)\n", encoding="utf-8")


def snapshot(out: Path) -> dict[str, bytes]:
    """Every file of the build the consumers see (database, reports, manifest), by relative path."""
    files = [out / "manifest.json", *sorted(p for d in ("db", "reports") for p in (out / d).rglob("*") if p.is_file())]
    return {p.relative_to(out).as_posix(): p.read_bytes() for p in files}


def mcp_hash(srv: Server) -> str:
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "graph_stats", "arguments": {}}})["result"]
    assert r["isError"] is False
    return r["structuredContent"]["database"]["content_hash"]


# ------------------------------------------------------------------------------------------------------ the swap
def test_a_rebuild_replaces_the_database_while_serve_and_mcp_keep_answering(world, tmp_path, monkeypatch):
    out = tmp_path / "out"
    cfgp = write_config(world, out, tmp_path)
    first = rebuild(cfgp)
    old = first.stats.content_hash
    viewer = start(out)
    client = Client(viewer)
    mcp = Server(QueryEngine(GraphStore.from_output_dir(out)))
    assert client.json("/api/health")[1]["content_hash"] == old and mcp_hash(mcp) == old

    seen: dict[str, object] = {}
    real_link = orchestrator.run_linkers

    def while_the_build_is_running(*a, **k):               # the middle of the second build: adapters done, nothing published yet
        seen["viewer"] = client.json("/api/health")
        seen["mcp"] = mcp_hash(mcp)
        con = loader.open_readonly(out / "db" / "codegraph.sqlite")
        try:
            seen["db_is_old"] = con.execute("SELECT value FROM meta WHERE key='content_hash'").fetchone()[0]
        finally:
            con.close()                                    # an open connection would stop Windows from replacing the file
        return real_link(*a, **k)
    monkeypatch.setattr(orchestrator, "run_linkers", while_the_build_is_running)

    polled: list[tuple[int, str | None]] = []
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            status, body = client.json("/api/health")
            polled.append((status, body.get("content_hash")))
            time.sleep(0.002)
    poller = threading.Thread(target=poll, daemon=True)
    poller.start()
    try:
        add_table(world)
        second = rebuild(cfgp)
    finally:
        stop.set()
        poller.join(10)
        viewer.shutdown()
        viewer.server_close()
    new = second.stats.content_hash

    assert new != old
    assert seen["viewer"][0] == 200 and seen["viewer"][1]["content_hash"] == old and seen["mcp"] == old and seen["db_is_old"] == old     # old graph served mid-build
    assert polled and all(s == 200 for s, _ in polled), [p for p in polled if p[0] != 200][:3]                                         # never a 503, never a gap
    assert {h for _, h in polled} <= {old, new}                                                                                        # old or new, never a mix
    assert mcp_hash(mcp) == new                                                                                                         # picked up without a restart
    assert sorted(p.name for p in (out / "db").iterdir()) == ["codegraph.sqlite"] and not (out / "work" / "stage").exists()           # no temp file left behind
    assert read_status(out)["content_hash"] == new


# ------------------------------------------------------------------------------------------------------ failures leave the previous build alone
def break_adapter(world, tmp_path, out):
    return write_config(world, out, tmp_path, mode="fail")


def failing_verification(monkeypatch):
    monkeypatch.setattr(orchestrator, "verify_database", lambda path, stats: ["integrity_check: simulated"])


def failing_load(monkeypatch):
    def boom(*a, **k):
        raise loader.LoadError("simulated load failure")
    monkeypatch.setattr(orchestrator, "build_database", boom)


def failing_reports(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("simulated report failure")
    monkeypatch.setattr(orchestrator, "write_reports", boom)


@pytest.mark.parametrize("failure", ["adapter", "verification", "load", "reports"])
def test_a_failed_build_leaves_the_previous_good_graph_untouched(world, tmp_path, monkeypatch, failure):
    out = tmp_path / "out"
    cfgp = write_config(world, out, tmp_path)
    old_hash = rebuild(cfgp).stats.content_hash
    before = snapshot(out)
    viewer = start(out)
    try:
        add_table(world)                                    # the sources changed, so a build that wrote anything would differ
        if failure == "adapter":
            cfgp = break_adapter(world, tmp_path, out)
        else:
            {"verification": failing_verification, "load": failing_load, "reports": failing_reports}[failure](monkeypatch)
        with pytest.raises((orchestrator.BuildError, loader.LoadError, RuntimeError)):
            rebuild(cfgp)
        assert snapshot(out) == before                                                                                  # byte for byte
        assert read_status(out)["content_hash"] == old_hash
        assert Client(viewer).json("/api/health")[1]["content_hash"] == old_hash                                         # still serving the old graph
        assert sorted(p.name for p in (out / "db").iterdir()) == ["codegraph.sqlite"]
    finally:
        viewer.shutdown()
        viewer.server_close()
    monkeypatch.undo()                                                                                                    # the next night's build works again
    assert rebuild(write_config(world, out, tmp_path)).stats.content_hash != old_hash


def test_the_cli_reports_a_failed_rebuild_and_keeps_the_old_database(world, tmp_path, capsys):
    out = tmp_path / "out"
    rebuild(write_config(world, out, tmp_path))
    before = snapshot(out)
    assert cli.main(["build", "--config", str(break_adapter(world, tmp_path, out))]) == cli.EXIT_BUILD_FAILED
    assert "build failed: adapter 'fixture-sql' failed" in capsys.readouterr().err
    assert snapshot(out) == before


def test_the_first_build_failing_leaves_no_database(world, tmp_path):
    out = tmp_path / "out"
    with pytest.raises(orchestrator.BuildError):
        rebuild(break_adapter(world, tmp_path, out))
    assert not (out / "db").exists() and not (out / "manifest.json").exists()
    with pytest.raises(StatusError, match="no manifest.json"):
        read_status(out)


# ------------------------------------------------------------------------------------------------------ did anything change?
def status_json(out: Path) -> dict:
    p = subprocess.run([sys.executable, "-m", "legacy_graph", "status", "--out", str(out), "--json"], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_the_content_hash_tells_a_script_whether_a_rebuild_changed_anything(world, tmp_path):
    out = tmp_path / "out"
    cfgp = write_config(world, out, tmp_path)
    rebuild(cfgp)
    h1 = status_json(out)["content_hash"]
    manifest1 = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest1["db"]["content_hash"] == h1

    rebuild(cfgp)                                           # nothing changed in the sources: the same graph, so the same hash
    assert status_json(out)["content_hash"] == h1

    add_table(world)                                        # a source file changed: a different hash
    rebuild(cfgp)
    h3 = status_json(out)["content_hash"]
    assert h3 != h1
    (world / "aqs" / "db" / "Invoices.sql").unlink()        # and back again: the hash returns, it depends on content and not on history
    rebuild(cfgp)
    assert status_json(out)["content_hash"] == h1


# ------------------------------------------------------------------------------------------------------ `legacy-graph status`
def test_status_prints_the_manifest_summary(world, tmp_path, capsys):
    out = tmp_path / "out"
    res = rebuild(write_config(world, out, tmp_path))
    assert cli.main(["status", "--out", str(out)]) == cli.EXIT_OK
    text = capsys.readouterr().out
    c = res.manifest["counts"]
    for line in ("status: ok", f"schema_version: {res.manifest['schema_version']}", f"nodes: {c['nodes']}", f"edges: {c['edges']}", f"parse_errors: {c['parse_errors']}",
                 f"built_at: {res.manifest['built_at']}", f"content_hash: {res.stats.content_hash}", "database: db/codegraph.sqlite", "repository aqs:"):
        assert line in text, line
    assert cli.main(["status", "--config", str(tmp_path / "config.json")]) == cli.EXIT_OK                  # also by configuration file
    capsys.readouterr()
    assert cli.main(["status", "--out", str(out), "--json"]) == cli.EXIT_OK
    j = json.loads(capsys.readouterr().out)
    assert j["status"] == "ok" and j["content_hash"] == res.stats.content_hash and j["counts"]["nodes"] == c["nodes"] and j["built_at"] == res.manifest["built_at"]


def test_status_writes_nothing(world, tmp_path):
    out = tmp_path / "out"
    rebuild(write_config(world, out, tmp_path))
    before = {p.relative_to(out).as_posix(): (p.stat().st_mtime_ns, p.stat().st_size) for p in out.rglob("*") if p.is_file()}
    assert cli.main(["status", "--out", str(out)]) == cli.EXIT_OK
    assert {p.relative_to(out).as_posix(): (p.stat().st_mtime_ns, p.stat().st_size) for p in out.rglob("*") if p.is_file()} == before


def corrupt_manifest(out):
    (out / "manifest.json").write_text("{not json", encoding="utf-8")


def incomplete_manifest(out):
    (out / "manifest.json").write_text('{"manifest_version": 1}', encoding="utf-8")


def database_missing(out):
    (out / "db" / "codegraph.sqlite").unlink()


def database_garbage(out):
    (out / "db" / "codegraph.sqlite").write_bytes(b"this is not a database" * 100)


def database_from_another_build(out):                         # a database and a manifest that do not belong together
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    m["db"]["content_hash"] = "0" * 64
    (out / "manifest.json").write_text(json.dumps(m), encoding="utf-8")


def manifest_outside(out):
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    m["db"]["path"] = "../elsewhere.sqlite"
    (out / "manifest.json").write_text(json.dumps(m), encoding="utf-8")


@pytest.mark.parametrize("damage, message", [(corrupt_manifest, "not readable JSON"), (incomplete_manifest, "not a manifest written by legacy-graph"),
                                             (database_missing, "that file is missing"), (database_garbage, "cannot be read as a legacy-graph database"),
                                             (database_from_another_build, "do not belong together"), (manifest_outside, "outside the output directory")])
def test_status_exits_2_when_the_output_is_corrupt(world, tmp_path, capsys, damage, message):
    out = tmp_path / "out"
    rebuild(write_config(world, out, tmp_path))
    damage(out)
    assert cli.main(["status", "--out", str(out)]) == 2
    assert message in capsys.readouterr().err
    assert cli.main(["status", "--out", str(out), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_status_exits_2_when_nothing_was_built_there(tmp_path, capsys):
    assert cli.main(["status", "--out", str(tmp_path / "nothing")]) == 2 and "no output directory" in capsys.readouterr().err
    (tmp_path / "empty").mkdir()
    assert cli.main(["status", "--out", str(tmp_path / "empty")]) == 2 and "no manifest.json" in capsys.readouterr().err


def test_status_through_the_real_command_exits_2_for_a_missing_output(tmp_path):
    p = subprocess.run([sys.executable, "-m", "legacy_graph", "status", "--out", str(tmp_path / "nope")], capture_output=True, text=True, timeout=60)
    assert p.returncode == 2 and p.stdout == "" and "status:" in p.stderr
