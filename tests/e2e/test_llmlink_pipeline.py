"""Phase 9, stage 1, end to end: the real adapters and link stage build a two-repository fixture graph (tests/llm_repo.py); then extraction,
candidates, mock adjudication, loading, the review queue, bulk approval, replay on rebuild and the default-off behaviour of the query library and the
MCP tools are checked on it. No model and no network anywhere (the no-network test makes any socket fail).

SYNTHETIC fixture, AI-made labels: this shows the tooling works, not how accurate any model is.
"""
from __future__ import annotations

import json
import shutil
import socket
import sqlite3
from pathlib import Path

import pytest

import llm_repo
from legacy_graph import cli, config, orchestrator
from legacy_graph.llmlink import adjudicate as adj
from legacy_graph.llmlink import calibrate, loading, pipeline, queue
from legacy_graph.llmlink.model import PROMPT_VERSION, read_jsonl_list, ref_id
from legacy_graph.llmlink.settings import llm_dir
from legacy_graph.mcp.server import Server
from legacy_graph.query import GraphStore, QueryEngine
from legacy_graph.schema_def import load_schema

LLM = {"enabled": True, "provider": "mock", "include_snippets": True}
ACME_QUOTE = "vb6:legacy/vb/Acme.vbp:Quote"
ARCHIVE = "sqltable:crm.dbo.orders_archive"
ASP = "asp:legacy/web/reports.asp"


def rid(frm: str, kind: str, text: str) -> str:
    return ref_id(frm, kind, text)


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """The graph built once (llm disabled in the build: nothing is loaded yet)."""
    root = tmp_path_factory.mktemp("llm_base")
    repos = llm_repo.write_repos(root)
    cfg_path = llm_repo.write_config(root, repos, llm={**LLM, "enabled": False})
    res = orchestrator.run_build(config.load_config(cfg_path))
    assert res.assembled.rejections == [], [r.reason for r in res.assembled.rejections][:5]
    return root, repos


@pytest.fixture
def work(base, tmp_path):
    """A private copy of the built output directory with a config that points at it (tests mutate it freely)."""
    root, repos = base
    shutil.copytree(root / "out", tmp_path / "out")
    return Work(tmp_path, repos)


class Work:
    def __init__(self, root: Path, repos: dict, llm: dict | None = None):
        self.root, self.repos = root, repos
        self.set_llm(llm if llm is not None else LLM)

    def set_llm(self, llm: dict, snippets: bool = True) -> None:
        self.config_path = llm_repo.write_config(self.root, self.repos, llm=llm, snippets=snippets)
        self.cfg = config.load_config(self.config_path)

    @property
    def out(self) -> Path:
        return self.cfg.output.dir

    def edges(self, rel_prefix: str = "LIKELY_") -> list[dict]:
        con = sqlite3.connect(self.out / "db" / "codegraph.sqlite")
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute("SELECT * FROM v_edges_named WHERE rel LIKE ? ORDER BY src_key, dst_key, rel", (rel_prefix + "%",))]
        finally:
            con.close()

    def scalar(self, sql: str):
        con = sqlite3.connect(self.out / "db" / "codegraph.sqlite")
        try:
            return con.execute(sql).fetchone()[0]
        finally:
            con.close()                                                                         # Windows cannot replace a database that is still open

    def content_hash(self) -> str:
        return self.scalar("SELECT value FROM meta WHERE key='content_hash'")


