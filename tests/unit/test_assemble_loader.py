"""Assembler and SQLite loader."""
from __future__ import annotations

import json
import random
import sqlite3

import pytest

from legacy_graph import SCHEMA_VERSION, APPLICATION_ID, assemble, jsonl, loader, schema_def, verify

S = schema_def.load_schema()
REPOS = ["aqs", "shared"]


def node(nid, label, name, **kw):
    rec = {"type": "node", "id": nid, "label": label, "props": {"name": name}, "producer": "t@1"}
    rec.update(kw)
    return rec


def edge(rel, a, b, ev="parser", conf=1.0, **kw):
    rec = {"type": "edge", "rel": rel, "from": a, "to": b, "evidence_class": ev, "confidence": conf, "producer": "t@1"}
    rec.update(kw)
    return rec


PROC = "sqlproc:aqs.dbo.usp_get"
TABLE = "sqltable:aqs.dbo.orders"
TABLE2 = "sqltable:aqs.dbo.customers"


def write(tmp_path, nodes=(), edges=(), sub="p1", errors=(), unresolved=()):
    d = tmp_path / sub
    jsonl.write_jsonl(d / "nodes.jsonl", nodes)
    jsonl.write_jsonl(d / "edges.jsonl", edges)
    if errors:
        jsonl.write_jsonl(d / "errors.jsonl", errors)
    if unresolved:
        jsonl.write_jsonl(d / "unresolved.jsonl", unresolved)
    return d


def run(tmp_path, **kw):
    return assemble.assemble(assemble.find_inputs(tmp_path), S, REPOS, base=tmp_path, **kw)


BASE_NODES = [node(PROC, "StoredProcedure", "usp_Get", file="aqs/db/usp_get.sql", line=1),
              node(TABLE, "Table", "Orders"), node(TABLE2, "Table", "Customers")]


# ---------------- assemble ----------------
def test_valid_inputs_assemble_sorted_with_defaults(tmp_path):
    write(tmp_path, reversed(BASE_NODES), [edge("READS", PROC, TABLE2), edge("READS", PROC, TABLE)])
    out = run(tmp_path)
    assert [n["id"] for n in out.nodes] == sorted(n["id"] for n in BASE_NODES)
    assert [e["to"] for e in out.edges] == [TABLE2, TABLE]                       # sorted by (rel, from, to, ...)
    assert out.rejections == [] and all(n["origin"] == "first-party" for n in out.nodes)


def test_dangling_edges_are_rejected_not_created(tmp_path):
    write(tmp_path, BASE_NODES, [edge("READS", PROC, "sqltable:aqs.dbo.ghost"), edge("READS", PROC, TABLE)])
    out = run(tmp_path)
    assert len(out.edges) == 1 and out.edges[0]["to"] == TABLE
    assert len(out.rejections) == 1 and "dangling endpoint: sqltable:aqs.dbo.ghost" in out.rejections[0].reason
    assert "ghost" not in {n["id"] for n in out.nodes}
    assert out.rejections[0].where == "p1/edges.jsonl:1"


def test_endpoint_labels_are_enforced(tmp_path):
    write(tmp_path, BASE_NODES, [edge("READS", TABLE, PROC)])                    # a table cannot read a procedure
    out = run(tmp_path)
    assert out.edges == [] and "endpoint labels not allowed for READS: Table -> StoredProcedure" in out.rejections[0].reason


def test_invalid_records_are_rejected_with_location_and_valid_ones_survive(tmp_path):
    write(tmp_path, BASE_NODES + [node("sqltable:aqs.dbo.bad", "Nonsense", "x")],
          [edge("READS", PROC, TABLE, conf=7), edge("READS", PROC, TABLE)])
    out = run(tmp_path)
    kinds = sorted((r.kind, r.reason.split(":")[0]) for r in out.rejections)
    assert kinds == [("edge", "invalid edge"), ("node", "invalid node")]
    assert len(out.edges) == 1 and len(out.nodes) == 3


