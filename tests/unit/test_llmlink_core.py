"""Phase 9 stage 1, units: the adjudication interface and its validation and cache, the review queue and decisions, the loading guardrails (with a
mutation check), calibration, the `llm` configuration section, snippets and redaction. No model, no network."""
from __future__ import annotations

import json
import math
import random
import re
from pathlib import Path

import pytest

from legacy_graph import config
from legacy_graph.llmlink import adjudicate as adj
from legacy_graph.llmlink import calibrate, extract, loading, queue
from legacy_graph.llmlink.model import PROMPT_VERSION, canonical, read_jsonl_list, ref_id
from legacy_graph.llmlink.settings import LlmCfg, parse_llm
from legacy_graph.schema_def import load_schema

SCHEMA = load_schema()
CFG = LlmCfg()


def make_ref(text="dbo.OrdersArchive", kind="sql_object_not_found", family="sql", src="ibatis:A.B"):
    return {"id": ref_id(src, kind, text), "kind": kind, "family": family, "text": text, "from": src, "from_label": "IbatisStatement", "from_name": "B",
            "solution": "a/A", "file": "r/x.xml", "line": 3}


def cand(cid, name="Orders_Archive", reasons=("normalized_name",), corroboration=()):
    return {"id": cid, "label": "Table", "name": name, "solution": "b/B", "file": "r/y.sql", "line": 1, "reasons": list(reasons), "corroboration": list(corroboration),
            "score": 0.9}


T1, T2 = "sqltable:crm.dbo.orders_archive", "sqltable:crm.dbo.orders_history"


def item(ref=None, cands=None):
    return {"reference": ref or make_ref(), "candidates": cands or [cand(T1)]}


# ------------------------------------------------------------------------------------------------------------------ request, key, validation
def test_the_request_has_a_fixed_shape_and_only_those_fields():
    req = adj.build_request(make_ref(), [cand(T1), cand(T2, "Orders_History", ["fuzzy_name:0.88"])])
    assert set(req) == {"schema", "prompt_version", "temperature", "instructions", "reference", "candidates", "choices", "response_schema"}
    assert req["prompt_version"] == PROMPT_VERSION and req["temperature"] == 0 and req["choices"] == [T1, T2, "none", "ambiguous"]
    assert set(req["reference"]) == {"id", "kind", "family", "text", "file", "line", "source"} and set(req["reference"]["source"]) == {"id", "label", "name", "solution"}
    assert set(req["candidates"][0]) == {"id", "label", "name", "solution", "file", "line", "reasons", "corroboration"}          # no score, no props
    assert "snippet" not in req["reference"]
    snip = adj.build_request({**make_ref(), "snippet": "FROM dbo.OrdersArchive"}, [cand(T1)])
    assert snip["reference"]["snippet"] == "FROM dbo.OrdersArchive"


def test_the_cache_key_covers_prompt_version_model_and_request(monkeypatch):
    req = adj.build_request(make_ref(), [cand(T1)])
    k = adj.cache_key("m1", req)
    assert k == adj.cache_key("m1", json.loads(json.dumps(req))) and len(k) == 64
    assert adj.cache_key("m2", req) != k
    assert adj.cache_key("m1", adj.build_request(make_ref("dbo.Other"), [cand(T1)])) != k
    assert adj.cache_key("m1", adj.build_request(make_ref(), [cand(T1, reasons=["exact_name"])])) != k
    monkeypatch.setattr(adj, "PROMPT_VERSION", "next")
    assert adj.cache_key("m1", req) != k


GOOD = {"choice": T1, "confidence": 0.93, "evidence": "OrdersArchive ~ Orders_Archive", "reason": "same words"}


@pytest.fixture
def req():
    return adj.build_request(make_ref(), [cand(T1), cand(T2, "Orders_History")])


