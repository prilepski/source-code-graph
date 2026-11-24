"""The tsql adapter on a real, license-gated corpus (WideWorldImporters SSDT projects, MIT).

There is no SQL Server here, so accuracy is not measured against an oracle. What is measured instead (design doc, Phase 3):
  * closed-world resolution: the corpus is a complete project, so every reference should resolve to an object it defines
  * SSDT folder structure as an independent label: a file under `Tables/` should define a table, and so on
  * an independent regex count of foreign keys against the structural parse
  * metamorphic invariance on real files (formatting, comments, case, batch order must not change the result)
The adjudicated gold set (tests/tsql-eval/gold) measures precision and recall with confidence intervals.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

import fetch
import tsql_meta
from legacy_graph.adapters.tsql import adapter, fluff
from legacy_graph.adapters.tsql.lexer import tokenize
from legacy_graph.jsonl import read_jsonl

WWI_ROOT = "samples/databases/wide-world-importers"      # the corpus tree is shared with other technologies of the same repository
FOLDER_LABEL = {"Tables": "Table", "Views": "View", "Stored Procedures": "StoredProcedure", "Functions": "Function"}
KNOWN_UNRESOLVED = {("sql_object_not_found", "Application.Configuration_ApplyPartitionedColumnstoreIndexing")}   # called, never defined upstream


@pytest.fixture(scope="module")
def wwi(tmp_path_factory):
    c = fetch.fetch_technology("tsql_ssdt")
    out = tmp_path_factory.mktemp("wwi")
    stats = adapter.run("wwi", c.path / WWI_ROOT, out, parser="off", workers=4)
    load = lambda n: [r for _, r in read_jsonl(out / f"{n}.jsonl")]
    return {"corpus": c, "stats": stats, "nodes": load("nodes"), "edges": load("edges"), "unresolved": load("unresolved"), "errors": load("errors"),
            "out": out}


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_closed_world_every_reference_resolves_except_a_known_upstream_gap(tech, wwi, corpus_verdict):
    got = {(r["kind"], r["text"]) for r in wwi["unresolved"]}
    assert got == KNOWN_UNRESOLVED, got
    r = wwi["stats"]["references"]
    meaningful = r["total"] - r["system"] - r["alias_or_cte"] - r["sequence"]
    assert r["resolved"] / meaningful >= 0.995          # one site in 829 (sites are deduplicated per statement batch)
    assert r["system"] > 100 and r["alias_or_cte"] > 10                       # the allowlist and alias handling are doing work


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_definition_kind_agrees_with_the_ssdt_folder(tech, wwi, corpus_verdict):
    by_file: dict[str, list[str]] = {}
    for n in wwi["nodes"]:
        if n["label"] in FOLDER_LABEL.values() and n.get("file"):
            by_file.setdefault(n["file"], []).append(n["label"])
    agree, disagree = 0, []
    for f, labels in by_file.items():
        for folder, label in FOLDER_LABEL.items():
            if f"/{folder}/" in f:
                if labels == [label]:
                    agree += 1
                else:
                    disagree.append((f.rsplit("/", 1)[-1], labels))
    assert agree >= 270 and agree / (agree + len(disagree)) >= 0.99
    # upstream quirk, checked by hand: a PROCEDURE lives in the Functions folder
    assert disagree == [("GetBogativePhoneNumber.sql", ["StoredProcedure"])]


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_every_project_member_that_defines_an_object_yields_a_node(tech, wwi, corpus_verdict):
    c = wwi["corpus"]
    rel = lambda p: p[len(WWI_ROOT) + 1:]
    ddl = re.compile(r"^\s*CREATE\s+(?:OR\s+ALTER\s+)?(TABLE|VIEW|PROC(?:EDURE)?|FUNCTION|TRIGGER)\b", re.I | re.M)
    files_with_nodes = {n["file"] for n in wwi["nodes"] if n["label"] in ("Table", "View", "StoredProcedure", "Function", "Trigger")}
    missing = []
    for p in c.files:
        if not p.lower().endswith(".sql"):
            continue
        text = (c.path / p).read_bytes().decode("utf-8-sig", "replace")
        if len(text) > 200_000:
            continue
        stripped = re.sub(r"--[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
        m = [x for x in ddl.findall(stripped)]
        if m and f"wwi/{rel(p)}" not in files_with_nodes:
            missing.append(p)
    assert missing == []


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_foreign_keys_match_an_independent_regex_count_in_every_file(tech, wwi, corpus_verdict):
    """The structural parse and a regex over comment-stripped text must find exactly the same number of FOREIGN KEY clauses in
    every file, and the table-level edges must be exactly the distinct (child, parent) pairs."""
    from legacy_graph.adapters.tsql.preprocess import split_script
    from legacy_graph.adapters.tsql.scanner import scan_script
    c = wwi["corpus"]
    rx = re.compile(r"\bFOREIGN\s+KEY\b", re.I)
    total, pairs, differing = 0, set(), []
    for p in c.files:
        if not p.lower().endswith(".sql"):
            continue
        raw = (c.path / p).read_bytes().decode("utf-8-sig", "replace")
        if len(raw) > 200_000:
            continue
        expected = len(rx.findall(re.sub(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'", " ", raw, flags=re.S)))
        f = scan_script(p, raw, split_script(raw), {})
        found = sum(len(d.foreign_keys) for d in f.definitions) + len(f.alter_foreign_keys)
        total += found
        if found != expected:
            differing.append((p, expected, found))
        pairs |= {(d.parts[-1].casefold(), fk.ref[-1].casefold()) for d in f.definitions for fk in d.foreign_keys}
        pairs |= {(t[-1].casefold(), fk.ref[-1].casefold()) for t, fk in f.alter_foreign_keys}
    assert differing == [] and total == 134
    fk_edges = [e for e in wwi["edges"] if e["rel"] == "FOREIGN_KEY_TO" and e["from"].startswith("sqltable:")]
    assert len(fk_edges) == len(pairs) == 105


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_includes_dynamic_sql_and_project_assignment_are_reported(tech, wwi, corpus_verdict):
    s = wwi["stats"]
    assert s["includes"].get("unresolved", 0) == 0 and s["includes"]["resolved"] >= 30
    assert s["dynamic_sql"]["sites"] >= 100 and s["files_without_database"] == 0 and s["sqlprojects"] == 2
    assert {n["id"] for n in wwi["nodes"] if n["label"] == "Database"} == {"sqldb:wideworldimporters", "sqldb:wideworldimportersdw"}


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_structure_counts_are_stable(tech, wwi, corpus_verdict):
    """Pinned commit: a change here means the scanner's structural parse changed."""
    d = wwi["stats"]["definitions"]
    assert (d["table"], d["view"], d["proc"], d["func"]) == (84, 26, 157, 12)
    labels = Counter(n["label"] for n in wwi["nodes"])
    assert labels["Column"] >= 1000 and labels["Table"] == 84
    nulls = [n for n in wwi["nodes"] if n["label"] == "Column" and "data_type" not in n["props"] and not n["props"].get("computed")]
    assert nulls == []                                                            # every non-computed column has a type


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
def test_real_files_are_invariant_under_reformatting(tech, wwi, corpus_verdict):
    c = wwi["corpus"]
    sql = sorted((p for p in c.files if p.lower().endswith(".sql") and (c.path / p).stat().st_size < 120_000), key=lambda p: (hash(p) % 997, p))
    chosen = sql[:40]
    bad = {}
    for p in chosen:
        text = (c.path / p).read_bytes().decode("utf-8-sig", "replace")
        diff = tsql_meta.check(text)
        if diff:
            bad[p] = diff
    assert bad == {}


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_ssdt"])
@pytest.mark.skipif(not fluff.available(), reason="sqlfluff (extra tsql-parser) is not installed")
def test_with_sqlfluff_most_files_parse_and_most_references_are_confirmed(tech, tmp_path_factory, corpus_verdict):
    c = fetch.fetch_technology(tech)
    out = tmp_path_factory.mktemp("wwi-fluff")
    s = adapter.run("wwi", c.path / WWI_ROOT, out, parser="auto", workers=4)
    assert s["parser"]["used"]
    parse = s["files_by_parse"]
    assert parse["ok"] / s["files"] >= 0.85 and parse.get("degraded", 0) <= 0.08 * s["files"]      # Phase 0 measured 365/392 clean
    assert parse["skipped_size"] == 17                                                             # the data-seeding scripts above the cap
    by = s["edges_by_evidence"]
    parser_edges = sum(v for k, v in by.items() if k.split("/")[0] in ("READS", "WRITES", "EXECUTES") and k.endswith("/parser"))
    regex_edges = sum(v for k, v in by.items() if k.split("/")[0] in ("READS", "WRITES", "EXECUTES") and k.endswith("/regex"))
    assert parser_edges / (parser_edges + regex_edges) >= 0.7
    assert s["references"]["unresolved"] == {"sql_object_not_found": 1}