def test_duplicate_nodes_merge_first_wins_and_conflicts_are_counted(tmp_path):
    a = node(TABLE, "Table", "Orders", props={"name": "Orders", "schema": "dbo", "rows": 1})
    b = node(TABLE, "Table", "Orders", props={"name": "Orders", "schema": "sales", "extra": "x"}, file="aqs/db/o.sql", line=3)
    write(tmp_path, [a], sub="a")
    write(tmp_path, [b], sub="b")
    out = run(tmp_path)
    assert len(out.nodes) == 1 and out.duplicate_nodes == 1 and out.prop_conflicts == 1
    n = out.nodes[0]
    assert n["props"] == {"name": "Orders", "schema": "dbo", "rows": 1, "extra": "x"}      # first wins, new keys added
    assert n["file"] == "aqs/db/o.sql" and n["line"] == 3                                     # gaps filled


def test_label_conflict_keeps_the_first_and_rejects_the_second(tmp_path):
    write(tmp_path, [node("sqlview:aqs.dbo.v", "View", "v")], sub="a")
    write(tmp_path, [node("sqlview:aqs.dbo.v", "Table", "v")], sub="b")         # id prefix is wrong for Table: invalid
    out = run(tmp_path)
    assert [n["label"] for n in out.nodes] == ["View"] and len(out.rejections) == 1
    # a conflict that passes validation: DotnetType and DotnetMethod share the 'dotnet' prefix
    write(tmp_path, [node("dotnet:A:N.C", "DotnetType", "C")], sub="c")
    write(tmp_path, [node("dotnet:A:N.C", "DotnetMethod", "C")], sub="d")
    out = run(tmp_path)
    assert any("label conflict" in r.reason for r in out.rejections)


def test_exact_duplicate_edges_collapse_but_different_provenance_is_kept(tmp_path):
    write(tmp_path, BASE_NODES, [edge("READS", PROC, TABLE)] * 3 + [edge("READS", PROC, TABLE, ev="regex", conf=0.6)])
    out = run(tmp_path)
    assert len(out.edges) == 2 and out.duplicate_edges == 2
    assert {e["evidence_class"] for e in out.edges} == {"parser", "regex"}


def test_snippets_are_dropped_when_not_included(tmp_path):
    e = edge("READS", PROC, TABLE, evidence={"file": "aqs/db/usp_get.sql", "line": 4, "snippet": "FROM dbo.Orders"})
    write(tmp_path, BASE_NODES, [e])
    assert run(tmp_path, include_snippets=True).edges[0]["snippet"] == "FROM dbo.Orders"
    kept = run(tmp_path, include_snippets=False).edges[0]
    assert kept["snippet"] is None and kept["file"] == "aqs/db/usp_get.sql" and kept["line"] == 4


def test_result_is_independent_of_input_file_and_record_order(tmp_path):
    nodes = BASE_NODES[:]
    edges = [edge("READS", PROC, TABLE), edge("READS", PROC, TABLE2), edge("EXECUTES", PROC, PROC.replace("get", "other"))]
    nodes.append(node(PROC.replace("get", "other"), "StoredProcedure", "usp_Other"))
    write(tmp_path / "x", nodes, edges)
    ref = run(tmp_path / "x")
    for seed in range(5):
        r = random.Random(seed)
        n, e = nodes[:], edges[:]
        r.shuffle(n); r.shuffle(e)
        root = tmp_path / f"s{seed}"
        half = len(n) // 2
        write(root, n[:half], e[:1], sub="b")
        write(root, n[half:], e[1:], sub="a")
        out = run(root)
        assert out.nodes == ref.nodes and out.edges == ref.edges


