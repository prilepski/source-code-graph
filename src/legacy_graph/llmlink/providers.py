"""Providers (Phase 9b): one `Adjudicator` implementation over two wire protocols, with presets.

    claude                 anthropic wire   https://api.anthropic.com                      key ANTHROPIC_API_KEY
    copilot                openai wire      https://models.github.ai/inference             key GITHUB_TOKEN   (GitHub Models; see RETIRED_NOTE)
    openai-compatible      openai wire      llm.base_url (required)                        key LLM_API_KEY
    anthropic-compatible   anthropic wire   llm.base_url (required)                        key LLM_API_KEY

No SDK, no provider-specific feature: no tool calling, no JSON mode, no structured-output flag. The user message is the canonical JSON of the
stage-1 request (checked against the allow-list `adjudicate.check_request_allowed` first), the model is asked in the instructions to answer with a
JSON object, and `adjudicate.validate_response` is the only trust boundary: an answer that does not validate is an error record, never repaired.

The live gate (`check_live_gate`) runs before a session exists, so before anything can connect: `llm.live` true, both caps (`max_calls`,
`max_output_tokens_total`), and the API key in the environment variable. The key is read from the environment only, kept in memory, sent in one
header, and scrubbed from every error text; it is never written anywhere (calls.jsonl has no headers and no bodies).
"""
from __future__ import annotations

import email.utils
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .adjudicate import (Adjudicator, AdjudicatorError, BudgetExhausted, FatalProviderError, LiveGateError, check_request_allowed)
from .model import canonical, sha
from .settings import COMPATIBLE, LlmCfg, llm_dir
from .transport import Response, Transport, TransportError

ANTHROPIC_VERSION = "2023-06-01"
GITHUB_API_VERSION = "2022-11-28"
MAX_RETRY_AFTER_SECONDS = 120
BACKOFF_BASE_SECONDS, BACKOFF_CAP_SECONDS = 1.0, 30.0
BREAKER_AFTER = 5                   # consecutive failed requests (server errors, timeouts) before the run stops
MAX_CATALOG_ENTRIES, MAX_CATALOG_PAGES = 500, 10
RETIRED_NOTE = ("GitHub's documentation states that GitHub Models, including its inference API and model catalog, was fully retired on 2026-07-30; "
                "the default host no longer serves requests. Use llm.base_url to point provider 'copilot' at a compatible gateway, or another provider")


@dataclass(frozen=True)
class Preset:
    name: str
    wire: str                                   # "anthropic" | "openai"
    base_url: str | None                        # None: llm.base_url is required
    key_env: str
    headers: tuple[tuple[str, str], ...] = ()
    catalog_url: str | None = None              # a catalog outside base_url (GitHub Models)
    note: str = ""


PRESETS: dict[str, Preset] = {p.name: p for p in (
    Preset("claude", "anthropic", "https://api.anthropic.com", "ANTHROPIC_API_KEY"),
    Preset("copilot", "openai", "https://models.github.ai/inference", "GITHUB_TOKEN",
           headers=(("Accept", "application/vnd.github+json"), ("X-GitHub-Api-Version", GITHUB_API_VERSION)),
           catalog_url="https://models.github.ai/catalog/models", note=RETIRED_NOTE),
    Preset("openai-compatible", "openai", None, "LLM_API_KEY"),
    Preset("anthropic-compatible", "anthropic", None, "LLM_API_KEY"),
)}


def key_env_name(cfg: LlmCfg) -> str:
    return cfg.api_key_env or PRESETS[cfg.provider].key_env


def check_live_gate(cfg: LlmCfg, env=None) -> str:
    """Return the API key when every condition holds; raise LiveGateError naming everything that is missing otherwise. Nothing connects here."""
    env = os.environ if env is None else env
    if cfg.provider not in PRESETS:
        raise LiveGateError(f"provider '{cfg.provider}' is not a real provider")
    missing = []
    if not cfg.live:
        missing.append("llm.live is not true")
    if cfg.max_calls is None or cfg.max_output_tokens_total is None:
        missing.append("both spending caps (llm.max_calls and llm.max_output_tokens_total) must be set")
    name = key_env_name(cfg)
    key = env.get(name, "")
    if not key.strip():
        missing.append(f"the environment variable {name} is not set")
    if missing:
        raise LiveGateError("no call is made: " + "; ".join(missing) + ". A real model call needs all three; see the decision gate in designs/llm-linker.md")
    return key.strip()


