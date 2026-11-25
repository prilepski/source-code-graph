"""Phase 9b, units: a calibration belongs to ONE model. `llm calibrate` records the model and says which model every number belongs to, refuses a
verdict file that mixes models, and `llm.threshold_model` binds the configured threshold to the model it was calibrated for: a candidate pick by
another model is never accepted by that threshold (bucket `uncalibrated`), by the queue, by `desired_edges` (apply and build) and in the report.
"""
from __future__ import annotations

import json

import pytest

from legacy_graph.llmlink import calibrate, loading, queue
from legacy_graph.llmlink.settings import LlmCfg, parse_llm
from test_llmlink_core import LABELS, SCHEMA, T1, T2, label, make_ref, verdict


def vs(model: str, n: int = 3):
    out = []
    for i in range(n):
        v = verdict(f"t{i}", T1, 0.95)
        v["model"] = model
        out.append(v)
    return out


def labels_for(verdicts, true=T1):
    return {v["id"]: label(v["id"], true) for v in verdicts}


def test_the_report_records_and_states_the_model_of_every_number():
    v = vs("model-A")
    rep = calibrate.score(labels_for(v), v, [], [], 0.9, configured_threshold=0.9, threshold_model="model-A")
    assert rep["model"] == "model-A" and rep["configured"] == {"threshold": 0.9, "threshold_model": "model-A", "applies_to_these_verdicts": True}
    text = calibrate.render(rep)
    assert "**Model: model-A.** Every number below belongs to this model only" in text and "is bound to model" not in text


def test_a_threshold_calibrated_for_another_model_is_reported_as_not_applied():
    v = vs("model-B")
    rep = calibrate.score(labels_for(v), v, [], [], 0.9, configured_threshold=0.9, threshold_model="model-A")
    assert rep["model"] == "model-B" and rep["configured"]["applies_to_these_verdicts"] is False
    text = calibrate.render(rep)
    assert "bound to model model-A" in text and "not applied to these verdicts" in text and "**Model: model-B.**" in text


def test_an_unbound_threshold_is_said_to_be_unbound():
    v = vs("model-A")
    text = calibrate.render(calibrate.score(labels_for(v), v, [], [], 0.9, configured_threshold=0.9))
    assert "not bound to a model" in text


def test_verdicts_of_several_models_cannot_be_calibrated_together():
    v = vs("model-A", 2) + vs("model-B", 1)
    with pytest.raises(calibrate.LabelError, match=r"more than one model \(model-A, model-B\)"):
        calibrate.score(labels_for(v), v, [], [])


def test_the_threshold_is_not_applied_to_another_models_picks():
    a, b = verdict("a", T1, 0.99), verdict("b", T1, 0.99)
    a["model"], b["model"] = "model-A", "model-B"
    assert queue.bucket_of(a, 0.9) is None and queue.bucket_of(b, 0.9) is None                    # unbound: as before
    assert queue.bucket_of(a, 0.9, "model-A") is None and queue.bucket_of(b, 0.9, "model-A") == "uncalibrated"
    # only candidate picks are affected: none, ambiguous and errors keep their own buckets
    n = verdict("n", "none", 0.7)
    n["model"] = "model-B"
    assert queue.bucket_of(n, 0.9, "model-A") == "none"


def test_apply_and_build_load_only_the_calibrated_models_picks_and_queue_the_rest():
    a, b = verdict("a", T1, 0.99), verdict("b", T1, 0.99, cands=(T1, T2))
    a["model"], b["model"] = "model-A", "model-B"
    b["from"] = "ibatis:A.B"
    cfg = LlmCfg(threshold=0.9, threshold_model="model-A")
    edges, rep = loading.desired_edges([a, b], [], cfg, LABELS, SCHEMA)
    assert rep["auto_loaded"] == 1 and rep["queued_uncalibrated"] == 1 and [e["model"] for e in edges] == ["model-A"]
    edges, rep = loading.desired_edges([a, b], [], LlmCfg(threshold=0.9, threshold_model="model-B"), LABELS, SCHEMA)
    assert [e["model"] for e in edges] == ["model-B"] and rep["queued_uncalibrated"] == 1
    # a reviewer's approval is a person's decision and is not affected by the binding
    approval = {"ref": b["id"], "action": "approve", "candidate": T1, "to": T1, "from": b["from"], "family": "sql", "model": "model-B", "prompt_version": "p"}
    edges, rep = loading.desired_edges([a, b], [approval], cfg, LABELS, SCHEMA)
    assert rep["approved_loaded"] == 1


def test_the_uncalibrated_picks_are_in_the_review_queue():
    a = verdict("a", T1, 0.99)
    a["model"] = "model-B"
    q = queue.queue_entries([a], [], LlmCfg(threshold_model="model-A"))
    assert [e["bucket"] for e in q] == ["uncalibrated"] and q[0]["model"] == "model-B"
    md = queue.render_markdown(q, 0, LlmCfg(threshold_model="model-A"))
    assert "## uncalibrated (1)" in md and "llm.threshold_model" in md


def test_the_configuration_keys_parse_and_validate():
    errs: list[str] = []
    cfg = parse_llm({"provider": "claude", "threshold_model": "m-1", "model_selection": "pinned", "concurrency": 3, "max_calls": 10,
                     "max_output_tokens_total": 5000, "live": True}, errs)
    assert errs == [] and cfg.threshold_model == "m-1" and cfg.model_selection == "pinned" and cfg.concurrency == 3 and cfg.live
    for raw, fragment in [({"model_selection": "guess"}, "must be one of ['auto', 'pinned']"), ({"concurrency": 9}, "$.llm.concurrency"),
                          ({"concurrency": 0}, "$.llm.concurrency"), ({"live": True}, "needs both spending caps"),
                          ({"live": True, "max_calls": 5}, "needs both spending caps"), ({"max_calls": 0}, "positive integer or null"),
                          ({"max_calls": True}, "positive integer or null"), ({"api_key_env": ""}, "non-empty string or null"),
                          ({"provider": "claude", "org": "acme"}, "applies to provider 'copilot' only"),
                          ({"provider": "copilot", "org": "acme", "base_url": "https://h.example.internal"}, "cannot be combined with llm.base_url"),
                          ({"provider": "copilot", "org": "a/b"}, "GitHub organisation name"), ({"provider": "some-vendor"}, "$.llm.provider"),
                          ({"timeout_seconds": 0}, "$.llm.timeout_seconds"), ({"max_retries": 11}, "$.llm.max_retries"),
                          ({"models_file": 5}, "non-empty string or null")]:
        errs = []
        parse_llm(raw, errs)
        assert any(fragment in e for e in errs), (raw, errs)
    assert LlmCfg().model_selection == "auto" and LlmCfg().concurrency == 1 and LlmCfg().max_retries == 3
    errs = []
    parse_llm({"provider": "copilot", "org": "acme-corp", "api_key_env": "MY_TOKEN"}, errs)
    assert errs == []


def test_the_calibration_report_file_of_the_cli_carries_the_model(tmp_path):
    """The JSON report round-trips the model (it is written by `llm calibrate`; see the e2e test for the command itself)."""
    v = vs("model-A")
    rep = calibrate.score(labels_for(v), v, [], [], 0.9, 0.9, "model-A")
    assert json.loads(json.dumps(rep))["model"] == "model-A"