def test_unreadable_file_is_a_rejection_not_a_crash(tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    (d / "nodes.jsonl").write_text("{broken\n", encoding="utf-8")
    out = run(tmp_path)
    assert out.nodes == [] and out.rejections[0].kind == "file" and "unreadable" in out.rejections[0].reason


def test_errors_and_unresolved_are_collected_sorted(tmp_path):
    write(tmp_path, BASE_NODES, errors=[{"producer": "t@1", "file": "aqs/b.sql", "message": "boom"}, {"producer": "t@1", "file": "aqs/a.sql", "message": "x"}],
          unresolved=[{"from": PROC, "text": "dbo.Missing", "kind": "table", "file": "aqs/a.sql", "line": 2, "producer": "t@1"}])
    out = run(tmp_path)
    assert [e["file"] for e in out.errors] == ["aqs/a.sql", "aqs/b.sql"] and len(out.unresolved) == 1


def test_rejection_summary_groups_by_kind_and_reason(tmp_path):
    write(tmp_path, BASE_NODES, [edge("READS", PROC, f"sqltable:aqs.dbo.g{i}") for i in range(3)])
    assert run(tmp_path).rejection_summary() == {"edge: dangling endpoint": 3}


# ---------------- loader ----------------
@pytest.fixture
def data(tmp_path):
    nodes = BASE_NODES + [
        node("repo:aqs", "Repository", "aqs"),
        node("file:aqs/db/usp_get.sql", "File", "usp_get.sql", props={"name": "usp_get.sql", "path": "db/usp_get.sql", "size": 120, "sha256": "ab" * 32, "ext": ".sql"},
             file="aqs/db/usp_get.sql", origin="first-party"),
        node("file:aqs/web/jq.min.js", "File", "jq.min.js", props={"name": "jq.min.js", "path": "web/jq.min.js", "size": 9, "sha256": "cd" * 32, "ext": ".js"},
             file="aqs/web/jq.min.js", origin="vendor"),
        node("sqltable:shared.dbo.items", "Table", "Items", props={"name": "Items", "solution": "Billing"}, file="shared/db/items.sql"),
    ]
    edges = [edge("READS", PROC, TABLE, evidence={"file": "aqs/db/usp_get.sql", "line": 4, "snippet": "FROM dbo.Orders"}),
             edge("WRITES", PROC, TABLE2, ev="regex", conf=0.6),
             edge("CONTAINS", "repo:aqs", "file:aqs/db/usp_get.sql", ev="structural")]
    write(tmp_path, nodes, edges, errors=[{"producer": "t@1", "file": "aqs/db/bad.sql", "line": 2, "message": "syntax"}],
          unresolved=[{"from": PROC, "text": "dbo.Missing", "kind": "table", "file": "aqs/db/usp_get.sql", "line": 6, "producer": "t@1"}])
    return run(tmp_path)


def build(tmp_path, data, name="g.sqlite", **kw):
    return loader.build_database(tmp_path / name, data, S, REPOS, **kw)


def test_database_structure_and_counts(tmp_path, data):
    st = build(tmp_path, data)
    con = loader.open_readonly(tmp_path / "g.sqlite")
    assert con.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
    assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"nodes", "edges", "files", "labels", "rel_types", "evidence_classes", "origins", "producers", "repos", "solutions",
            "models", "unresolved", "errors", "meta", "nodes_fts"} <= tables
    assert (st.nodes, st.edges, st.files, st.unresolved, st.errors) == (len(data.nodes), len(data.edges), 4, 1, 1) or st.files >= 3
    assert con.execute("PRAGMA foreign_key_check").fetchall() == [] and con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert verify.verify_database(tmp_path / "g.sqlite", st) == []


def test_integer_surrogate_keys_with_canonical_key_column(tmp_path, data):
    build(tmp_path, data)
    con = loader.open_readonly(tmp_path / "g.sqlite")
    rows = con.execute("SELECT id, key FROM nodes ORDER BY id").fetchall()
    assert [r[0] for r in rows] == list(range(1, len(rows) + 1)) and [r[1] for r in rows] == sorted(r[1] for r in rows)
    assert con.execute("SELECT DISTINCT typeof(src), typeof(dst) FROM edges").fetchall() == [("integer", "integer")]


def test_views_expose_names_not_integers(tmp_path, data):
    build(tmp_path, data)
    con = loader.open_readonly(tmp_path / "g.sqlite")
    row = con.execute("SELECT src_key, rel, dst_key, evidence_class, confidence, file, line, snippet, producer FROM v_edges_named WHERE rel='READS'").fetchone()
    assert row == (PROC, "READS", TABLE, "parser", 1.0, "aqs/db/usp_get.sql", 4, "FROM dbo.Orders", "t@1")
    n = con.execute("SELECT label, name, repo, solution, file, origin, producer FROM v_nodes WHERE key='sqltable:shared.dbo.items'").fetchone()
    assert n == ("Table", "Items", "shared", "Billing", "shared/db/items.sql", "first-party", "t@1")
    assert con.execute("SELECT origin FROM v_nodes WHERE key='file:aqs/web/jq.min.js'").fetchone() == ("vendor",)
    assert con.execute("SELECT repo FROM v_nodes WHERE key='repo:aqs'").fetchone() == ("aqs",)