# ---------------------------------------------------------------------------------------------------------- budget and call log
class Budget:
    """Hard caps on calls and output tokens. `reserve` is called before every HTTP attempt: it counts the call, and holds `max_tokens` of the output
    allowance (released and replaced by the reported usage when the answer arrives), so the caps are never exceeded, also with several requests in flight."""

    def __init__(self, max_calls: int | None, max_output_tokens: int | None):
        self.max_calls, self.max_output_tokens = max_calls, max_output_tokens
        self.calls = self.output_used = self.reserved = 0
        self._lock = threading.Lock()

    def reserve(self, max_tokens: int) -> None:
        with self._lock:
            if self.max_calls is not None and self.calls >= self.max_calls:
                raise BudgetExhausted(f"budget cap reached: llm.max_calls ({self.max_calls}) calls are used")
            if self.max_output_tokens is not None and self.output_used + self.reserved + max_tokens > self.max_output_tokens:
                raise BudgetExhausted(f"budget cap reached: llm.max_output_tokens_total ({self.max_output_tokens}) has no room for another call of "
                                      f"up to {max_tokens} output tokens ({self.output_used} used)")
            self.calls += 1
            self.reserved += max_tokens

    def settle(self, max_tokens: int, used: int | None) -> None:
        """`used` is the reported output tokens; unknown (None) counts as the whole reservation (fail closed)."""
        with self._lock:
            self.reserved -= max_tokens
            self.output_used += max_tokens if used is None else used


class CallLog:
    """`<output.dir>/llm/calls.jsonl`: one line per HTTP attempt: time, provider, model, task, status, token usage when reported, latency. No request
    or response body, no header, no key."""

    def __init__(self, path: Path | None):
        self.path, self._lock = path, threading.Lock()

    def write(self, record: dict) -> None:
        if self.path is None:
            return
        line = (canonical(record) + "\n").encode("utf-8")
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "ab") as f:
                f.write(line)


# ---------------------------------------------------------------------------------------------------------- wire formats
def build_body(wire: str, model: str, text: str, max_tokens: int, temperature: bool, completion_key: bool) -> dict:
    """The request body: the model, one user message holding `text` (the canonical stage-1 request), the output limit, temperature 0 when accepted."""
    body: dict = {"model": model, "messages": [{"role": "user", "content": text}]}
    if wire == "anthropic":
        body["max_tokens"] = max_tokens
    else:
        body["max_completion_tokens" if completion_key else "max_tokens"] = max_tokens
    if temperature:
        body["temperature"] = 0
    return body