# ------------------------------------------------------------------------------------------------------------------- extraction
def test_summaries_are_per_solution_and_cover_the_interface_categories(work):
    stats = pipeline.run_extract(work.cfg)
    s = json.loads((llm_dir(work.out) / "summaries.json").read_text(encoding="utf-8"))
    assert set(s["solutions"]) == {"shop/Shop", "shop/(no solution)", "legacy/Legacy", "legacy/(no solution)"}
    crm = s["solutions"]["legacy/Legacy"]
    assert {t["id"] for t in crm["tables"]} >= {ARCHIVE, "sqltable:crm.dbo.foreign1"}
    assert {p["id"] for p in crm["procedures"]} == {"sqlproc:crm.dbo.getusers", "sqlproc:crm.dbo.usp_recalcquote", "sqlproc:crm.dbo.usp_archiveinvoices"}
    assert {c["id"] for c in crm["com_progids"]} == {ACME_QUOTE, "vb6:legacy/vb/Acme.vbp:PriceList"}
    assert sorted(p["name"] for p in crm["projects"]) == ["Acme", "Crm"] and crm["counts"]["tables"] == len(llm_repo.CRM_TABLES)
    shop = s["solutions"]["shop/Shop"]
    assert shop["assemblies"] and shop["ibatis_ids"] == []                               # the map file is listed by no project: its statements are in "(no solution)"
    assert {i["id"] for i in s["solutions"]["shop/(no solution)"]["ibatis_ids"]} >= {"ibatis:Orders.SaveOrder", "ibatis:Orders.ArchiveOrder"}
    assert any(a["id"] == ASP for a in s["solutions"]["legacy/(no solution)"]["asp_pages"])
    assert s["links"]["solution_databases"]["legacy/Legacy"] == ["crm"]
    assert stats["references"] == 30 and stats["skipped_kind:unexpanded_variable"] == 2          # a kind that is not extracted is counted, not hidden


def test_references_have_ids_files_lines_and_the_narrow_intra_solution_kinds(work):
    pipeline.run_extract(work.cfg)
    refs = {r["id"]: r for r in read_jsonl_list(llm_dir(work.out) / "references.jsonl")}
    r = refs[rid("ibatis:Orders.ArchiveOrder", "sql_object_not_found", "dbo.OrdersArchive")]
    assert (r["file"], r["line"], r["solution"], r["family"], r["scope"]) == ("shop/src/Orders/Maps/Orders.xml", 6, "shop/(no solution)", "sql", "cross")
    late = refs[rid(ASP, "late_bound_createobject", "prog")]
    inc = refs[rid(ASP, "missing_include", "inc/dbconn.asp")]
    assert late["scope"] == inc["scope"] == "any" and late["solution"] == "legacy/(no solution)"          # section 8.3: available as references
    assert not any(r["kind"] == "unexpanded_variable" for r in refs.values())


def test_snippets_only_when_both_switches_allow_and_always_redacted(work):
    pipeline.run_extract(work.cfg)
    refs = read_jsonl_list(llm_dir(work.out) / "references.jsonl")
    assert all("snippet" in r for r in refs) and any("dbo.OrdersArchive" in (r["snippet"] or "") for r in refs)
    for llm, snippets in (({**LLM, "include_snippets": False}, True), (LLM, False)):
        work.set_llm(llm, snippets)
        st = pipeline.run_extract(work.cfg)
        assert st["snippets_allowed"] is False and st["snippets_attached"] == 0
        assert not any("snippet" in r for r in read_jsonl_list(llm_dir(work.out) / "references.jsonl"))


# ------------------------------------------------------------------------------------------------------------------- candidates
def candidates_of(work: Work) -> dict:
    pipeline.run_extract(work.cfg)
    pipeline.run_candidates(work.cfg)
    d = llm_dir(work.out)
    return {i["reference"]["text"]: i for i in read_jsonl_list(d / "candidates.jsonl")}