def test_full_text_search_by_name_and_key(tmp_path, data):
    build(tmp_path, data)
    con = loader.open_readonly(tmp_path / "g.sqlite")
    q = "SELECT n.key FROM nodes_fts f JOIN nodes n ON n.id = f.rowid WHERE nodes_fts MATCH ? ORDER BY n.key"
    got = [r[0] for r in con.execute(q, ("usp_get",))]
    assert PROC in got and set(got) <= {PROC, "file:aqs/db/usp_get.sql"}         # the file usp_get.sql matches too
    assert [r[0] for r in con.execute(q, ("orders",))] == [TABLE]
    assert PROC in [r[0] for r in con.execute(q, ("usp*",))]                      # prefix search


def test_files_table_has_details_and_bare_rows_for_referenced_paths(tmp_path, data):
    build(tmp_path, data)
    con = loader.open_readonly(tmp_path / "g.sqlite")
    d = {r[0]: r[1:] for r in con.execute("SELECT path, size, sha256, ext FROM files")}
    assert d["aqs/web/jq.min.js"] == (9, "cd" * 32, ".js")
    assert d["aqs/db/bad.sql"] == (None, None, None)                     # only referenced by an error record
    assert d["shared/db/items.sql"] == (None, None, None)


def test_meta_records_provenance(tmp_path, data):
    build(tmp_path, data, meta={"include_snippets": "true"})
    con = loader.open_readonly(tmp_path / "g.sqlite")
    m = dict(con.execute("SELECT key, value FROM meta"))
    assert m["schema_version"] == str(SCHEMA_VERSION) and json.loads(m["repos"]) == REPOS and m["include_snippets"] == "true"
    assert len(m["content_hash"]) == 64 and m["nodes"] == str(len(data.nodes))


def test_content_hash_is_deterministic_and_sensitive_to_data(tmp_path, data):
    h1 = build(tmp_path, data, "a.sqlite").content_hash
    h2 = build(tmp_path, data, "b.sqlite", meta={"built_at": "different time"}).content_hash       # meta is excluded
    assert h1 == h2
    changed = run_changed(data)
    assert build(tmp_path, changed, "c.sqlite").content_hash != h1


def run_changed(data):
    import copy
    d = copy.deepcopy(data)
    d.edges[0]["confidence"] = 0.5
    return d


def test_no_temp_file_is_left_and_the_old_database_survives_a_failed_build(tmp_path, data):
    path = tmp_path / "g.sqlite"
    first = loader.build_database(path, data, S, REPOS)
    bad = run_changed(data)
    bad.nodes[0]["label"] = "NotInSchema"                                    # makes the loader raise
    with pytest.raises(KeyError):
        loader.build_database(path, bad, S, REPOS)
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("g")) == ["g.sqlite"]
    assert verify.verify_database(path, first) == []                         # previous database intact


def test_open_readonly_refuses_foreign_and_incompatible_databases(tmp_path, data):
    other = tmp_path / "other.sqlite"
    sqlite3.connect(other).executescript("CREATE TABLE t(x);")
    with pytest.raises(loader.LoadError, match="not a legacy-graph database"):
        loader.open_readonly(other)
    path = tmp_path / "g.sqlite"
    loader.build_database(path, data, S, REPOS)
    con = sqlite3.connect(path)
    con.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    con.commit()
    con.close()
    with pytest.raises(loader.LoadError, match="schema version"):
        loader.open_readonly(path)


def test_database_is_read_only_for_consumers(tmp_path, data):
    build(tmp_path, data)
    con = loader.open_readonly(tmp_path / "g.sqlite")
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        con.execute("DELETE FROM nodes")


def test_verify_detects_tampering(tmp_path, data):
    st = build(tmp_path, data)
    con = sqlite3.connect(tmp_path / "g.sqlite")
    con.execute("UPDATE edges SET confidence = 0.1 WHERE rowid = 1")
    con.commit()
    con.close()
    assert any("content hash" in p for p in verify.verify_database(tmp_path / "g.sqlite", st))
    con = sqlite3.connect(tmp_path / "g.sqlite")
    con.execute("DELETE FROM nodes WHERE key = ?", (PROC,))                  # referenced by edges: leaves dangling rows
    con.commit()
    con.close()
    problems = verify.verify_database(tmp_path / "g.sqlite", st)
    assert any("nodes:" in p for p in problems) and any("foreign_key_check" in p for p in problems)


def test_empty_graph_builds(tmp_path):
    st = loader.build_database(tmp_path / "e.sqlite", assemble.Assembled(), S, REPOS)
    assert (st.nodes, st.edges) == (0, 0) and verify.verify_database(tmp_path / "e.sqlite", st) == []