def _int(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def parse_answer(wire: str, data) -> tuple[str, int | None, int | None]:
    """(text, input tokens, output tokens) of a success response, or AdjudicatorError. A cut-off answer (max_tokens reached) is an error too."""
    if not isinstance(data, dict):
        raise AdjudicatorError("unexpected response: not a JSON object")
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    if wire == "anthropic":
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise AdjudicatorError("unexpected response: no content list")
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
        if data.get("stop_reason") == "max_tokens":
            raise AdjudicatorError("the answer was cut off at the output token limit (llm.max_output_tokens)")
        return text, _int(usage.get("input_tokens")), _int(usage.get("output_tokens"))
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise AdjudicatorError("unexpected response: no choices")
    msg = choices[0].get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    if not isinstance(content, str):
        raise AdjudicatorError("unexpected response: no message content")
    if choices[0].get("finish_reason") == "length":
        raise AdjudicatorError("the answer was cut off at the output token limit (llm.max_output_tokens)")
    return content, _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens"))


def _retry_after(headers: dict[str, str]) -> float | None:
    v = headers.get("retry-after")
    if v is None:
        return None
    v = v.strip()
    try:
        return max(0.0, float(v))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(v)
        return max(0.0, when.timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def _error_text(body: bytes, limit: int = 200) -> str:
    """The provider's own error message when the body has one, short; else empty. Callers scrub the key from it."""
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return ""
    err = obj.get("error", obj) if isinstance(obj, dict) else None
    if isinstance(err, dict):
        err = err.get("message")
    return re.sub(r"\s+", " ", err).strip()[:limit] if isinstance(err, str) else ""


# ---------------------------------------------------------------------------------------------------------- the session
class Session:
    """One configured provider: endpoint, key, budget, call log, retries. Shared by the model choice and the adjudication of one run."""

    def __init__(self, cfg: LlmCfg, key: str, out_dir: Path | None, transport: Transport | None = None, sleep=time.sleep, now=time.time):
        self.cfg, self.preset, self._key = cfg, PRESETS[cfg.provider], key
        self.transport = transport or Transport(timeout=cfg.timeout_seconds)
        self.sleep, self.now = sleep, now
        self.budget = Budget(cfg.max_calls, cfg.max_output_tokens_total)
        self.log = CallLog(llm_dir(out_dir) / "calls.jsonl" if out_dir is not None else None)
        self.drop_temperature = False
        self.completion_key = False
        self._failures = 0
        self._lock = threading.Lock()
        self.attempts = 0

    # ---- addresses
    @property
    def wire(self) -> str:
        return self.preset.wire

    def base(self) -> str:
        if self.cfg.base_url:
            return self.cfg.base_url
        if self.cfg.provider == "copilot" and self.cfg.org:
            return f"https://models.github.ai/orgs/{self.cfg.org}/inference"
        return self.preset.base_url or ""

    def chat_url(self) -> str:
        return self.base() + ("/v1/messages" if self.wire == "anthropic" else "/chat/completions")

    def headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.wire == "anthropic":
            h.update({"x-api-key": self._key, "anthropic-version": ANTHROPIC_VERSION})
        else:
            h["Authorization"] = f"Bearer {self._key}"
        h.update(dict(self.preset.headers))
        return h

    def scrub(self, text: str) -> str:
        return text.replace(self._key, "***") if self._key else text

    def _fail(self, message: str, fatal: bool = False, status: int | None = None) -> None:
        message = self.scrub(message)
        if self.preset.note and fatal:
            message += f" ({self.preset.note})"
        err = (FatalProviderError if fatal else AdjudicatorError)(message)
        err.status = status
        raise err

    # ---- one HTTP exchange with retries
    def exchange(self, task: str, model: str, method: str, url: str, body: dict | None, max_tokens: int, request_hash: str = "") -> Response:
        """Send one request; retry 429, 5xx and retryable network failures up to llm.max_retries times, with exponential backoff that honours Retry-After;
        raise AdjudicatorError (this request failed) or FatalProviderError (the run cannot go on). Every attempt is budgeted and logged."""
        cfg, attempt = self.cfg, 0
        while True:
            attempt += 1
            self.budget.reserve(max_tokens)                              # BudgetExhausted ends the run cleanly
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            t0 = time.monotonic()
            rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now())), "provider": cfg.provider, "model": model, "task": task,
                   "attempt": attempt, "request_hash": request_hash[:16]}
            if body is not None:
                rec["temperature_sent"] = "temperature" in body
            try:
                resp = self.transport.request(method, url, self.headers(), payload)
            except TransportError as e:
                self.budget.settle(max_tokens, 0)
                rec.update({"status": "network_error", "latency_ms": int((time.monotonic() - t0) * 1000), "error": self.scrub(str(e))[:120]})
                self.log.write(rec)
                if e.fatal:
                    self._fail(str(e), fatal=True)
                if e.retryable and attempt <= cfg.max_retries:
                    self.sleep(self._backoff(attempt, None))
                    continue
                self._count_failure()
                self._fail(f"{e} (after {attempt} attempt{'s' if attempt != 1 else ''})")
            usage_in = usage_out = None
            if 200 <= resp.status < 300:
                try:
                    data = json.loads(resp.body.decode("utf-8", "replace")) if resp.body else None
                except ValueError:
                    data = None
                usage = data.get("usage") if isinstance(data, dict) and isinstance(data.get("usage"), dict) else {}
                if self.wire == "anthropic":
                    usage_in, usage_out = _int(usage.get("input_tokens")), _int(usage.get("output_tokens"))
                else:
                    usage_in, usage_out = _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens"))
            self.budget.settle(max_tokens, usage_out if 200 <= resp.status < 300 else 0)
            rec.update({"status": resp.status, "latency_ms": int((time.monotonic() - t0) * 1000)})
            if usage_in is not None:
                rec["input_tokens"] = usage_in
            if usage_out is not None:
                rec["output_tokens"] = usage_out
            if 200 <= resp.status < 300:
                self._ok()
                self.log.write(rec)
                return resp
            self.log.write(rec)
            if resp.status == 429 or 500 <= resp.status < 600:
                ra = _retry_after(resp.headers)
                if attempt <= cfg.max_retries and (ra is None or ra <= MAX_RETRY_AFTER_SECONDS):
                    self.sleep(self._backoff(attempt, ra))
                    continue
                if resp.status == 429:
                    self._fail(f"rate limited (HTTP 429) after {attempt} attempt{'s' if attempt != 1 else ''}"
                               + (f"; Retry-After {ra:g} s is above the {MAX_RETRY_AFTER_SECONDS} s limit" if ra and ra > MAX_RETRY_AFTER_SECONDS else "")
                               + "; a rerun continues from the cache", fatal=True)
                self._count_failure()
                self._fail(f"server error (HTTP {resp.status}) after {attempt} attempt{'s' if attempt != 1 else ''}")
            detail = _error_text(resp.body)
            suffix = f": {detail}" if detail else ""
            if resp.status in (401, 403):
                self._fail(f"authentication failed (HTTP {resp.status}); check the key in the environment variable {key_env_name(cfg)}{suffix}", fatal=True)
            if resp.status == 404 and task != "list":          # a missing model listing is normal (the caller falls back); a missing chat route or model is not
                self._fail(f"not found (HTTP 404): check llm.base_url and the model id{suffix}", fatal=True)
            self._fail(f"request refused (HTTP {resp.status}){suffix}", status=resp.status)

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        wait = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))
        return float(retry_after) if retry_after is not None else wait

    def _count_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= BREAKER_AFTER:
                raise FatalProviderError(f"the provider is not answering: {self._failures} requests in a row failed; a rerun continues from the cache")

    def _ok(self) -> None:
        with self._lock:
            self._failures = 0

    # ---- a chat call (parameter adaptation: temperature and the output limit key)
    def chat(self, task: str, model: str, request: dict, max_tokens: int, request_hash: str = "") -> str:
        text = canonical(request)
        for _ in range(3):
            body = build_body(self.wire, model, text, max_tokens, not self.drop_temperature, self.completion_key)
            try:
                resp = self.exchange(task, model, "POST", self.chat_url(), body, max_tokens, request_hash)
            except FatalProviderError:
                raise
            except AdjudicatorError as e:
                msg = str(e).lower()
                if getattr(e, "status", None) == 400 and "temperature" in msg and not self.drop_temperature:
                    self.drop_temperature = True              # this model does not accept a temperature: omitted from now on
                    continue
                if getattr(e, "status", None) == 400 and "max_completion_tokens" in msg and self.wire == "openai" and not self.completion_key:
                    self.completion_key = True
                    continue
                raise
            try:
                data = json.loads(resp.body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._fail("unexpected response: the body is not JSON")
            return parse_answer(self.wire, data)[0]
        self._fail("the provider kept refusing the request parameters")
        return ""

    # ---- the model catalog (optional)
    def list_models(self) -> list[dict] | None:
        """The provider's models as `[{"id", ...metadata}]`, sorted by id, or None when the provider has no usable listing (the caller falls back to the
        pinned file and says so). A bad key still stops the run (FatalProviderError)."""
        try:
            if self.wire == "anthropic":
                entries = self._list_anthropic()
            elif self.preset.catalog_url and not self.cfg.base_url:
                entries = self._get_list(self.preset.catalog_url)
            elif self.preset.catalog_url:
                return None                                   # a custom base_url for 'copilot': the catalog route is not known to be served there
            else:
                entries = self._get_list(self.base() + "/models")
        except (FatalProviderError, BudgetExhausted):
            raise
        except AdjudicatorError:
            return None
        if entries is None:
            return None
        out = {}
        for e in entries:
            norm = normalise_entry(e)
            if norm and norm.get("lifecycle") != "retired":
                out[norm["id"]] = norm
        return [out[k] for k in sorted(out)][:MAX_CATALOG_ENTRIES] or None

    def _get_json(self, url: str):
        resp = self.exchange("list", "", "GET", url, None, 0)
        try:
            return json.loads(resp.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._fail("unexpected response: the model list is not JSON")

    def _get_list(self, url: str):
        data = self._get_json(url)
        for key in ("data", "models"):
            if isinstance(data, dict) and isinstance(data.get(key), list):
                return data[key]
        return data if isinstance(data, list) else None

    def _list_anthropic(self):
        out, after = [], None
        for _ in range(MAX_CATALOG_PAGES):
            url = self.base() + "/v1/models?limit=1000" + (f"&after_id={after}" if after else "")
            data = self._get_json(url)
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                return None
            out += data["data"]
            if not data.get("has_more") or not data.get("last_id"):
                break
            after = data["last_id"]
        return out


_RENAME = {"display_name": "name", "max_input_tokens": "context_window", "max_tokens": "max_output_tokens", "context_length": "context_window",
           "max_model_len": "context_window"}


def normalise_entry(e) -> dict | None:
    """A catalog entry reduced to its id and the scalar metadata the API gave (names unified: context_window, max_output_tokens); nothing invented."""
    if not isinstance(e, dict) or not isinstance(e.get("id"), str) or not e["id"].strip():
        return None
    out: dict = {"id": e["id"].strip()}
    flat = dict(e)
    for k in ("limits",):
        if isinstance(flat.get(k), dict):
            flat.update({kk: vv for kk, vv in flat.pop(k).items() if kk not in flat})
    for k in sorted(flat):
        v = flat[k]
        if k in ("id", "object", "type", "capabilities", "html_url", "version", "registry", "summary") or len(out) >= 14:
            continue
        name = _RENAME.get(k, k)
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)):
            out[name] = v
        elif isinstance(v, str) and v.strip():
            out[name] = v.strip()[:120]
        elif isinstance(v, list) and v and all(isinstance(x, str) for x in v):
            out[name] = [x[:40] for x in v[:8]]
    return out