def test_candidates_carry_the_reason_each_was_proposed(work):
    c = candidates_of(work)
    top = c["dbo.OrdersArchive"]["candidates"][0]
    assert top["id"] == ARCHIVE and top["reasons"][0] == "normalized_name" and top["solution"] == "legacy/Legacy"
    assert c["dbo.PriceRule"]["candidates"][0]["reasons"][0].startswith("fuzzy_name:")
    assert c["dbo.RecalcQuote"]["candidates"][0]["id"] == "sqlproc:crm.dbo.usp_recalcquote"                  # type prefix ignored
    foreign = c["UnknownDb.dbo.Foreign1"]["candidates"][0]
    assert foreign["id"] == "sqltable:crm.dbo.foreign1" and foreign["reasons"][0] == "exact_name"             # the unknown database prefix is ignored, and noted
    assert any(x.startswith("qualifier_differs") for x in foreign["reasons"])
    contoso = c["Contoso.Quote"]["candidates"][0]                                   # same class, another library: proposed, flagged
    assert contoso["id"] == ACME_QUOTE and any(x.startswith("qualifier_differs") for x in contoso["reasons"])
    assert all(not x["same_solution"] for item in c.values() for x in item["candidates"] if item["reference"]["scope"] == "cross")


def test_intra_solution_kinds_may_find_a_candidate_in_their_own_solution(work):
    c = candidates_of(work)
    inc = c["inc/dbconn.asp"]["candidates"]
    assert [x["id"] for x in inc] == ["aspinc:legacy/web/inc/db_conn.asp"] and inc[0]["same_solution"] is True
    hint = c['"Acme." & kind']["candidates"]                                        # a late-bound name with a literal: the hint is the only evidence
    assert {x["id"] for x in hint} == {ACME_QUOTE, "vb6:legacy/vb/Acme.vbp:PriceList"} and hint[0]["reasons"][0].startswith("hint_literal")


def test_low_specificity_names_need_corroboration(work):
    c = candidates_of(work)
    assert "dbo.GetUser" not in c                                                    # GetUser: generic words, nothing corroborates -> not proposed
    log = {r["text"]: r for r in read_jsonl_list(llm_dir(work.out) / "no-candidates.jsonl")}
    assert log["dbo.GetUser"]["reason"] == "low_specificity_uncorroborated" and log["dbo.GetUser"]["dropped"] == ["sqlproc:crm.dbo.getusers"]
    corroborated = c["Crm.dbo.GetUser"]["candidates"][0]                             # the same name, with the database crm named: shared database
    assert corroborated["id"] == "sqlproc:crm.dbo.getusers" and corroborated["corroboration"] == ["shared_database"]


def test_every_reference_without_a_candidate_is_logged_with_a_reason(work):
    c = candidates_of(work)
    log = read_jsonl_list(llm_dir(work.out) / "no-candidates.jsonl")
    refs = read_jsonl_list(llm_dir(work.out) / "references.jsonl")
    assert len(refs) == 30 and len(log) + len({i["reference"]["id"] for i in c.values()}) == 30
    reasons = {r["text"]: r["reason"] for r in log}
    assert reasons["Persits.Upload"] == "no_name_match" and reasons["prog"] == "no_name_to_match" and reasons["dbo.PriceRuleHistory"] == "no_name_match"
    assert reasons["Shop.Orders.Order"] == "no_name_match"                                   # this fixture has no .NET types (no codegraph)


def test_the_candidate_list_is_bounded(work):
    work.set_llm({**LLM, "max_candidates": 1})
    pipeline.run_extract(work.cfg)
    pipeline.run_candidates(work.cfg)
    assert all(len(i["candidates"]) <= 1 for i in read_jsonl_list(llm_dir(work.out) / "candidates.jsonl"))


# ------------------------------------------------------------------------------------------------------------------- adjudication and cache
def test_mock_adjudication_cache_and_a_changed_model_or_prompt(work, monkeypatch):
    pipeline.run_extract(work.cfg)
    pipeline.run_candidates(work.cfg)
    mock = adj.MockAdjudicator("mock-adjudicator-1")
    first = pipeline.run_adjudicate(work.cfg, mock)
    assert first["calls"] == first["requests"] == 20 and first["cache_hits"] == 0 and first["errors"] == 0 and mock.calls == 20
    v1 = (llm_dir(work.out) / "verdicts.jsonl").read_bytes()
    mock2 = adj.MockAdjudicator("mock-adjudicator-1")
    second = pipeline.run_adjudicate(work.cfg, mock2)
    assert second["calls"] == 0 and second["cache_hits"] == 20 and mock2.calls == 0           # unchanged inputs never run again
    assert (llm_dir(work.out) / "verdicts.jsonl").read_bytes() == v1                          # and the verdict file is byte for byte the same
    other = adj.MockAdjudicator("mock-adjudicator-2")
    assert pipeline.run_adjudicate(work.cfg, other)["calls"] == 20                            # a new pinned model is a new key
    monkeypatch.setattr(adj, "PROMPT_VERSION", "xsol-link-NEXT")
    third = adj.MockAdjudicator("mock-adjudicator-1")
    assert pipeline.run_adjudicate(work.cfg, third)["calls"] == 20                            # so is a new prompt version