def test_a_valid_response_is_accepted_as_json_text_or_object(req):
    assert adj.validate_response(json.dumps(GOOD), req) == GOOD
    assert adj.validate_response(GOOD, req)["choice"] == T1
    assert adj.validate_response({"choice": "none", "confidence": 1, "evidence": "", "reason": "no"}, req)["choice"] == "none"
    assert adj.validate_response({"choice": "ambiguous", "confidence": 0, "evidence": "", "reason": ""}, req)["confidence"] == 0.0


@pytest.mark.parametrize("bad,why", [
    ("not json", "not valid JSON"),
    ("[1]", "expected a JSON object"),
    ({**GOOD, "choice": "sqltable:crm.dbo.not_in_request"}, "not one of the request's choices"),
    ({**GOOD, "choice": None}, "not one of the request's choices"),
    ({**GOOD, "confidence": 1.01}, "between 0 and 1"),
    ({**GOOD, "confidence": -0.1}, "between 0 and 1"),
    ({**GOOD, "confidence": "0.9"}, "between 0 and 1"),
    ({**GOOD, "confidence": True}, "between 0 and 1"),
    ({**GOOD, "confidence": float("nan")}, "between 0 and 1"),
    ({**GOOD, "evidence": ""}, "needs evidence"),
    ({**GOOD, "evidence": "x" * 301}, "limited to"),
    ({**GOOD, "reason": "x" * 501}, "limited to"),
    ({**GOOD, "evidence": 5}, "must be strings"),
    ({k: v for k, v in GOOD.items() if k != "reason"}, "missing ['reason']"),
    ({**GOOD, "extra": 1}, "unexpected ['extra']"),
])
def test_anything_else_is_rejected(req, bad, why):
    with pytest.raises(adj.ResponseError, match=re.escape(why)):
        adj.validate_response(bad, req)


# ------------------------------------------------------------------------------------------------------------------ adjudicators and the run
class Counting(adj.Adjudicator):
    name, model = "counting", "count-1"

    def __init__(self, response=None, error=None):
        self.n, self.response, self.error, self.closed = 0, response, error, 0

    def adjudicate(self, request):
        self.n += 1
        if self.error:
            raise self.error
        return self.response if self.response is not None else {"choice": request["choices"][0], "confidence": 0.95, "evidence": "e", "reason": "r"}

    def close(self):
        self.closed += 1


def test_unchanged_requests_are_never_run_again(tmp_path):
    items = [item(), item(make_ref("dbo.B"), [cand(T2, "B")])]
    a = Counting()
    v1, s1 = adj.adjudicate_items(items, a, tmp_path / "cache")
    assert (a.n, s1.calls, s1.cache_hits, a.closed) == (2, 2, 0, 1)
    b = Counting()
    v2, s2 = adj.adjudicate_items(items, b, tmp_path / "cache")
    assert (b.n, s2.calls, s2.cache_hits) == (0, 0, 2) and v1 == v2
    c = Counting()
    adj.adjudicate_items(items + [item(make_ref("dbo.C"), [cand(T1)])], c, tmp_path / "cache")
    assert c.n == 1                                                                          # only the new request ran


def test_a_bad_response_is_an_error_record_never_a_verdict_and_is_cached_until_retried(tmp_path):
    a = Counting({"choice": "sqltable:elsewhere", "confidence": 0.99, "evidence": "e", "reason": "r"})
    v, s = adj.adjudicate_items([item()], a, tmp_path)
    assert v[0]["status"] == "error" and v[0]["choice"] is None and "not one of the request's choices" in v[0]["error"] and s.errors == 1
    again = Counting()
    v2, _ = adj.adjudicate_items([item()], again, tmp_path)
    assert again.n == 0 and v2[0]["status"] == "error"                                          # the cache replays the failure: no new call
    retry = Counting()
    v3, _ = adj.adjudicate_items([item()], retry, tmp_path, retry_errors=True)
    assert retry.n == 1 and v3[0]["status"] == "ok"


