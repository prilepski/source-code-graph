"""Phase 9b, end to end: the whole `llm` command group on the two-repository fixture, with a REAL provider configuration pointed at the loopback fake
server (tests/fake_llm_server.py). No real network: the only address is 127.0.0.1 on a port the fake chose.

Covered through the command line: the live gate (nothing connects without llm.live, both caps and the key), a full run with the openai and the anthropic
wire, the budget stop (exit 3) and the resume from the cache, model selection (pinned; auto with a catalog; replay on the next run; `--refresh`), the
key never reaching a file or stderr, and a calibration that belongs to one model.

SYNTHETIC fixture, AI-made labels: this shows the tooling works, not how accurate any model is.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fake_llm_server import FakeLlm, Reply
from legacy_graph import cli
from legacy_graph.llmlink import modelsel
from legacy_graph.llmlink.model import read_jsonl_list
from legacy_graph.llmlink.settings import llm_dir
from test_llmlink_pipeline import Work, base, work                                       # noqa: F401  (the built fixture graph and a private copy of it)

KEY = "sk-planted-e2e-5d2a91-must-never-leak"
LABELS = Path(__file__).resolve().parents[1] / "llm-eval" / "labels.jsonl"


def write_models(root: Path, provider: str, selector="sel-model", task="task-a") -> None:
    prov = {"selector": selector, "tasks": {"adjudicate": task}} if selector else {"tasks": {"adjudicate": task}}
    (root / "llm-models.json").write_text(json.dumps({"version": 1, "providers": {provider: prov}}), encoding="utf-8")


def live_llm(srv, provider="openai-compatible", **kw) -> dict:
    d = {"enabled": True, "provider": provider, "base_url": srv.url, "live": True, "max_calls": 500, "max_output_tokens_total": 500000,
         "model_selection": "pinned", "max_retries": 1}
    d.update(kw)
    return d


def main(work, *argv) -> int:
    return cli.main(["llm", *argv, "--config", str(work.config_path)])


@pytest.fixture(params=[("openai-compatible", "openai"), ("anthropic-compatible", "anthropic")], ids=["openai", "anthropic"])
def srv(request):
    with FakeLlm(request.param[1]) as s:
        s.provider = request.param[0]
        yield s


@pytest.fixture(autouse=True)
def key_in_environment(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)


def prepare(work, srv, **kw):
    write_models(work.root, srv.provider)
    work.set_llm(live_llm(srv, srv.provider, **kw))
    assert main(work, "extract") == 0 and main(work, "candidates") == 0


def test_the_live_gate_through_the_command_line_nothing_connects(work, srv, monkeypatch, capsys):
    write_models(work.root, srv.provider)
    for llm, env_unset, fragment in (({"live": False}, False, "llm.live is not true"), ({"live": False, "max_calls": None}, False, "spending caps"),
                                     ({"live": False, "max_output_tokens_total": None}, False, "spending caps"), ({}, True, "LLM_API_KEY is not set")):
        base_cfg = live_llm(srv, srv.provider)
        base_cfg.update(llm)
        base_cfg = {k: v for k, v in base_cfg.items() if v is not None}
        work.set_llm(base_cfg)
        if env_unset:
            monkeypatch.delenv("LLM_API_KEY")
        assert main(work, "extract") == 0 and main(work, "candidates") == 0
        capsys.readouterr()
        assert main(work, "adjudicate") == 1
        err = capsys.readouterr().err
        assert "cannot adjudicate: no call is made" in err and fragment in err
        work.set_llm({**base_cfg, "model_selection": "auto"})                              # a model choice is a call too: the same gate
        write_models(work.root, srv.provider)
        assert main(work, "choose-model") == 1 and "no call is made" in capsys.readouterr().err
        assert srv.connections == 0 and srv.seen == []
        monkeypatch.setenv("LLM_API_KEY", KEY)


def test_live_without_both_caps_is_refused_when_the_configuration_is_read(work, srv):
    from legacy_graph.config import ConfigError
    with pytest.raises(ConfigError, match="live: true needs both spending caps"):
        work.set_llm({k: v for k, v in live_llm(srv, srv.provider).items() if k != "max_calls"})
    with pytest.raises(ConfigError, match="live: true needs both spending caps"):
        work.set_llm({k: v for k, v in live_llm(srv, srv.provider).items() if k != "max_output_tokens_total"})
    assert srv.connections == 0


def test_a_full_run_builds_verdicts_edges_a_call_log_and_never_writes_the_key(work, srv, capsys):
    prepare(work, srv)
    capsys.readouterr()
    assert main(work, "adjudicate") == 0
    out = capsys.readouterr()
    res = json.loads(out.out)
    assert res["model"] == "task-a" and res["calls"] == res["requests"] == len(srv.chats()) and res["errors"] == 0 and res["budget"]["calls"] == res["calls"]
    assert res["model_choice"]["mode"] == "pinned" and "warning" in res and "llm.threshold_model is not set" in res["warning"]
    verdicts = read_jsonl_list(llm_dir(work.out) / "verdicts.jsonl")
    assert {v["model"] for v in verdicts} == {"task-a"} and all(v["status"] == "ok" for v in verdicts)
    calls = read_jsonl_list(llm_dir(work.out) / "calls.jsonl")
    assert len(calls) == len(srv.chats()) and {c["provider"] for c in calls} == {srv.provider} and {c["model"] for c in calls} == {"task-a"}
    # the same run again is free: the cache answers every request
    before = len(srv.chats())
    assert main(work, "adjudicate") == 0 and len(srv.chats()) == before
    # loading uses the chosen model name on the edge
    assert main(work, "apply") == 0
    edges = work.edges()
    assert edges and {e["model"] for e in edges} == {"task-a"}
    # the key is nowhere: not in the output directory, the configuration, the models file, stdout or stderr
    for path in work.root.rglob("*"):
        if path.is_file() and ".venv" not in path.parts and path.suffix != ".sqlite":
            assert KEY.encode() not in path.read_bytes(), path
    import sqlite3
    con = sqlite3.connect(work.out / "db" / "codegraph.sqlite")
    try:
        assert not any(KEY in str(row) for t in ("meta", "models") for row in con.execute(f"SELECT * FROM {t}"))
    finally:
        con.close()
    captured = capsys.readouterr()
    assert KEY not in captured.out and KEY not in captured.err


def test_requests_on_the_wire_are_exactly_the_stage_one_schema(work, srv):
    prepare(work, srv)
    assert main(work, "adjudicate") == 0
    allowed = {"schema", "prompt_version", "temperature", "instructions", "reference", "candidates", "choices", "response_schema"}
    for s in srv.chats():
        content = json.loads(s.json()["messages"][0]["content"])
        assert set(content) == allowed and set(s.json()) == {"model", "messages", "max_tokens", "temperature"}
        assert set(content["reference"]) <= {"id", "kind", "family", "text", "file", "line", "source", "snippet"}
        assert all(set(c) == {"id", "label", "name", "solution", "file", "line", "reasons", "corroboration"} for c in content["candidates"])


def test_the_budget_stops_the_run_with_exit_3_and_a_rerun_resumes_from_the_cache(work, srv, capsys):
    prepare(work, srv, max_calls=5)
    capsys.readouterr()
    assert main(work, "adjudicate") == 3
    out = capsys.readouterr()
    res = json.loads(out.out)
    assert res["calls"] == 5 and res["not_run"] == res["requests"] - 5 and "llm.max_calls (5)" in res["stopped"]
    assert "stopped: budget cap reached" in out.err and "rerunning the same command" in out.err
    assert len(read_jsonl_list(llm_dir(work.out) / "verdicts.jsonl")) == 5 and json.loads((llm_dir(work.out) / "state.json").read_text(encoding="utf-8"))["adjudicate"]["complete"] is False
    total = res["requests"]
    work.set_llm(live_llm(srv, srv.provider, max_calls=500))                               # the owner raises the cap
    assert main(work, "adjudicate") == 0
    res2 = json.loads(capsys.readouterr().out)
    assert res2["cache_hits"] == 5 and res2["calls"] == total - 5 and len(srv.chats()) == total
    assert len(read_jsonl_list(llm_dir(work.out) / "verdicts.jsonl")) == total


def test_a_401_stops_the_run_with_a_clear_message_and_exit_1(work, srv, capsys):
    prepare(work, srv)
    srv.chat_replies.append(Reply(401, {"error": {"message": f"bad key {KEY}"}}))
    capsys.readouterr()
    assert main(work, "adjudicate") == 1
    err = capsys.readouterr().err
    assert "authentication failed (HTTP 401)" in err and "LLM_API_KEY" in err and KEY not in err and len(srv.chats()) == 1


# ------------------------------------------------------------------------------------------------------------------- model selection
def test_auto_selection_chooses_once_records_and_replays_and_refresh_chooses_again(work, srv, capsys):
    srv.models_reply = Reply(200, {"data": [{"id": "sel-model"}, {"id": "task-a", "context_length": 8000}, {"id": "model-big", "context_length": 200000}]}) \
        if srv.wire == "openai" else Reply(200, {"data": [{"id": "sel-model"}, {"id": "task-a", "max_input_tokens": 8000}, {"id": "model-big", "max_input_tokens": 200000}],
                                                    "has_more": False, "last_id": "model-big"})
    srv.select_model = "model-big"
    prepare(work, srv, model_selection="auto")
    capsys.readouterr()
    assert main(work, "choose-model") == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["model"] == "model-big" and rec["source"] == "selector" and rec["record"]["catalog_source"] == "api"
    stored = json.loads(modelsel.choice_path(work.out).read_text(encoding="utf-8"))["choices"]
    assert stored[0]["model"] == "model-big" and stored[0]["selector"] == "sel-model"
    selects = [s for s in srv.chats() if s.json()["model"] == "sel-model"]
    assert len(selects) == 1
    # the run uses the chosen model; asking for the choice again, and running again, make no selection call
    assert main(work, "adjudicate") == 0
    assert {v["model"] for v in read_jsonl_list(llm_dir(work.out) / "verdicts.jsonl")} == {"model-big"}
    assert main(work, "choose-model") == 0
    assert len([s for s in srv.chats() if s.json()["model"] == "sel-model"]) == 1
    srv.select_model = "task-a"
    assert main(work, "choose-model", "--refresh") == 0
    assert json.loads(modelsel.choice_path(work.out).read_text(encoding="utf-8"))["choices"][0]["model"] == "task-a"
    assert len([s for s in srv.chats() if s.json()["model"] == "sel-model"]) == 2


def test_choose_model_shows_a_recorded_choice_without_the_gate(work, srv, monkeypatch, capsys):
    prepare(work, srv, model_selection="auto")
    modelsel.save_choice(work.out, {"provider": srv.provider, "task": "adjudicate", "model": "recorded-1", "reason": "r"})
    monkeypatch.delenv("LLM_API_KEY")                                                     # no key, no live needed to SHOW a replayed choice
    capsys.readouterr()
    assert main(work, "choose-model") == 0
    assert json.loads(capsys.readouterr().out)["source"] == "replayed" and srv.connections == 0


def test_a_cap_used_up_by_the_model_choice_is_exit_3_with_nothing_adjudicated(work, srv, capsys):
    srv.models_reply = Reply(200, {"data": [{"id": "sel-model"}, {"id": "task-a"}], "has_more": False})
    prepare(work, srv, model_selection="auto", max_calls=1)                                   # the listing is the one call
    capsys.readouterr()
    assert main(work, "adjudicate") == 3
    assert "Nothing was adjudicated" in capsys.readouterr().err and len(srv.chats()) == 0
    assert not modelsel.choice_path(work.out).exists()


def test_auto_with_no_selector_is_a_configuration_error_exit_2(work, srv, capsys):
    write_models(work.root, srv.provider, selector=None)
    work.set_llm(live_llm(srv, srv.provider, model_selection="auto"))
    assert main(work, "extract") == 0 and main(work, "candidates") == 0
    capsys.readouterr()
    assert main(work, "adjudicate") == 2
    assert "has no selector for provider" in capsys.readouterr().err and srv.connections == 0


# ------------------------------------------------------------------------------------------------------------------- one model, one calibration
def test_a_threshold_calibrated_for_one_model_is_not_applied_to_another(work, srv, capsys):
    prepare(work, srv, threshold_model="task-a")
    assert main(work, "adjudicate") == 0
    assert main(work, "apply") == 0
    capsys.readouterr()
    auto_a = [e for e in work.edges() if e["producer"] == "llm-linker@1"]
    assert auto_a and {e["model"] for e in auto_a} == {"task-a"}
    assert main(work, "calibrate", "--labels", str(LABELS)) == 0
    cal = json.loads((work.out / "reports" / "llm-calibration.json").read_text(encoding="utf-8"))
    assert cal["model"] == "task-a" and cal["configured"]["applies_to_these_verdicts"] is True
    assert "**Model: task-a.**" in (work.out / "reports" / "llm-calibration.md").read_text(encoding="utf-8")
    # the owner switches the task model; the threshold stays bound to task-a
    write_models(work.root, srv.provider, task="task-b")
    assert main(work, "adjudicate") == 0
    capsys.readouterr()
    assert main(work, "apply") == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["verdict_models"] == ["task-b"] and applied.get("auto_loaded", 0) == 0 and applied["queued_uncalibrated"] > 0
    assert [e for e in work.edges() if e["producer"] == "llm-linker@1"] == []
    q = read_jsonl_list(work.out / "reports" / "review" / "queue.jsonl")
    assert {e["bucket"] for e in q} >= {"uncalibrated"} and {e["model"] for e in q} == {"task-b"}
    assert main(work, "calibrate", "--labels", str(LABELS)) == 0
    cal = json.loads((work.out / "reports" / "llm-calibration.json").read_text(encoding="utf-8"))
    assert cal["model"] == "task-b" and cal["configured"]["applies_to_these_verdicts"] is False
    assert "not applied to these verdicts" in (work.out / "reports" / "llm-calibration.md").read_text(encoding="utf-8")