def test_verdict_records_carry_model_prompt_version_and_request_hash(work):
    pipeline.run_all(work.cfg)
    for v in read_jsonl_list(llm_dir(work.out) / "verdicts.jsonl"):
        assert v["model"] == "mock-adjudicator-1" and v["prompt_version"] == PROMPT_VERSION and len(v["request_hash"]) == 64
        assert v["status"] == "ok" and 0 <= v["confidence"] <= 1
    assert all(v["choice"] == "none" for v in read_jsonl_list(llm_dir(work.out) / "none-verdicts.jsonl"))


def test_provider_none_refuses_to_run(work, capsys):
    work.set_llm({"enabled": True, "provider": "none"})
    pipeline.run_extract(work.cfg)
    pipeline.run_candidates(work.cfg)
    assert cli.main(["llm", "adjudicate", "--config", str(work.config_path)]) == 1
    err = capsys.readouterr().err
    assert "no provider configured; see the decision gate in the design doc" in err
    assert not (llm_dir(work.out) / "verdicts.jsonl").exists() and not (llm_dir(work.out) / "cache").exists()


def test_a_recorded_run_replays_without_the_mock(work):
    work.set_llm({**LLM, "record": True})
    pipeline.run_extract(work.cfg)
    pipeline.run_candidates(work.cfg)
    pipeline.run_adjudicate(work.cfg)                                                          # the mock, recording
    cassette = llm_dir(work.out) / "cassettes" / "recorded.jsonl"
    recorded = read_jsonl_list(cassette)
    assert len(recorded) == 20
    want = (llm_dir(work.out) / "verdicts.jsonl").read_bytes()
    shutil.rmtree(llm_dir(work.out) / "cache")
    work.set_llm({"enabled": True, "provider": "replay", "cassette": "llm/cassettes/recorded.jsonl"})
    replay = pipeline.run_adjudicate(work.cfg)
    assert replay["calls"] == 20 and replay["errors"] == 0
    assert (llm_dir(work.out) / "verdicts.jsonl").read_bytes() == want
    cassette.write_bytes(b"".join((json.dumps(r) + "\n").encode() for r in recorded[:5]))      # a cassette that lacks responses: error records, never edges
    shutil.rmtree(llm_dir(work.out) / "cache")
    partial = pipeline.run_adjudicate(work.cfg)
    assert partial["errors"] == 15 and partial["pending_error"] == 15