def test_an_adjudicator_failure_is_an_error_record_and_the_provider_stub_refuses(tmp_path):
    v, s = adj.adjudicate_items([item()], Counting(error=adj.AdjudicatorError("boom")), tmp_path)
    assert v[0]["status"] == "error" and v[0]["error"] == "boom" and not list(tmp_path.glob("*.json"))      # nothing cached for a call that produced no response
    with pytest.raises(adj.ProviderNotConfigured, match="no provider configured; see the decision gate in the design doc"):
        adj.get_adjudicator("none", "m")
    with pytest.raises(adj.ProviderNotConfigured):
        adj.ProviderStub("m")
    with pytest.raises(adj.ProviderNotConfigured):
        adj.adjudicate_items([item()], Counting(error=adj.ProviderNotConfigured()), tmp_path)     # propagates: nothing ran


def test_the_mock_is_deterministic_and_judges_only_from_the_request():
    m = adj.MockAdjudicator()
    exact = adj.build_request(make_ref(), [cand(T1, reasons=["exact_name"])])
    r = m.adjudicate(exact)
    assert r == m.adjudicate(exact) and r["choice"] == T1 and r["confidence"] == 0.98
    assert adj.validate_response(r, exact)
    two = adj.build_request(make_ref(), [cand(T1, reasons=["normalized_name"]), cand(T2, "Orders_History", ["normalized_name"])])
    assert m.adjudicate(two)["choice"] == "ambiguous"                                           # a tie is never picked
    weak = adj.build_request(make_ref(), [cand(T1, reasons=["hint_literal:acme"])])
    assert m.adjudicate(weak)["choice"] == "none"
    low = adj.build_request(make_ref(), [cand(T1, reasons=["fuzzy_name:0.90", "low_specificity:generic_words"], corroboration=["shared_database"])])
    assert m.adjudicate(low)["confidence"] < 0.9


def test_replay_returns_recorded_responses_and_a_missing_one_is_an_error(tmp_path):
    cassette = tmp_path / "c.jsonl"
    rec = adj.RecordingAdjudicator(adj.MockAdjudicator("m-1"), cassette)
    items = [item(make_ref(t), [cand(T1, reasons=["exact_name"])]) for t in ("dbo.A", "dbo.B")]
    adj.adjudicate_items(items, rec, tmp_path / "c1")
    assert len(read_jsonl_list(cassette)) == 2
    before = cassette.read_bytes()
    adj.adjudicate_items(items, adj.RecordingAdjudicator(adj.MockAdjudicator("m-1"), cassette), tmp_path / "c2")
    assert cassette.read_bytes() == before                                                       # recording the same thing again changes nothing
    rep = adj.ReplayAdjudicator(cassette, "m-1")
    v, s = adj.adjudicate_items(items + [item(make_ref("dbo.Z"))], rep, tmp_path / "c3")
    assert [x["status"] for x in v] == ["ok", "ok", "error"] and "no recorded response" in v[2]["error"]
    assert adj.ReplayAdjudicator(cassette, "other-model").responses == {}                        # the model name is part of the match


def test_the_request_hash_is_stable_across_key_order():
    req = adj.build_request(make_ref(), [cand(T1)])
    shuffled = json.loads(canonical(req))
    assert adj.request_hash(req) == adj.request_hash(dict(reversed(list(shuffled.items()))))


# ------------------------------------------------------------------------------------------------------------------ queue and decisions
def verdict(text, choice, conf, kind="sql_object_not_found", status="ok", cands=(T1, T2)):
    ref = make_ref(text, kind)
    return {"id": ref["id"], "kind": kind, "family": ref["family"], "text": text, "from": ref["from"], "solution": "a/A", "file": "r/x.xml", "line": 3,
            "model": "m-1", "prompt_version": PROMPT_VERSION, "request_hash": "h", "status": status, "choice": choice, "confidence": conf,
            "evidence": "e", "reason": "r", "candidates": [{"id": c, "name": c, "label": "Table", "solution": "b/B", "reasons": ["exact_name"]} for c in cands]}


