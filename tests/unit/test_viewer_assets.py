"""theme.json (generated from schema/), copying the frontend into output.dir/viewer/, mcp/mcp.json, and `--require-version`."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import replace

import pytest

from legacy_graph import __version__, cli, output
from legacy_graph.schema_def import RelType, load_schema
from legacy_graph.viewer import install_viewer, write_mcp_config
from legacy_graph.viewer.assets import bundle_files, web_root
from legacy_graph.viewer.mcpconfig import mcp_config
from legacy_graph.viewer.theme import build_theme


def make_out(tmp_path, name="out"):
    return output.prepare(tmp_path / name).root


# ------------------------------------------------------------------------------------------------------ theme
def test_theme_styles_every_label_and_relationship_of_the_schema():
    sch, th = load_schema(), build_theme()
    assert set(th["nodes"]) == set(sch.labels) and set(th["edges"]) == set(sch.rels)
    for label, s in th["nodes"].items():
        assert re.fullmatch(r"#[0-9a-f]{6}", s["color"]) and s["shape"] and s["technology"], label
        assert s["technology"] != "Other", f"{label} (prefix {s['prefix']}) has no technology: add its prefix in viewer/theme.py"
    for rel, s in th["edges"].items():
        assert re.fullmatch(r"#[0-9a-f]{6}", s["color"]) and s["style"] in ("solid", "dashed"), rel
        assert s["category"] != "other", f"{rel} has no category: add it in viewer/theme.py"
    assert th["edges"]["LIKELY_CALLS"]["style"] == "dashed" and th["edges"]["CALLS"]["style"] == "solid"
    assert th["schema_version"] == 1 and set(th["technologies"]) >= {s["technology"] for s in th["nodes"].values()}


def test_theme_follows_the_schema_not_a_fixed_label_list():
    sch = load_schema()
    labels = dict(sch.labels)
    labels["Brand New"] = {"prefix": "brandnew", "description": "added later"}
    rels = dict(sch.rels)
    rels["BRAND_NEW_EDGE"] = RelType("BRAND_NEW_EDGE", frozenset(["Table"]), frozenset(["Table"]))
    th = build_theme(replace(sch, labels=labels, rels=rels))
    assert "Brand New" in th["nodes"] and th["nodes"]["Brand New"]["technology"] == "Other" and th["nodes"]["Brand New"]["color"]
    assert th["edges"]["BRAND_NEW_EDGE"]["category"] == "other"
    assert th["fallback"]["node"]["color"] and th["fallback"]["edge"]["color"]


# ------------------------------------------------------------------------------------------------------ copying the frontend
def test_install_copies_the_bundle_and_generates_the_theme(tmp_path):
    out = make_out(tmp_path)
    written = install_viewer(out)
    assert "index.html" in written and "theme.json" in written and "vendor/cytoscape.min.js" in written
    v = out / "viewer"
    assert (v / "app.mjs").is_file() and (v / "js" / "views" / "lineage.mjs").is_file() and (v / "vendor" / "MANIFEST.json").is_file()
    assert json.loads((v / "theme.json").read_text(encoding="utf-8")) == build_theme()
    assert {p.relative_to(v).as_posix() for p in v.rglob("*") if p.is_file()} == set(bundle_files())


def test_install_writes_only_changed_files_and_removes_stale_ones(tmp_path):
    out = make_out(tmp_path)
    install_viewer(out)
    assert install_viewer(out) == []                                         # nothing changed, nothing written
    (out / "viewer" / "app.mjs").write_text("// old", encoding="utf-8")
    (out / "viewer" / "old-bundle.js").write_text("// from an older version", encoding="utf-8")
    (out / "viewer" / "js" / "gone").mkdir()
    (out / "viewer" / "js" / "gone" / "x.mjs").write_text("//", encoding="utf-8")
    written = install_viewer(out)
    assert "app.mjs" in written and "-old-bundle.js" in written
    assert not (out / "viewer" / "old-bundle.js").exists() and not (out / "viewer" / "js" / "gone").exists()
    assert (out / "viewer" / "app.mjs").read_bytes() == (web_root() / "app.mjs").read_bytes()


def test_install_refuses_a_directory_this_tool_did_not_create(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(output.OutputError, match="marker"):
        install_viewer(plain)
    with pytest.raises(output.OutputError, match="marker"):
        write_mcp_config(plain)
    assert list(plain.iterdir()) == []                                          # nothing was written


def test_install_writes_nothing_outside_the_output_directory(tmp_path):
    parent = tmp_path / "parent"
    out = make_out(parent)
    before = {p for p in tmp_path.rglob("*")}
    install_viewer(out)
    write_mcp_config(out)
    new = {p for p in tmp_path.rglob("*")} - before
    assert new and all(out in p.parents for p in new), [str(p) for p in new if out not in p.parents]


# ------------------------------------------------------------------------------------------------------ mcp.json
def test_mcp_json_is_the_standard_shape_pins_the_version_and_holds_no_secret(tmp_path):
    out = make_out(tmp_path)
    path = write_mcp_config(out)
    assert path == out / "mcp" / "mcp.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert list(cfg) == ["mcpServers"]
    srv = cfg["mcpServers"]["legacy-graph"]
    assert srv["command"] == "legacy-graph"
    assert srv["args"] == ["mcp", "--out", str(out.resolve()), "--require-version", __version__]
    assert set(srv) == {"command", "args"}                                      # no env block: the server needs no secret
    assert cfg == mcp_config(out)


def test_require_version_refuses_another_version(capsys):
    rc = cli.main(["mcp", "--out", "does-not-matter", "--require-version", "99.0.0"])
    assert rc == cli.EXIT_CONFIG and "version 99.0.0 was required" in capsys.readouterr().err


def test_the_generated_config_runs_the_real_command(tmp_path):
    """Use the file as a client would: command and args from mcp.json, but with this interpreter. A graph is needed, so a hand-built one is wrapped as an output dir."""
    import qgraph as g
    db = g.build_db(tmp_path, sub="mcpcfg")
    out = db.parent.parent
    (out / output.MARKER).write_text("{}\n", encoding="utf-8")
    srv = json.loads(write_mcp_config(out).read_text(encoding="utf-8"))["mcpServers"]["legacy-graph"]
    args = [sys.executable, "-m", "legacy_graph", *srv["args"]]
    req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "graph_stats", "arguments": {}}}) + "\n"
    p = subprocess.run(args, input=req, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout.splitlines()[0])["result"]["structuredContent"]["status"] == "ok"
    bad = subprocess.run([*args[:-1], "9.9.9"], input=req, capture_output=True, text=True, timeout=60)
    assert bad.returncode == cli.EXIT_CONFIG and "9.9.9" in bad.stderr and bad.stdout == ""


def test_the_usage_note_names_every_endpoint():
    from pathlib import Path
    from legacy_graph.viewer.api import DOCUMENTS, ENDPOINTS
    text = (Path(__file__).resolve().parents[2] / "designs" / "viewer.md").read_text(encoding="utf-8")
    missing = [n for n in [*ENDPOINTS, *DOCUMENTS] if n not in text]
    assert not missing, f"designs/viewer.md does not mention {missing}"
    assert "read_sql" in text and "not exposed" in text


def test_package_data_ships_every_frontend_file():
    """pyproject's package-data globs must cover everything under viewer/web (a wheel would otherwise miss a module and the page would break)."""
    from pathlib import Path
    pyproject = (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8")
    globs = re.findall(r'"(viewer/web/[^"]+)"', pyproject)
    assert globs
    pkg = web_root().parent.parent
    covered = {p.relative_to(pkg).as_posix() for pattern in globs for p in pkg.glob(pattern)}
    on_disk = {p.relative_to(pkg).as_posix() for p in web_root().rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    assert on_disk and on_disk <= covered, sorted(on_disk - covered)