# =====================================================================================================================
# Held-out and stress corpora: SQL the scanner was never tuned on (found three real defects when first run; see git history)
# =====================================================================================================================
HELDOUT_PROJECTS = {
    "samples/applications/iot-smart-grid/Db": {},
    "samples/features/in-memory-database/in-memory-oltp/ticket-reservations": {},
    "samples/databases/futon-manufacturing": {},
    "samples/demos/belgrade-product-catalog-demo": {},
    "samples/demos/SQLDW": {},
}
# the graph samples query tables of WideWorldImporters and AdventureWorks, which live in other databases
EXTERNAL_SCHEMAS = {"application", "purchasing", "sales", "warehouse", "production"}


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_heldout"])
@pytest.mark.parametrize("sub", sorted(HELDOUT_PROJECTS) + ["samples/features/sql-graph"])
def test_heldout_projects_resolve_every_reference_they_can(tech, sub, corpus_verdict, tmp_path):
    c = fetch.fetch_technology(tech)
    root = c.path / sub
    assert root.is_dir()
    s = adapter.run("held", root, tmp_path, parser="off", workers=1)
    unresolved = [json.loads(l) for l in (tmp_path / "unresolved.jsonl").read_text(encoding="utf-8").splitlines()]
    assert s["files"] >= 5 and s["nodes"] > 0 and s["unreadable_files"] == 0
    if sub.endswith("sql-graph"):
        assert unresolved and all(u["text"].split(".")[0].casefold() in EXTERNAL_SCHEMAS for u in unresolved), unresolved[:3]
    else:
        assert unresolved == [], unresolved[:5]
    r = s["references"]
    if not sub.endswith("sql-graph"):                               # sql-graph references other databases by design
        assert r["resolved"] >= 0.8 * (r["total"] - r["system"] - r["alias_or_cte"] - r["sequence"])
    else:
        assert r["resolved"] >= 50


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_heldout"])
def test_heldout_security_and_backup_statements_do_not_become_references(tech, corpus_verdict, tmp_path):
    """`CREATE USER x FROM LOGIN y` was read as a table named LOGIN before this corpus existed."""
    c = fetch.fetch_technology(tech)
    s = adapter.run("held", c.path / "samples/demos/belgrade-product-catalog-demo", tmp_path, parser="off", workers=1)
    texts = {json.loads(l)["text"] for l in (tmp_path / "unresolved.jsonl").read_text(encoding="utf-8").splitlines()}
    assert "LOGIN" not in texts and not texts


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_dynamic_sql"])
def test_dynamic_sql_stress_corpus_scanner_only(tech, corpus_verdict, tmp_path):
    import time
    c = fetch.fetch_technology(tech)
    t = time.perf_counter()
    s = adapter.run("ola", c.path, tmp_path, parser="off", workers=1)
    took = time.perf_counter() - t
    assert s["files"] == 9 and s["bytes"] > 1_400_000
    assert s["dynamic_sql"]["sites"] >= 90 and s["dynamic_sql"]["objects"] >= 5          # counted even though the targets cannot be known
    assert s["definitions"]["proc"] >= 5 and s["references"]["unresolved"] == {}
    assert s["bytes"] / 1024 / 1024 / took >= 0.3, f"{took:.1f}s"                       # generous floor: 0.3 MB/s on a slow CI machine
    dup = [json.loads(l) for l in (tmp_path / "errors.jsonl").read_text(encoding="utf-8").splitlines()]
    assert dup and all("already defined" in e["message"] for e in dup)                  # the same procedures ship in several scripts


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_dynamic_sql"])
@pytest.mark.skipif(not fluff.available(), reason="sqlfluff (extra tsql-parser) is not installed")
def test_dynamic_sql_stress_corpus_with_sqlfluff_never_crashes(tech, corpus_verdict, tmp_path):
    c = fetch.fetch_technology(tech)
    s = adapter.run("ola", c.path, tmp_path, parser="auto", workers=1, cap_kb=200)
    assert sum(s["files_by_parse"].values()) == 9 and s["files_by_parse"]["skipped_size"] == 3       # the three scripts above 200 KB
    assert s["nodes"] > 0 and s["fallback_rate"] > 0


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["tsql_dynamic_sql"])
def test_stress_files_are_invariant_under_reformatting(tech, corpus_verdict):
    c = fetch.fetch_technology(tech)
    for p in c.files:
        text = (c.path / p).read_bytes().decode("utf-8-sig", "replace")
        if 1000 < len(text) < 320_000:
            assert tsql_meta.check(text) == [], p