def sample():
    return [verdict("a", T1, 0.95), verdict("b", T1, 0.9), verdict("c", T1, 0.89), verdict("d", T2, 0.5, kind="progid_not_found"),
            verdict("e", "ambiguous", 0.6), verdict("f", "none", 0.7), verdict("g", None, None, status="error")]


def test_buckets_threshold_is_inclusive():
    v = sample()
    assert [queue.bucket_of(x, 0.9) for x in v] == [None, None, "low_confidence", "low_confidence", "ambiguous", "none", "error"]


def test_everything_below_the_threshold_ambiguous_none_and_errors_is_queued_and_nothing_else():
    q = queue.queue_entries(sample(), [], CFG)
    assert [e["bucket"] for e in q] == ["low_confidence", "low_confidence", "ambiguous", "none", "error"] and [e["text"] for e in q][:2] == ["c", "d"]
    assert {e["text"] for e in q} == {"c", "d", "e", "f", "g"}                                       # a and b are at or above 0.9: loaded, not queued


def test_select_by_ids_confidence_range_kind_bucket_and_decisions_are_replayed(tmp_path):
    v = sample()
    c = lambda **kw: [x["text"] for x in queue.select(v, [], CFG, **kw)]          # noqa: E731
    assert c() == ["c", "d", "e", "f", "g"] and c(include_accepted=True) == ["a", "b", "c", "d", "e", "f", "g"]
    assert c(min_confidence=0.6) == ["c", "e", "f"]
    assert c(max_confidence=0.7, min_confidence=0.5) == ["d", "e", "f"] and c(kinds=["progid_not_found"]) == ["d"]
    assert c(buckets=["low_confidence"]) == ["c", "d"] and c(ids=[v[2]["id"]]) == ["c"] and c(families=["com"]) == []
    queue.decide(tmp_path, CFG, "reject", queue.select(v, [], CFG, ids=[v[3]["id"]]), reviewer="r", date="2026-01-01")
    assert [x["text"] for x in queue.select(v, queue.load_decisions(tmp_path), CFG)] == ["c", "e", "f", "g"]          # a decided entry leaves the queue


def test_approve_needs_a_candidate_for_ambiguous_none_and_error_entries(tmp_path):
    v = sample()
    res = queue.decide(tmp_path, CFG, "approve", queue.select(v, [], CFG), reviewer="r", date="2026-01-01")
    assert res["decided"] == 2 and res["skipped_no_candidate"] == 3                                # c and d have a choice; e, f, g do not
    one = queue.select(v, [], CFG, ids=[v[4]["id"]])
    with pytest.raises(ValueError, match="not one of the candidates"):
        queue.decide(tmp_path, CFG, "approve", one, reviewer="r", candidate="sqltable:nope")
    with pytest.raises(ValueError, match="exactly one reference"):
        queue.decide(tmp_path, CFG, "approve", queue.select(v, [], CFG), reviewer="r", candidate=T1)
    queue.decide(tmp_path, CFG, "approve", one, reviewer="r", date="2026-01-02", candidate=T2)
    d = {x["ref"]: x for x in queue.load_decisions(tmp_path)}
    assert d[v[4]["id"]]["candidate"] == T2 and d[v[4]["id"]]["to"] == T2 and d[v[4]["id"]]["decided_at"] == "2026-01-02"