# ------------------------------------------------------------------------------------------------------------------- loading
def test_apply_loads_only_verdicts_at_or_above_the_threshold_as_likely_edges_with_provenance(work):
    pipeline.run_all(work.cfg)
    rep = loading.apply_to_database(work.out, work.cfg.llm, load_schema())
    edges = work.edges()
    assert rep["edges"] == rep["edges_added"] == len(edges) == 9 and rep["queued_low_confidence"] == 10 and rep["queued_none"] == 1
    assert {e["rel"] for e in edges} == {"LIKELY_CALLS", "LIKELY_DEPENDS_ON"}
    for e in edges:
        assert (e["evidence_class"], e["model"], e["prompt_version"], e["producer"]) == ("llm", "mock-adjudicator-1", PROMPT_VERSION, "llm-linker@1")
        assert e["confidence"] >= 0.9 and e["file"] and e["line"] and e["snippet"]
    by = {(e["src_key"], e["dst_key"]): e for e in edges}
    assert by[("ibatis:Orders.ArchiveOrder", ARCHIVE)]["rel"] == "LIKELY_CALLS"
    assert by[(ASP, "aspinc:legacy/web/inc/db_conn.asp")]["rel"] == "LIKELY_DEPENDS_ON"        # includes use the generic type
    assert not any(e["dst_name"] in ("PriceList", "Thing") for e in edges)                      # the qualifier-differs and the 0.89 fuzzy ones are queued
    q = read_jsonl_list(work.out / "reports" / "review" / "queue.jsonl")
    assert len(q) == 11 and {e["bucket"] for e in q} == {"low_confidence", "none"}
    assert (work.out / "reports" / "review" / "queue.md").read_text(encoding="utf-8").startswith("# LLM linker review queue")
    manifest = json.loads((work.out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["counts"]["edges"] == work.scalar("SELECT count(*) FROM edges")
    assert manifest["db"]["content_hash"] == work.content_hash()


def test_apply_is_idempotent_and_a_noop_without_llm_files_gives_the_original_database(work):
    before = work.content_hash()
    rep = loading.apply_to_database(work.out, work.cfg.llm, load_schema())                    # no verdicts yet: a read and write of the same records
    assert rep["edges"] == 0 and work.content_hash() == before                                 # the database round trip is faithful
    pipeline.run_all(work.cfg)
    loading.apply_to_database(work.out, work.cfg.llm, load_schema())
    once = work.content_hash()
    again = loading.apply_to_database(work.out, work.cfg.llm, load_schema())
    assert again["llm_edges_removed_before"] == 9 and work.content_hash() == once


def test_the_pipeline_is_deterministic(work, base, tmp_path):
    pipeline.run_all(work.cfg)
    (tmp_path / "second").mkdir()
    other = Work(tmp_path / "second", base[1])
    shutil.copytree(base[0] / "out", other.out)
    pipeline.run_all(other.cfg)
    for name in ("summaries.json", "references.jsonl", "candidates.jsonl", "no-candidates.jsonl", "verdicts.jsonl"):
        assert (llm_dir(work.out) / name).read_bytes() == (llm_dir(other.out) / name).read_bytes(), name
    assert (work.out / "reports" / "review" / "queue.md").read_bytes() == (other.out / "reports" / "review" / "queue.md").read_bytes()


# ------------------------------------------------------------------------------------------------------------------- review and bulk decisions
def test_bulk_approve_by_confidence_range_and_kind_then_apply(work, capsys):
    pipeline.run_all(work.cfg)
    base_edges = loading.apply_to_database(work.out, work.cfg.llm, load_schema())["edges"]
    assert cli.main(["llm", "review", "approve", "--config", str(work.config_path), "--bucket", "low_confidence", "--kind", "sql_object_not_found",
                     "--min-confidence", "0.88", "--reviewer", "dana", "--date", "2026-11-25", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["selected"] == 6 and queue.load_decisions(work.out) == []                       # a dry run changes nothing
    assert cli.main(["llm", "review", "approve", "--config", str(work.config_path), "--bucket", "low_confidence", "--kind", "sql_object_not_found",
                     "--min-confidence", "0.88", "--reviewer", "dana", "--date", "2026-11-25"]) == 0
    res = json.loads(capsys.readouterr().out.split("\ndecisions are")[0])
    assert res["decided"] == 6 and res["review_queue"]["pending"] == 5
    decisions = queue.load_decisions(work.out)
    assert {d["action"] for d in decisions} == {"approve"} and {d["reviewer"] for d in decisions} == {"dana"} and len(decisions) == 6
    assert all(d["decided_at"] == "2026-11-25" and d["model"] == "mock-adjudicator-1" for d in decisions)
    assert cli.main(["llm", "apply", "--config", str(work.config_path)]) == 0
    capsys.readouterr()
    edges = work.edges()
    reviewed = [e for e in edges if e["producer"] == "llm-review@1"]
    assert len(edges) == base_edges + 6 and len(reviewed) == 6 and {e["confidence"] for e in reviewed} == {0.85}
    assert all(e["model"] == "mock-adjudicator-1" for e in reviewed)                            # provenance of the model verdict is kept


def test_reject_suppresses_and_approve_of_another_candidate_wins_over_the_model(work):
    pipeline.run_all(work.cfg)
    verdicts = {v["text"]: v for v in read_jsonl_list(llm_dir(work.out) / "verdicts.jsonl")}
    wrong = verdicts["Contoso.Quote"]                                                          # queued, label says none
    queue.decide(work.out, work.cfg.llm, "reject", [wrong], reviewer="dana", date="2026-11-25")
    auto = verdicts["dbo.OrdersArchive"]                                                       # auto-accepted: rejecting it needs include_accepted
    assert queue.select([auto], [], work.cfg.llm) == []
    sel = queue.select([auto], [], work.cfg.llm, ids=[auto["id"]], include_accepted=True)
    queue.decide(work.out, work.cfg.llm, "reject", sel, reviewer="dana", date="2026-11-25")
    loading.apply_to_database(work.out, work.cfg.llm, load_schema())
    keys = {(e["src_key"], e["dst_key"]) for e in work.edges()}
    assert ("ibatis:Orders.ArchiveOrder", ARCHIVE) not in keys                                  # the auto-accepted edge was rejected: gone
    assert (ASP, ACME_QUOTE) in keys                                                           # Acme.Quotes (0.92) names it too: that reference is untouched
    queue.write_queue(work.out, work.cfg.llm)
    pending = {e["text"] for e in read_jsonl_list(work.out / "reports" / "review" / "queue.jsonl")}
    assert "Contoso.Quote" not in pending                                                      # decided: never queued again
    # the reviewer overrules the model for the ambiguous late-bound name: picks one candidate by hand
    hint = verdicts['"Acme." & kind']
    queue.decide(work.out, work.cfg.llm, "approve", [hint], reviewer="dana", date="2026-11-25", candidate=ACME_QUOTE)
    loading.apply_to_database(work.out, work.cfg.llm, load_schema())
    e = next(e for e in work.edges() if e["dst_key"] == ACME_QUOTE and e["src_key"] == ASP and e["producer"] == "llm-review@1")
    assert e["rel"] == "LIKELY_CALLS" and e["line"] == 15


def test_review_commands_need_a_selector_and_a_reviewer(work, capsys):
    pipeline.run_all(work.cfg)
    assert cli.main(["llm", "review", "approve", "--config", str(work.config_path), "--reviewer", "x"]) == 1
    assert "select what to decide" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["llm", "review", "approve", "--config", str(work.config_path), "--all"])        # --reviewer is required
    capsys.readouterr()
    assert cli.main(["llm", "review", "show", "--config", str(work.config_path)]) == 0
    assert json.loads(capsys.readouterr().out.split("\nsee ")[0])["pending"] == 11
    assert cli.main(["llm", "review", "reject", "--config", str(work.config_path), "--ids", "r_unknown", "--reviewer", "x", "--date", "2026-11-25"]) == 0
    assert json.loads(capsys.readouterr().out.split("\ndecisions are")[0])["ids_not_selected"] == ["r_unknown"]


# ------------------------------------------------------------------------------------------------------------------- replay on rebuild
def test_rebuild_replays_stored_decisions_and_matches_apply_byte_for_byte(base, work, capsys):
    pipeline.run_all(work.cfg)
    sel = queue.select(queue.load_verdicts(work.out), [], work.cfg.llm, buckets=["low_confidence"], min_confidence=0.88)
    queue.decide(work.out, work.cfg.llm, "approve", sel, reviewer="dana", date="2026-11-25")
    queue.decide(work.out, work.cfg.llm, "reject", queue.select(queue.load_verdicts(work.out), queue.load_decisions(work.out), work.cfg.llm,
                                                                  kinds=["progid_not_found"]), reviewer="dana", date="2026-11-25")
    loading.apply_to_database(work.out, work.cfg.llm, load_schema())
    applied_hash, applied_edges = work.content_hash(), work.edges()
    res = orchestrator.run_build(work.cfg)                                                      # a full rebuild: the llm stage replays the stored files
    assert res.assembled.rejections == []
    assert work.content_hash() == applied_hash and work.edges() == applied_edges               # same bytes as `llm apply`
    assert res.coverage["linkers"]["llm-linker"]["edges_added"] == len(applied_edges)
    assert "llm-linker" in (work.out / "reports" / "coverage.md").read_text(encoding="utf-8")
    assert (work.out / "reports" / "review" / "queue.md").is_file()                              # reports/ was recreated by the build, and so was the queue
    assert "reports/review/queue.md" in json.loads((work.out / "manifest.json").read_text(encoding="utf-8"))["reports"]
    assert queue.load_decisions(work.out)                                                        # llm/ survived the rebuild


def test_llm_edges_are_not_built_when_the_section_is_off(work):
    pipeline.run_all(work.cfg)
    sel = queue.select(queue.load_verdicts(work.out), [], work.cfg.llm, buckets=["low_confidence"])
    queue.decide(work.out, work.cfg.llm, "approve", sel, reviewer="dana", date="2026-11-25")
    work.set_llm({**LLM, "enabled": False})
    orchestrator.run_build(work.cfg)
    assert work.edges() == []                                                                    # stored files exist, but llm.enabled is false
    work.set_llm({"enabled": True, "provider": "none"})                                          # replay needs no provider: it calls nothing
    orchestrator.run_build(work.cfg)
    assert len(work.edges()) == 18 and len(sel) == 10             # nine auto edges and nine new targets (two approvals name the same Quote edge)


def test_a_stale_reference_or_a_missing_endpoint_is_not_loaded(work):
    pipeline.run_all(work.cfg)
    verdicts = queue.load_verdicts(work.out)
    schema = load_schema()
    labels = {n["id"]: n["label"] for n in loading.database_to_assembled(work.out / "db" / "codegraph.sqlite")[0].nodes}
    edges, rep = loading.desired_edges(verdicts, [], work.cfg.llm, labels, schema, current_refs=set())
    assert edges == [] and rep["stale_reference"] == 9
    del labels[ARCHIVE]
    edges, rep = loading.desired_edges(verdicts, [], work.cfg.llm, labels, schema)
    assert rep["dropped_missing_endpoint"] == 1 and all(e["to"] != ARCHIVE for e in edges)


# ------------------------------------------------------------------------------------------------------------------- query and MCP safety
def test_loaded_likely_edges_stay_hidden_by_default_in_query_and_mcp(work):
    pipeline.run_all(work.cfg)
    sel = queue.select(queue.load_verdicts(work.out), [], work.cfg.llm, buckets=["low_confidence"])
    queue.decide(work.out, work.cfg.llm, "approve", sel, reviewer="dana", date="2026-11-25")
    loading.apply_to_database(work.out, work.cfg.llm, load_schema())                             # nine auto edges, the approved ones at 0.85
    eng = QueryEngine(GraphStore.from_output_dir(work.out))
    stmt = "ibatis:Orders.ArchiveOrder"
    default = eng.dependencies_of(stmt)
    assert ARCHIVE not in {n["id"] for n in default["nodes"]} and all(not e["rel"].startswith("LIKELY_") for e in default["edges"])
    on = eng.dependencies_of(stmt, rels=["LIKELY_CALLS"], trust={"include_likely": True})
    assert ARCHIVE in {n["id"] for n in on["nodes"]}
    assert ARCHIVE not in {n["id"] for n in eng.dependencies_of(stmt, rels=["LIKELY_CALLS"])["nodes"]}      # naming the type is not enough
    assert ARCHIVE not in {n["id"] for n in eng.neighbors(stmt)["nodes"]}                                      # nor is a different tool
    assert stmt not in {n["id"] for n in eng.impact_of(ARCHIVE)["nodes"]} | {n["id"] for n in eng.callers_of(ARCHIVE)["nodes"]}      # nothing reaches it back
    edge = next(e for e in on["edges"] if e["rel"] == "LIKELY_CALLS")
    ex = eng.explain_edge(edge_id=edge["edge_id"], trust={"include_likely": True})
    text = json.dumps(ex)
    assert "mock-adjudicator-1" in text and PROMPT_VERSION in text and "llm" in text
    srv = Server(eng)
    out = json.dumps(srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "callees_of", "arguments": {"node": stmt}}}))
    assert "LIKELY_" not in out and "orders_archive" not in out