def catalog_hash(entries: list[dict]) -> str:
    return sha(canonical(sorted(entries, key=lambda e: e["id"])))


# ---------------------------------------------------------------------------------------------------------- the adjudicator
class HttpAdjudicator(Adjudicator):
    """The `Adjudicator` over HTTP. It returns the model's answer text; validation is the caller's (`validate_response`)."""

    def __init__(self, session: Session, model: str):
        self.session, self.model, self.name = session, model, session.cfg.provider
        self.concurrency = session.cfg.concurrency
        self._n, self._lock = 0, threading.Lock()

    @property
    def calls(self) -> int:
        return self._n

    def adjudicate(self, request: dict):
        from .adjudicate import request_hash
        check_request_allowed(request)                                 # exactly the stage-1 request; RequestNotAllowed otherwise (nothing is sent)
        with self._lock:
            self._n += 1
        s = self.session
        return s.chat("adjudicate", self.model, request, s.cfg.max_output_tokens, request_hash(request))


def open_session(cfg: LlmCfg, out_dir: Path | None, env=None, transport: Transport | None = None, sleep=time.sleep) -> Session:
    """The gate, then the session. Raises LiveGateError (nothing has connected) unless llm.live, both caps and the key are all present."""
    key = check_live_gate(cfg, env)
    return Session(cfg, key, out_dir, transport=transport, sleep=sleep)


__all__ = ["PRESETS", "Session", "HttpAdjudicator", "open_session", "check_live_gate", "Budget", "CallLog", "COMPATIBLE"]