def test_the_decisions_file_is_sorted_deduplicated_and_byte_stable(tmp_path):
    v = sample()
    sel = queue.select(v, [], CFG, buckets=["low_confidence"])
    queue.decide(tmp_path, CFG, "approve", sel, reviewer="r", date="2026-01-01")
    first = (tmp_path / "llm" / "decisions.jsonl").read_bytes()
    queue.decide(tmp_path, CFG, "approve", sel, reviewer="r", date="2026-01-01")                     # the same decisions again
    assert (tmp_path / "llm" / "decisions.jsonl").read_bytes() == first and first.count(b"\n") == 2 and b"\r" not in first
    refs = [json.loads(x)["ref"] for x in first.decode().splitlines()]
    assert refs == sorted(refs)
    queue.decide(tmp_path, CFG, "reject", sel[:1], reviewer="r2", date="2026-01-03")                 # a later decision on the same pair replaces the earlier one
    d = {x["ref"]: x for x in queue.load_decisions(tmp_path)}
    assert d[sel[0]["id"]]["action"] == "reject" and d[sel[0]["id"]]["reviewer"] == "r2" and len(d) == 2


def test_the_review_page_lists_commands_counts_and_candidates():
    q = queue.queue_entries(sample(), [], CFG)
    md = queue.render_markdown(q, accepted=2, cfg=CFG, no_candidates=4)
    assert "# LLM linker review queue" in md and "llm review approve" in md and "2 accepted" in md and "references with no candidate" in md
    assert "## low_confidence (2)" in md and "| bucket | unresolved kind | count |" in md and "not evidence of how a model would judge" in md


# ------------------------------------------------------------------------------------------------------------------ loading guardrails
LABELS = {"ibatis:A.B": "IbatisStatement", T1: "Table", T2: "Table", "sqlproc:crm.dbo.p": "StoredProcedure", "file:r/x.sql": "File"}


def edges_of(verdicts, decisions=(), labels=None, **kw):
    return loading.desired_edges(verdicts, list(decisions), CFG, labels if labels is not None else LABELS, SCHEMA, **kw)


def test_verdicts_become_likely_edges_with_provenance_only_at_or_above_the_threshold():
    edges, rep = edges_of(sample())
    assert [(e["from"], e["to"], e["rel"], e["confidence"]) for e in edges] == [("ibatis:A.B", T1, "LIKELY_CALLS", 0.95)] and rep["auto_loaded"] == 2
    e = edges[0]
    assert (e["evidence_class"], e["model"], e["prompt_version"], e["producer"]) == ("llm", "m-1", PROMPT_VERSION, "llm-linker@1")
    assert e["evidence"] == {"file": "r/x.xml", "line": 3, "snippet": "e"} and rep["queued_low_confidence"] == 2 and rep["queued_error"] == 1


def check_the_endpoint_guard():
    """The assertions that prove the guardrail; the mutation test below runs them against a broken rule."""
    ghost = verdict("g1", "sqltable:crm.dbo.ghost", 0.99, cands=("sqltable:crm.dbo.ghost",))
    edges, rep = edges_of([ghost], labels=LABELS)
    assert edges == [] and rep["dropped_missing_endpoint"] == 1
    orphan = verdict("g2", T1, 0.99)
    orphan["from"] = "ibatis:GONE"
    edges, rep = edges_of([orphan], labels=LABELS)
    assert edges == [] and rep["dropped_missing_endpoint"] == 1
    approved = {"ref": "r_x", "action": "approve", "candidate": "sqltable:crm.dbo.ghost", "to": "sqltable:crm.dbo.ghost", "from": "ibatis:A.B", "family": "sql",
                "model": "m", "prompt_version": "p"}
    assert edges_of([], [approved])[0] == []                                                      # an approval cannot create an endpoint either


def test_both_endpoints_must_exist_or_the_edge_is_dropped():
    check_the_endpoint_guard()


def test_mutation_breaking_the_endpoint_rule_is_caught_by_the_suite(monkeypatch):
    monkeypatch.setattr(loading, "endpoints_exist", lambda *a, **k: True)                        # the rule, broken on purpose
    with pytest.raises(Exception):                                                                # the guard test must fail (an assertion or a KeyError)
        check_the_endpoint_guard()