# ------------------------------------------------------------------------------------------------------------------- calibration on the fixture
def test_the_committed_labels_match_the_fixture_table_and_every_label_is_a_real_reference(work):
    here = Path(__file__).resolve().parents[1] / "llm-eval" / "labels.jsonl"
    assert here.read_bytes().decode("utf-8").replace("\r\n", "\n") == llm_repo.labels_jsonl()          # a Windows checkout may have converted the line endings
    labels = calibrate.load_labels(here)
    pipeline.run_all(work.cfg)
    known = {r["id"] for r in read_jsonl_list(llm_dir(work.out) / "references.jsonl")}
    assert set(labels) <= known and len(labels) == 27
    nodes = {n["id"] for n in loading.database_to_assembled(work.out / "db" / "codegraph.sqlite")[0].nodes}
    assert all(l["true"] == "none" or l["true"] in nodes for l in labels.values())              # a label names a node that exists


def test_calibrate_on_the_fixture_reports_the_curve_and_only_proposes(work, capsys):
    pipeline.run_all(work.cfg)
    here = Path(__file__).resolve().parents[1] / "llm-eval" / "labels.jsonl"
    assert cli.main(["llm", "calibrate", "--config", str(work.config_path), "--labels", str(here), "--target-precision", "0.9"]) == 0
    text = capsys.readouterr().out
    assert "These labels were not all made by a human" in text and "A proposal only. The project owner decides the threshold." in text
    rep = json.loads((work.out / "reports" / "llm-calibration.json").read_text(encoding="utf-8"))
    assert rep["labels"]["total"] == 27 and rep["labels"]["all_human"] is False and rep["candidate_recall"]["true_node_in_candidates"] == 17
    row = next(r for r in rep["curve"] if r["threshold"] == 0.9)
    assert (row["tp"], row["fp"], row["loaded"]) == (9, 0, 9) and row["precision"] == 1.0 and row["precision_lo"] < 0.75           # a small sample: a wide interval
    assert rep["proposal"]["point_estimate"] is not None and rep["proposal"]["note"].startswith("A proposal only")
    assert [r["threshold"] for r in rep["curve"]] == sorted(r["threshold"] for r in rep["curve"])
    assert rep["target_precision"] == 0.9 and (work.out / "reports" / "llm-calibration.md").is_file()


# ------------------------------------------------------------------------------------------------------------------- no network
def test_the_whole_stage_one_pipeline_opens_no_socket(work, monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a network socket was opened")
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    work.set_llm({**LLM, "record": True})
    pipeline.run_all(work.cfg)
    sel = queue.select(queue.load_verdicts(work.out), [], work.cfg.llm, buckets=["low_confidence"])
    queue.decide(work.out, work.cfg.llm, "approve", sel, reviewer="dana", date="2026-11-25")
    loading.apply_to_database(work.out, work.cfg.llm, load_schema())
    calibrate.score(calibrate.load_labels(Path(__file__).resolve().parents[1] / "llm-eval" / "labels.jsonl"), queue.load_verdicts(work.out))
    assert cli.main(["llm", "review", "show", "--config", str(work.config_path)]) == 0
