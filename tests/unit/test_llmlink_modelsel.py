"""Phase 9b, units: the models file and the two model-selection modes, against the loopback fake server (no real network).

pinned (the file), auto with a catalog, auto without a catalog, auto with a hallucinated model id, auto with no selector, the recorded choice and its
replay (no second call), `--refresh`, what the selection call may contain (never repository content), and the budget counting the selection calls.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fake_llm_server import FakeLlm, Reply, user_content
from legacy_graph.llmlink import adjudicate as adj
from legacy_graph.llmlink import modelsel, providers
from legacy_graph.llmlink.settings import LlmCfg
from legacy_graph.llmlink.transport import Transport
from test_llmlink_core import T1, T2, cand, item, make_ref

KEY = "sk-planted-selection-key"
ENV = {"LLM_API_KEY": KEY}
ROOT = Path(__file__).resolve().parents[2]
MARKER = "dbo.SECRET_CUSTOMER_LEDGER_9f3"


def write_models(tmp_path: Path, selector="sel-model", task="task-model", name="llm-models.json") -> Path:
    prov: dict = {}
    if selector:
        prov["selector"] = selector
    if task:
        prov["tasks"] = {"adjudicate": task}
    p = tmp_path / name
    p.write_text(json.dumps({"version": 1, "providers": {"openai-compatible": prov}}), encoding="utf-8")
    return p


def its():
    return [item(make_ref(f"{MARKER}{i}"), [cand(T1), cand(T2, "Orders_History")]) for i in range(4)]


class Env:
    def __init__(self, srv, tmp_path, **kw):
        self.srv, self.tmp = srv, tmp_path
        self.cfg = LlmCfg(provider="openai-compatible", base_url=srv.url, live=True, max_calls=50, max_output_tokens_total=50000, **kw)
        self.config_path = tmp_path / "config.json"

    def session(self):
        return providers.open_session(self.cfg, self.tmp, env=ENV, transport=Transport(timeout=5), sleep=lambda s: None)

    def resolve(self, refresh=False, session=None, now=None):
        return modelsel.resolve_model(self.cfg, self.config_path, self.tmp, session or self.session(), items=its(), refresh=refresh, now=now)


CATALOG = {"data": [{"id": "sel-model", "context_length": 128000}, {"id": "task-model", "context_length": 32000}, {"id": "big-model", "context_length": 1000000}]}


@pytest.fixture
def srv():
    with FakeLlm("openai") as s:
        yield s


# ------------------------------------------------------------------------------------------------------------------ the models file
def test_the_shipped_example_is_valid_in_shape_but_refused_until_the_owner_replaces_the_placeholders():
    path = ROOT / "docs" / "examples" / "llm-models.json"
    with pytest.raises(modelsel.ModelSelectionError) as e:
        modelsel.load_models_file(path)
    assert "is a placeholder" in str(e.value) and "$.providers.claude.selector" in str(e.value) and "$.providers.anthropic-compatible.tasks.adjudicate" in str(e.value)
    mf = modelsel.load_models_file(path, allow_placeholders=True)
    assert {"claude", "openai-compatible", "anthropic-compatible"} == set(mf.providers) and mf.providers["claude"].selector.startswith(modelsel.PLACEHOLDER_PREFIX)
    assert set(mf.providers["claude"].tasks) == {"adjudicate"}


@pytest.mark.parametrize("doc,fragment", [
    ({"version": 1, "providers": {"claude": {"selector": "a", "tasks": {}}}, "extra": 1}, "$: unknown key 'extra'"),
    ({"version": 1, "providers": {"claude": {"selector": "a", "extra": 1}}}, "$.providers.claude: unknown key 'extra'"),
    ({"version": 1, "providers": {"claude": {"selector": "", "tasks": {}}}}, "$.providers.claude.selector: must be a non-empty model id"),
    ({"version": 1, "providers": {"claude": {"selector": "   "}}}, "must be a non-empty model id"),
    ({"version": 1, "providers": {"claude": {"tasks": {"adjudicate": ""}}}}, "$.providers.claude.tasks.adjudicate: must be a non-empty model id"),
    ({"version": 1, "providers": {"claude": {"tasks": {"adjudicate": 5}}}}, "must be a non-empty model id"),
    ({"version": 1, "providers": {"claude": {"tasks": {"summarise": "m"}}}}, "unknown task 'summarise'"),
    ({"version": 1, "providers": {"acme": {"selector": "m"}}}, "unknown provider"),
    ({"version": 2, "providers": {"claude": {"selector": "m"}}}, "$.version: must be 1"),
    ({"version": 1, "providers": {}}, "non-empty object"),
    ({"version": 1}, "non-empty object"),
])
def test_the_loader_refuses_unknown_keys_and_empty_ids(tmp_path, doc, fragment):
    p = tmp_path / "m.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(modelsel.ModelSelectionError) as e:
        modelsel.load_models_file(p)
    assert fragment in str(e.value)


def test_a_models_file_naming_copilot_is_refused_with_the_reason(tmp_path):
    p = tmp_path / "m.json"
    p.write_text(json.dumps({"version": 1, "providers": {"copilot": {"selector": "a/b", "tasks": {"adjudicate": "a/c"}}}}), encoding="utf-8")
    with pytest.raises(modelsel.ModelSelectionError) as e:
        modelsel.load_models_file(p)
    msg = str(e.value)
    assert "$.providers.copilot: 'copilot' is not a provider" in msg and "GitHub Models was retired on 2026-07-30" in msg
    assert "supported only as an MCP client of `legacy-graph mcp`" in msg and "designs/agent-baseline.md" in msg


def test_a_missing_or_malformed_models_file(tmp_path):
    with pytest.raises(modelsel.ModelSelectionError, match="models file not found"):
        modelsel.load_models_file(tmp_path / "nope.json")
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    with pytest.raises(modelsel.ModelSelectionError, match="is not valid JSON"):
        modelsel.load_models_file(tmp_path / "bad.json")


def test_the_models_file_default_is_next_to_the_config(tmp_path):
    cfg = LlmCfg()
    assert modelsel.models_file_path(cfg, tmp_path / "sub" / "config.json") == tmp_path / "sub" / "llm-models.json"
    assert modelsel.models_file_path(LlmCfg(models_file="m/x.json"), tmp_path / "c.json") == tmp_path / "m" / "x.json"


# ------------------------------------------------------------------------------------------------------------------ pinned
def test_pinned_mode_uses_the_file_and_makes_no_call(srv, tmp_path):
    write_models(tmp_path)
    e = Env(srv, tmp_path, model_selection="pinned")
    c = modelsel.resolve_model(e.cfg, e.config_path, tmp_path, None, items=its())
    assert (c.model, c.mode, c.source) == ("task-model", "pinned", "pinned-file") and srv.connections == 0
    assert not modelsel.choice_path(tmp_path).exists()


def test_pinned_mode_without_a_task_model_is_a_configuration_error(srv, tmp_path):
    write_models(tmp_path, task=None)
    e = Env(srv, tmp_path, model_selection="pinned")
    with pytest.raises(modelsel.ModelSelectionError, match="has no model for provider 'openai-compatible', task 'adjudicate'"):
        modelsel.resolve_model(e.cfg, e.config_path, tmp_path, None)


def test_a_provider_missing_from_the_file_is_an_error(srv, tmp_path):
    (tmp_path / "llm-models.json").write_text(json.dumps({"version": 1, "providers": {"claude": {"selector": "m"}}}), encoding="utf-8")
    with pytest.raises(modelsel.ModelSelectionError, match="has no entry for provider 'openai-compatible'"):
        Env(srv, tmp_path).resolve()


def test_the_model_a_run_uses_is_the_chosen_one_everywhere(srv, tmp_path):
    write_models(tmp_path)
    e = Env(srv, tmp_path, model_selection="pinned")
    model = modelsel.resolve_model(e.cfg, e.config_path, tmp_path, None).model
    a = providers.HttpAdjudicator(e.session(), model)
    verdicts, _ = adj.adjudicate_items(its()[:1], a, tmp_path / "cache")
    assert verdicts[0]["model"] == "task-model" and srv.chats()[0].json()["model"] == "task-model"
    key = adj.cache_key("task-model", adj.build_request(its()[0]["reference"], its()[0]["candidates"]))
    assert (tmp_path / "cache" / f"{key}.json").is_file()                                                     # the chosen id is in the cache key


# ------------------------------------------------------------------------------------------------------------------ auto
def test_auto_with_a_catalog_asks_the_selector_validates_and_records(srv, tmp_path):
    write_models(tmp_path)
    srv.models_reply = Reply(200, CATALOG)
    srv.select_model, srv.select_reason = "big-model", "largest context window"
    e = Env(srv, tmp_path)
    c = e.resolve(now=lambda: __import__("datetime").datetime(2026, 11, 1, 12, 0, 0, tzinfo=__import__("datetime").timezone.utc))
    assert (c.model, c.mode, c.source) == ("big-model", "auto", "selector")
    rec = json.loads(modelsel.choice_path(tmp_path).read_text(encoding="utf-8"))["choices"][0]
    assert rec["provider"] == "openai-compatible" and rec["task"] == "adjudicate" and rec["model"] == "big-model" and rec["reason"] == "largest context window"
    assert rec["selector"] == "sel-model" and rec["catalog_source"] == "api" and rec["catalog_size"] == 3 and len(rec["catalog_hash"]) == 64
    assert rec["prompt_version"] == modelsel.SELECTION_PROMPT_VERSION and rec["chosen_at"] == "2026-11-01T12:00:00Z" and rec["source"] == "selector"
    # the selection call went to the selector model and carries the descriptor and the catalog entries (id and the metadata the API gave), nothing else
    sel = [s for s in srv.chats()][0]
    assert sel.json()["model"] == "sel-model"
    req = user_content(sel)
    assert set(req) == {"schema", "prompt_version", "temperature", "instructions", "task", "catalog", "choices", "response_schema"}
    assert req["task"]["task"] == "adjudicate" and req["task"]["requests"] == 4 and req["task"]["strict_json"] is True and req["task"]["required_output_tokens"] == 512
    assert set(req["task"]) == {"task", "requests", "p95_request_chars", "required_output_tokens", "strict_json"} and req["task"]["p95_request_chars"] > 500
    assert req["catalog"] == [{"id": "big-model", "context_window": 1000000}, {"id": "sel-model", "context_window": 128000}, {"id": "task-model", "context_window": 32000}]
    assert req["choices"] == ["big-model", "sel-model", "task-model"]


def test_the_selection_call_never_carries_repository_content(srv, tmp_path):
    write_models(tmp_path)
    srv.models_reply = Reply(200, CATALOG)
    Env(srv, tmp_path).resolve()
    sent = b"".join(s.body for s in srv.chats())
    assert sent and MARKER.encode() not in sent and b"Orders_History" not in sent and T1.encode() not in sent and b"r/y.sql" not in sent
    # the adjudication request, in contrast, does carry the identifiers (sanity: the marker is detectable)
    srv.seen.clear()
    providers.HttpAdjudicator(Env(srv, tmp_path).session(), "m").adjudicate(adj.build_request(its()[0]["reference"], its()[0]["candidates"]))
    assert MARKER.encode() in srv.chats()[0].body


def test_the_selection_allow_list_refuses_other_fields():
    good = modelsel.build_selection_request(modelsel.task_descriptor("adjudicate", its(), 512), [{"id": "m", "context_window": 10}])
    modelsel.check_selection_allowed(good)
    for mutate in (lambda r: r.update(code="x"), lambda r: r["task"].update(source="SELECT 1"), lambda r: r["catalog"][0].update(blob={"a": 1}),
                   lambda r: r["catalog"][0].update(flag=True)):
        bad = json.loads(json.dumps(good))
        mutate(bad)
        with pytest.raises(adj.RequestNotAllowed):
            modelsel.check_selection_allowed(bad)


def test_the_choice_is_replayed_and_never_made_again(srv, tmp_path):
    write_models(tmp_path)
    srv.models_reply = Reply(200, CATALOG)
    srv.select_model = "big-model"
    first = Env(srv, tmp_path).resolve()
    count, conns = len(srv.seen), srv.connections
    srv.select_model = "task-model"                                           # a different answer would be given now: it must not be asked
    for _ in range(3):
        again = Env(srv, tmp_path).resolve()
        assert (again.model, again.source) == ("big-model", "replayed") and again.record == first.record
    assert len(srv.seen) == count and srv.connections == conns                  # no call at all, not even a listing


def test_refresh_chooses_again_and_replaces_the_record(srv, tmp_path):
    write_models(tmp_path)
    srv.models_reply = Reply(200, CATALOG)
    srv.select_model = "big-model"
    Env(srv, tmp_path).resolve()
    srv.select_model = "task-model"
    c = Env(srv, tmp_path).resolve(refresh=True)
    assert (c.model, c.source) == ("task-model", "selector")
    recs = json.loads(modelsel.choice_path(tmp_path).read_text(encoding="utf-8"))["choices"]
    assert len(recs) == 1 and recs[0]["model"] == "task-model"
    assert Env(srv, tmp_path).resolve().model == "task-model"


def test_auto_without_a_catalog_uses_the_pinned_file_ids_and_says_so(srv, tmp_path):
    write_models(tmp_path)
    srv.models_reply = None                                                   # 404 on the listing
    srv.select_model = "task-model"
    c = Env(srv, tmp_path).resolve()
    assert c.model == "task-model" and c.source == "selector" and any("no model listing" in n for n in c.notes)
    assert c.record["catalog_source"] == "pinned-file" and c.record["catalog_size"] == 2
    assert user_content(srv.chats()[0])["choices"] == ["sel-model", "task-model"]


def test_a_hallucinated_model_id_is_rejected_and_falls_back_to_the_pinned_task_model(srv, tmp_path):
    write_models(tmp_path)
    srv.models_reply = Reply(200, CATALOG)
    srv.select_model = "vendor/model-that-does-not-exist"
    c = Env(srv, tmp_path).resolve()
    assert c.model == "task-model" and c.source == "pinned-fallback" and any("rejected" in n for n in c.notes)
    assert "is not in the catalog" in c.record["rejected"] and c.record["source"] == "pinned-fallback"
    assert Env(srv, tmp_path).resolve().model == "task-model"                  # and that is what is replayed


def test_a_hallucinated_id_without_a_pinned_task_model_fails_closed(srv, tmp_path):
    write_models(tmp_path, task=None)
    srv.models_reply = Reply(200, CATALOG)
    srv.select_model = "invented"
    with pytest.raises(modelsel.ModelSelectionError, match="failing closed"):
        Env(srv, tmp_path).resolve()
    assert not modelsel.choice_path(tmp_path).exists()


@pytest.mark.parametrize("answer", ["not json", json.dumps({"model": "big-model"}), json.dumps({"model": "big-model", "reason": "r", "x": 1}),
                                    json.dumps({"model": 5, "reason": "r"})])
def test_an_unusable_selector_answer_falls_back_too(srv, tmp_path, answer):
    from fake_llm_server import wrap
    write_models(tmp_path)
    srv.models_reply = Reply(200, CATALOG)
    srv.chat_replies.append(Reply(200, wrap("openai", answer)))
    c = Env(srv, tmp_path).resolve()
    assert c.model == "task-model" and c.source == "pinned-fallback"


def test_auto_with_no_selector_is_a_configuration_error_and_sends_nothing(srv, tmp_path):
    write_models(tmp_path, selector=None)
    with pytest.raises(modelsel.ModelSelectionError, match="has no selector for provider 'openai-compatible'"):
        Env(srv, tmp_path).resolve()
    assert srv.connections == 0 and not modelsel.choice_path(tmp_path).exists()


def test_a_bad_key_during_selection_stops(srv, tmp_path):
    write_models(tmp_path)
    srv.models_reply = Reply(401, {"error": {"message": "no"}})
    with pytest.raises(adj.FatalProviderError):
        Env(srv, tmp_path).resolve()


def test_selection_calls_count_against_the_budget(srv, tmp_path):
    write_models(tmp_path)
    srv.models_reply = Reply(200, CATALOG)
    e = Env(srv, tmp_path)
    e.cfg = LlmCfg(provider="openai-compatible", base_url=srv.url, live=True, max_calls=1, max_output_tokens_total=50000)     # the listing uses the one call
    with pytest.raises(adj.BudgetExhausted, match="max_calls"):
        e.resolve()
    assert len(srv.chats()) == 0 and not modelsel.choice_path(tmp_path).exists()


def test_a_choice_for_another_provider_is_not_replayed(srv, tmp_path):
    write_models(tmp_path)
    modelsel.save_choice(tmp_path, {"provider": "claude", "task": "adjudicate", "model": "claude-x", "reason": "r"})
    srv.models_reply = Reply(200, CATALOG)
    srv.select_model = "big-model"
    assert Env(srv, tmp_path).resolve().model == "big-model"
    assert {c["provider"] for c in modelsel.load_choices(tmp_path)} == {"claude", "openai-compatible"}


def test_a_damaged_choice_file_is_reported(srv, tmp_path):
    write_models(tmp_path)
    modelsel.choice_path(tmp_path).parent.mkdir(parents=True)
    modelsel.choice_path(tmp_path).write_text("{oops", encoding="utf-8")
    with pytest.raises(modelsel.ModelSelectionError, match="is not valid JSON"):
        Env(srv, tmp_path).resolve()


def test_p95_of_the_request_sizes():
    d = modelsel.task_descriptor("adjudicate", its(), 300)
    sizes = sorted(len(json.dumps(adj.build_request(i["reference"], i["candidates"]), sort_keys=True, ensure_ascii=False, separators=(",", ":"))) for i in its())
    assert d == {"task": "adjudicate", "requests": 4, "p95_request_chars": sizes[-1], "required_output_tokens": 300, "strict_json": True}
    assert modelsel.task_descriptor("adjudicate", [], 300)["p95_request_chars"] == 0