def test_the_threshold_boundary_a_stale_reference_and_the_label_rule():
    v = [verdict("t", T1, 0.9), verdict("u", T1, 0.8999)]
    assert [e["confidence"] for e in edges_of(v)[0]] == [0.9]
    old = verdict("stale", T1, 0.99)
    assert edges_of([old], current_refs={"other"})[0] == [] and edges_of([old], current_refs={old["id"]})[0] != []
    # a File can neither CALL nor be a LIKELY_CALLS target of a Table: the type is picked by what the schema allows between the two labels
    assert loading.pick_rel(SCHEMA, "sql", "IbatisStatement", "Table") == "LIKELY_CALLS"
    assert loading.pick_rel(SCHEMA, "include", "AspPage", "AspInclude") == "LIKELY_DEPENDS_ON"
    assert loading.pick_rel(SCHEMA, "type", "DotnetType", "DotnetType") == "LIKELY_DEPENDS_ON"
    assert loading.pick_rel(SCHEMA, "type", "Table", "DotnetType") == "LIKELY_DEPENDS_ON"                 # generic: any label may depend on any label
    assert loading.pick_rel(SCHEMA, "sql", "Column", "Table") == "LIKELY_DEPENDS_ON"


def test_an_approval_replaces_the_model_and_a_rejection_suppresses_it():
    v = [verdict("a", T1, 0.95)]
    approve_other = {"ref": v[0]["id"], "action": "approve", "candidate": T2, "to": T2, "from": "ibatis:A.B", "family": "sql", "file": "r/x.xml", "line": 3,
                     "model": "m-1", "prompt_version": PROMPT_VERSION, "evidence": "e"}
    edges, rep = edges_of(v, [approve_other])
    assert [(e["to"], e["producer"], e["confidence"]) for e in edges] == [(T2, "llm-review@1", 0.85)] and rep["suppressed_by_approval"] == 1
    assert edges[0]["model"] == "m-1" and edges[0]["evidence_class"] == "llm"                            # the model's provenance is kept
    reject = {"ref": v[0]["id"], "action": "reject", "candidate": T1}
    assert edges_of(v, [reject])[0] == [] and edges_of(v, [reject])[1]["suppressed_by_rejection"] == 1
    other = {"ref": v[0]["id"], "action": "reject", "candidate": T2}
    assert len(edges_of(v, [other])[0]) == 1                                                             # rejecting another candidate does not suppress this one
    whole = {"ref": v[0]["id"], "action": "reject", "candidate": None}
    assert edges_of(v, [whole])[0] == []


def test_two_references_naming_the_same_pair_make_one_edge_and_the_approval_wins():
    v = [verdict("a", T1, 0.95), verdict("b", T1, 0.97)]
    edges, _ = edges_of(v)
    assert len(edges) == 1 and edges[0]["confidence"] == 0.97


def test_loading_is_deterministic_and_idempotent():
    rng = random.Random(3)
    v = sample()
    want = edges_of(v)[0]
    for _ in range(20):
        rng.shuffle(v)
        assert edges_of(v)[0] == want


# ------------------------------------------------------------------------------------------------------------------ calibration
def test_wilson_interval_known_values_and_bounds():
    lo, hi = calibrate.wilson(8, 10)
    assert math.isclose(lo, 0.4902, abs_tol=1e-3) and math.isclose(hi, 0.9433, abs_tol=1e-3)
    assert calibrate.wilson(0, 0) == (0.0, 1.0)
    for n in (1, 5, 40, 200):
        for k in range(0, n + 1, max(1, n // 7)):
            lo, hi = calibrate.wilson(k, n)
            assert 0 <= lo <= k / n <= hi <= 1
    assert calibrate.wilson(10, 10)[1] == 1.0 and calibrate.wilson(0, 10)[0] == 0.0


def label(ref, true, typ="ai"):
    return {"ref": ref, "true": true, "labeller": "x", "labeller_type": typ, "date": "2026-01-01"}


def test_scoring_counts_tp_fp_fn_by_threshold_and_proposes_without_deciding():
    vs = [verdict("a", T1, 0.95), verdict("b", T1, 0.9), verdict("c", T2, 0.85), verdict("d", T1, 0.6), verdict("e", "none", 0.7)]
    labels = {vs[0]["id"]: label(vs[0]["id"], T1), vs[1]["id"]: label(vs[1]["id"], T1), vs[2]["id"]: label(vs[2]["id"], T1),
              vs[3]["id"]: label(vs[3]["id"], "none"), vs[4]["id"]: label(vs[4]["id"], T2)}
    items = [{"reference": make_ref("a"), "candidates": [cand(T1)]}]
    rep = calibrate.score(labels, vs, items, [], target_precision=0.9)
    row = {r["threshold"]: r for r in rep["curve"]}
    assert (row[0.9]["tp"], row[0.9]["fp"], row[0.9]["fn"], row[0.9]["precision"], row[0.9]["recall"]) == (2, 0, 2, 1.0, 0.5)
    assert (row[0.85]["tp"], row[0.85]["fp"]) == (2, 1) and (row[0.6]["tp"], row[0.6]["fp"]) == (2, 2)       # c names T2 where the label says T1
    assert rep["proposal"]["point_estimate"]["threshold"] == 0.9 and rep["proposal"]["unreachable"] is False
    assert rep["proposal"]["conservative_wilson_lower_bound"] is None                                       # two correct links cannot show 0.9
    assert rep["proposal"]["note"].startswith("A proposal only")
    assert rep["labels"]["all_human"] is False and rep["candidate_recall"]["true_links"] == 4
    assert "These labels were not all made by a human" in calibrate.render(rep)


def test_a_target_nothing_reaches_is_reported_as_unreachable():
    vs = [verdict("a", T2, 0.95)]
    rep = calibrate.score({vs[0]["id"]: label(vs[0]["id"], T1)}, vs, target_precision=0.9)
    assert rep["proposal"]["unreachable"] is True and "No threshold reaches precision 0.9" in calibrate.render(rep)


def test_human_labels_drop_the_warning_and_label_files_are_validated_all_at_once(tmp_path):
    vs = [verdict("a", T1, 0.95)]
    rep = calibrate.score({vs[0]["id"]: label(vs[0]["id"], T1, "human")}, vs)
    assert rep["labels"]["all_human"] is True and "not all made by a human" not in calibrate.render(rep)
    p = tmp_path / "l.jsonl"
    p.write_text('{"ref":"r_1","true":"none","labeller":"a","labeller_type":"human","date":"2026-01-01"}\n'
                 '{"from":"x","kind":"k","text":"t","true":"n","labeller":"","labeller_type":"robot","date":"yesterday"}\n'
                 '{"true":"none"}\n{"ref":"r_1","true":"none","labeller":"a","labeller_type":"human","date":"2026-01-01"}\n', encoding="utf-8")
    with pytest.raises(calibrate.LabelError) as e:
        calibrate.load_labels(p)
    msg = str(e.value)
    assert "'labeller' is required" in msg and "'labeller_type' must be" in msg and "'date' must be YYYY-MM-DD" in msg and "needs 'ref' or the natural key" in msg
    assert "labelled twice" in msg
    p.write_text('{"from":"x","kind":"k","text":"t","true":"none","labeller":"a","labeller_type":"human","date":"2026-01-01"}\n', encoding="utf-8")
    assert list(calibrate.load_labels(p)) == [ref_id("x", "k", "t")]                                       # the natural key is the same id


def test_candidate_recall_counts_missing_candidates_separately():
    vs = [verdict("a", T1, 0.95)]
    r1, r2, r3 = ref_id("ibatis:A.B", "sql_object_not_found", "a"), "r_nocand", "r_wrong"
    labels = {r1: label(r1, T1), r2: label(r2, T1), r3: label(r3, T1)}
    items = [{"reference": {"id": r1}, "candidates": [{"id": T1}]}, {"reference": {"id": r3}, "candidates": [{"id": T2}]}]
    rep = calibrate.score(labels, vs, items, [{"id": r2}])
    assert rep["candidate_recall"] == {"true_links": 3, "true_node_in_candidates": 1, "no_candidate_at_all": 1, "candidates_without_the_true_node": 1,
                                       "recall": 0.3333, "lo": rep["candidate_recall"]["lo"], "hi": rep["candidate_recall"]["hi"]}


# ------------------------------------------------------------------------------------------------------------------ configuration
def test_the_llm_section_is_optional_and_off_by_default():
    errs: list[str] = []
    c = parse_llm(None, errs)
    assert errs == [] and c.enabled is False and c.provider == "none" and c.include_snippets is False and c.include_vendor is False
    assert (c.threshold, c.max_candidates, c.approved_confidence) == (0.9, 5, 0.85)


@pytest.mark.parametrize("raw,fragment", [
    ({"provider": "openai"}, "$.llm.provider"), ({"enabled": "yes"}, "$.llm.enabled"), ({"threshold": 1.5}, "$.llm.threshold"),
    ({"max_candidates": 0}, "$.llm.max_candidates"), ({"model": ""}, "$.llm.model"), ({"bogus": 1}, "unknown key 'bogus'"),
    ({"snippet_context_lines": 2.5}, "$.llm.snippet_context_lines"), ({"low_specificity_names": "x"}, "$.llm.low_specificity_names"), ([], "$.llm: must be an object"),
])
def test_llm_section_errors_are_reported_with_their_path(raw, fragment):
    errs: list[str] = []
    parse_llm(raw, errs)
    assert any(fragment in e for e in errs), errs


def test_the_section_is_part_of_the_build_configuration(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    doc = {"version": 1, "output": {"dir": str(tmp_path / "out")}, "repositories": [{"name": "r", "path": str(repo)}]}
    assert config.parse_config(doc, tmp_path / "c.json").llm.enabled is False
    doc["llm"] = {"enabled": True, "provider": "mock", "threshold": 0.8, "low_specificity_names": ["Foo", "foo ", "Bar"]}
    c = config.parse_config(doc, tmp_path / "c.json").llm
    assert c.enabled and c.provider == "mock" and c.threshold == 0.8 and c.low_specificity_names == ("bar", "foo")
    doc["llm"] = {"provider": "anthropic"}
    with pytest.raises(config.ConfigError, match=r"\$\.llm\.provider"):
        config.parse_config(doc, tmp_path / "c.json")


# ------------------------------------------------------------------------------------------------------------------ snippets
def test_snippets_are_bounded_redacted_and_never_read_outside_the_repository(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    secret = "Pass" + "word=" + "hunt" + "er2"
    lines = [f"line {i}" for i in range(1, 30)]
    lines[9] = f'conn.Open "Server=db1;Database=Shop;User Id=sa;{secret};" & dbo.Missing'
    (repo / "src" / "a.asp").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    cfg = LlmCfg(include_snippets=True, snippet_context_lines=1, snippet_max_chars=300)
    s = extract._snippet(repo, "repo/src/a.asp", 10, cfg)
    assert s.splitlines()[0] == "line 9" and s.splitlines()[-1] == "line 11" and "hunter2" not in s and "dbo.Missing" in s
    assert extract._snippet(repo, "repo/src/a.asp", 10, LlmCfg(snippet_context_lines=10, snippet_max_chars=50)).__len__() <= 50
    assert extract._snippet(repo, "repo/../outside.txt", 1, cfg) is None and extract._snippet(repo, "repo/nope.asp", 1, cfg) is None
    (repo / "bin.dat").write_bytes(b"abc\x00def")
    assert extract._snippet(repo, "repo/bin.dat", 1, cfg) is None and extract._snippet(None, "repo/src/a.asp", 10, cfg) is None
