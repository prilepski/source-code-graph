"""Adjudication (design doc 8.2 step 4): the interface, the fixed request and response schemas, strict validation, the cache, and four
kinds of implementation: `MockAdjudicator` (deterministic rules, for tests and for developing everything around the model), `ReplayAdjudicator`
(recorded responses from a cassette file), `ProviderStub` (provider "none": refuses to run) and the HTTP providers of providers.py (Claude, GitHub
Models, any OpenAI- or Anthropic-compatible endpoint), which exist only behind the live gate (providers.check_live_gate).

Request (JSON, one per reference; see `build_request`): the reference, its bounded candidate list with the reason each was proposed, the allowed
choices, the fixed instructions, the prompt version and temperature 0. Response, exactly these four keys:

    {"choice": "<a candidate id>" | "none" | "ambiguous", "confidence": 0..1, "evidence": "<short quote or fact>", "reason": "<one sentence>"}

Anything else is an error record, never an edge: not JSON, a missing or extra key, a candidate id that is not in the request, a confidence outside
0..1 or not a number, a candidate choice without evidence, text above the length limits.

The cache key is the hash of (prompt version, pinned model name, the canonical request). A request whose key is in the cache is never run again.
Nothing in this module imports a network library; only transport.py does (`tests/unit/test_llmlink_no_network.py` enforces that for the package).
"""
from __future__ import annotations

import json
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .model import (CHOICE_AMBIGUOUS, CHOICE_NONE, MAX_EVIDENCE_CHARS, MAX_REASON_CHARS, PROMPT_VERSION, REQUEST_SCHEMA, RESPONSE_SCHEMA, TEMPERATURE,
                    atomic_write_bytes, canonical, read_jsonl_list, sha, write_jsonl_atomic)

INSTRUCTIONS = (
    "A reference in one solution of a legacy Microsoft-stack code base could not be resolved by deterministic rules. Decide whether exactly one of the "
    "listed candidates is what the reference names. Choose a candidate id only when the evidence supports it; choose 'none' when no candidate is the "
    "target; choose 'ambiguous' when more than one fits equally well. Use only the facts in this request. Answer with one JSON object with the keys "
    "choice, confidence (0 to 1), evidence (a short quote or fact from the request) and reason (one sentence), and nothing else.")
RESPONSE_KEYS = frozenset({"choice", "confidence", "evidence", "reason"})


class AdjudicatorError(RuntimeError):
    """The adjudicator could not produce a response for this request (an error record is written, never an edge)."""


class ProviderNotConfigured(AdjudicatorError):
    MESSAGE = "no provider configured; see the decision gate in the design doc (designs/llm-linker.md, section 'Decision gate for stage 2')"

    def __init__(self, message: str | None = None):
        super().__init__(message or self.MESSAGE)


class CassetteMiss(AdjudicatorError):
    pass


class FatalProviderError(AdjudicatorError):
    """A failure that every later request would share (bad key, unknown model or endpoint, rate limit that does not clear, TLS failure): the run stops,
    finished requests stay in the cache, a rerun continues."""


class LiveGateError(ProviderNotConfigured):
    """A real provider was configured but the live gate is not open (llm.live, both caps, the key in the environment). Raised before anything connects."""


class BudgetExhausted(AdjudicatorError):
    """A spending cap (llm.max_calls or llm.max_output_tokens_total) is reached. The run stops cleanly; a rerun with a higher cap continues from the cache."""


class RequestNotAllowed(FatalProviderError):
    """The request carries a field that is not in the stage-1 request schema. Never sent."""


class ResponseError(ValueError):
    """The response does not satisfy the response schema."""


# ---------------------------------------------------------------------------------------------------------- request and key
def build_request(ref: dict, candidates: list[dict]) -> dict:
    """The request for one reference. Only the fields listed here are ever sent anywhere; the snippet is present only when extraction attached one
    (`output.include_snippets` and `llm.include_snippets` both true, redacted and bounded)."""
    reference = {"id": ref["id"], "kind": ref["kind"], "family": ref["family"], "text": ref["text"], "file": ref.get("file"), "line": ref.get("line"),
                 "source": {"id": ref["from"], "label": ref["from_label"], "name": ref["from_name"], "solution": ref["solution"]}}
    if ref.get("snippet"):
        reference["snippet"] = ref["snippet"]
    cands = [{"id": c["id"], "label": c["label"], "name": c["name"], "solution": c["solution"], "file": c.get("file"), "line": c.get("line"),
              "reasons": list(c["reasons"]), "corroboration": list(c["corroboration"])} for c in candidates]
    return {"schema": REQUEST_SCHEMA, "prompt_version": PROMPT_VERSION, "temperature": TEMPERATURE, "instructions": INSTRUCTIONS,
            "reference": reference, "candidates": cands, "choices": [c["id"] for c in cands] + [CHOICE_NONE, CHOICE_AMBIGUOUS],
            "response_schema": {"schema": RESPONSE_SCHEMA, "keys": sorted(RESPONSE_KEYS), "max_evidence_chars": MAX_EVIDENCE_CHARS, "max_reason_chars": MAX_REASON_CHARS}}


_ALLOWED_TOP = frozenset({"schema", "prompt_version", "temperature", "instructions", "reference", "candidates", "choices", "response_schema"})
_ALLOWED_REFERENCE = frozenset({"id", "kind", "family", "text", "file", "line", "source", "snippet"})
_ALLOWED_SOURCE = frozenset({"id", "label", "name", "solution"})
_ALLOWED_CANDIDATE = frozenset({"id", "label", "name", "solution", "file", "line", "reasons", "corroboration"})
_ALLOWED_RESPONSE_SCHEMA = frozenset({"schema", "keys", "max_evidence_chars", "max_reason_chars"})


def _scalar(v) -> bool:
    return v is None or isinstance(v, (str, int, float)) and not isinstance(v, bool)


def check_request_allowed(request: dict) -> None:
    """The allow-list every HTTP provider applies before it sends anything: exactly the fields `build_request` makes, nothing else, with scalar values
    (or lists of strings). RequestNotAllowed names the offending path. This is what keeps source text, properties, scores or any other
    field out of a request, whatever a caller puts in the dict."""
    def keys(obj, allowed: frozenset, where: str) -> None:
        if not isinstance(obj, dict):
            raise RequestNotAllowed(f"request field not allowed: {where} must be an object")
        extra = sorted(set(obj) - allowed)
        if extra:
            raise RequestNotAllowed(f"request field not allowed: {where}.{extra[0]}")
    keys(request, _ALLOWED_TOP, "request")
    if request.get("schema") != REQUEST_SCHEMA or request.get("prompt_version") != PROMPT_VERSION or request.get("instructions") != INSTRUCTIONS:
        raise RequestNotAllowed("request field not allowed: schema, prompt_version and instructions must be the fixed stage-1 values")
    keys(request["reference"], _ALLOWED_REFERENCE, "request.reference")
    keys(request["reference"]["source"], _ALLOWED_SOURCE, "request.reference.source")
    keys(request["response_schema"], _ALLOWED_RESPONSE_SCHEMA, "request.response_schema")
    for k, v in request["reference"].items():
        if k != "source" and not _scalar(v):
            raise RequestNotAllowed(f"request field not allowed: request.reference.{k} must be a string or number")
    for v in request["reference"]["source"].values():
        if not _scalar(v):
            raise RequestNotAllowed("request field not allowed: request.reference.source values must be strings")
    for i, c in enumerate(request["candidates"]):
        keys(c, _ALLOWED_CANDIDATE, f"request.candidates[{i}]")
        for k, v in c.items():
            ok = all(isinstance(x, str) for x in v) if k in ("reasons", "corroboration") and isinstance(v, list) else _scalar(v)
            if not ok:
                raise RequestNotAllowed(f"request field not allowed: request.candidates[{i}].{k} has an unexpected type")
    if not isinstance(request["choices"], list) or not all(isinstance(x, str) for x in request["choices"]):
        raise RequestNotAllowed("request field not allowed: request.choices must be a list of strings")


def request_hash(request: dict) -> str:
    return sha(canonical(request))


def cache_key(model: str, request: dict) -> str:
    return sha(PROMPT_VERSION, model, canonical(request))


# ---------------------------------------------------------------------------------------------------------- validation
def validate_response(raw, request: dict) -> dict:
    """The response as a dict with exactly the four keys, or ResponseError. `raw` is the JSON text or an already parsed object."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ResponseError(f"not valid JSON: {e.msg}") from None
    else:
        obj = raw
    if not isinstance(obj, dict):
        raise ResponseError(f"expected a JSON object, got {type(obj).__name__}")
    missing, extra = RESPONSE_KEYS - set(obj), set(obj) - RESPONSE_KEYS
    if missing or extra:
        raise ResponseError(f"keys must be exactly {sorted(RESPONSE_KEYS)} (missing {sorted(missing)}, unexpected {sorted(extra)})")
    choice, conf, ev, reason = obj["choice"], obj["confidence"], obj["evidence"], obj["reason"]
    if not isinstance(choice, str) or choice not in request["choices"]:
        raise ResponseError(f"choice {choice!r} is not one of the request's choices (a candidate id, 'none' or 'ambiguous')")
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not math.isfinite(conf) or not 0 <= conf <= 1:
        raise ResponseError(f"confidence must be a number between 0 and 1, got {conf!r}")
    if not isinstance(ev, str) or not isinstance(reason, str):
        raise ResponseError("evidence and reason must be strings")
    if len(ev) > MAX_EVIDENCE_CHARS or len(reason) > MAX_REASON_CHARS:
        raise ResponseError(f"evidence is limited to {MAX_EVIDENCE_CHARS} and reason to {MAX_REASON_CHARS} characters")
    if choice not in (CHOICE_NONE, CHOICE_AMBIGUOUS) and not ev.strip():
        raise ResponseError("a candidate choice needs evidence")
    return {"choice": choice, "confidence": float(conf), "evidence": ev.strip(), "reason": reason.strip()}


# ---------------------------------------------------------------------------------------------------------- adjudicators
class Adjudicator:
    """The interface. `model` is the pinned model name that is recorded on every edge and is part of every cache key. `adjudicate` returns the raw
    response (JSON text or a dict) and must be deterministic for a given request (temperature 0); it may raise AdjudicatorError."""
    name = "abstract"
    model = ""
    temperature = TEMPERATURE
    concurrency = 1                          # how many requests the run may have in flight at once (HTTP providers: llm.concurrency)

    def adjudicate(self, request: dict):
        raise NotImplementedError

    def close(self) -> None:
        """Called once after a run (a recorder writes its cassette here)."""


_RULE_WEIGHT = {"exact_name": 1.0, "normalized_name": 0.9, "token_set": 0.88, "hint_literal": 0.45}


def _rule_score(reasons: list[str]) -> float:
    head = reasons[0] if reasons else ""
    if head.startswith("fuzzy_name:"):
        return min(float(head.split(":", 1)[1]), 0.89)
    if head.startswith("keyword:"):
        return 0.5
    score = _RULE_WEIGHT.get(head, 0.3)
    if any(r.startswith("qualifier_differs") for r in reasons):
        score *= 0.9
    return score


class MockAdjudicator(Adjudicator):
    """Deterministic rules over the request, for tests. It judges only from the candidate reasons and corroboration the request carries; it is NOT a
    model and says nothing about how a model would do (the calibration fixture demonstrates the tooling, not accuracy)."""
    name = "mock"

    def __init__(self, model: str = "mock-adjudicator-1"):
        self.model = model
        self.calls = 0

    def adjudicate(self, request: dict):
        self.calls += 1
        ref, cands = request["reference"], request["candidates"]
        scored = []
        for c in cands:
            s = _rule_score(c["reasons"]) + 0.03 * min(len(c["corroboration"]), 2)
            if any(r.startswith("low_specificity") for r in c["reasons"]):
                s -= 0.1
            scored.append((round(min(s, 0.98), 2), c["id"], c))
        scored.sort(key=lambda t: (-t[0], t[1]))
        if not scored or scored[0][0] < 0.5:
            return {"choice": CHOICE_NONE, "confidence": 0.7, "evidence": "", "reason": "no candidate matches the reference name well enough"}
        top = scored[0]
        if len(scored) > 1 and top[0] - scored[1][0] < 0.05:
            return {"choice": CHOICE_AMBIGUOUS, "confidence": 0.6, "evidence": "",
                    "reason": f"{scored[0][2]['name']} and {scored[1][2]['name']} fit equally well"}
        c = top[2]
        return {"choice": c["id"], "confidence": top[0], "evidence": f"{ref['text']} ~ {c['name']} ({c['reasons'][0].split(':')[0]})",
                "reason": f"rule {c['reasons'][0]}" + (f" with {', '.join(c['corroboration'])}" if c["corroboration"] else "")}


class ReplayAdjudicator(Adjudicator):
    """Returns the responses recorded in a cassette file (JSONL of {request_hash, model, prompt_version, response}). A request that is not in the
    cassette raises CassetteMiss: it becomes an error record, never a guess."""
    name = "replay"

    def __init__(self, path: Path | str, model: str):
        self.model = model
        self.path = Path(path)
        self.responses: dict[str, object] = {}
        for rec in read_jsonl_list(self.path):
            if rec.get("model") == model and rec.get("prompt_version") == PROMPT_VERSION and "request_hash" in rec and "response" in rec:
                self.responses[rec["request_hash"]] = rec["response"]
        self.calls = 0

    def adjudicate(self, request: dict):
        self.calls += 1
        h = request_hash(request)
        if h not in self.responses:
            raise CassetteMiss(f"no recorded response for request {h[:12]} (model {self.model}, prompt {PROMPT_VERSION}) in {self.path}")
        return self.responses[h]


class RecordingAdjudicator(Adjudicator):
    """Wraps another adjudicator and writes every (request, response) pair to a cassette on close (sorted, so the file is deterministic)."""
    name = "recorder"

    def __init__(self, inner: Adjudicator, path: Path | str):
        self.inner, self.path = inner, Path(path)
        self.model = inner.model
        self.concurrency = inner.concurrency
        self._lock = threading.Lock()
        self.records: dict[str, dict] = {}
        for rec in read_jsonl_list(self.path):                    # keep what is already recorded
            if "request_hash" in rec:
                self.records[f"{rec.get('model')}|{rec.get('prompt_version')}|{rec['request_hash']}"] = rec

    @property
    def calls(self) -> int:
        return getattr(self.inner, "calls", 0)

    def adjudicate(self, request: dict):
        resp = self.inner.adjudicate(request)
        h = request_hash(request)
        with self._lock:
            self.records[f"{self.model}|{PROMPT_VERSION}|{h}"] = {"request_hash": h, "model": self.model, "prompt_version": PROMPT_VERSION, "response": resp}
        return resp

    def close(self) -> None:
        write_jsonl_atomic(self.path, (self.records[k] for k in sorted(self.records)))
        self.inner.close()


class ProviderStub(Adjudicator):
    """Provider "none": inert. It never opens a connection and refuses to run."""
    name = "none"

    def __init__(self, model: str = ""):
        self.model = model
        raise ProviderNotConfigured()


def get_adjudicator(provider: str, model: str, cassette: Path | None = None, record_to: Path | None = None, *, cfg=None, out_dir: Path | None = None,
                    session=None) -> Adjudicator:
    """The entry point. `mock` and `replay` need nothing else. A real provider (claude, copilot, openai-compatible, anthropic-compatible) needs `cfg`
    (an LlmCfg) and `out_dir`, and passes the live gate first (LiveGateError before anything connects); `session` is the already opened one when the
    caller has made the model choice with it (providers.open_session). `model` is the model id the run will use (pipeline.adjudicator_for resolves it)."""
    if provider == "mock":
        adj: Adjudicator = MockAdjudicator(model)
    elif provider == "replay":
        if cassette is None:
            raise AdjudicatorError("provider 'replay' needs llm.cassette")
        return ReplayAdjudicator(cassette, model)
    elif provider in ("claude", "copilot", "openai-compatible", "anthropic-compatible"):
        from . import providers
        if cfg is None or out_dir is None:
            raise AdjudicatorError(f"provider '{provider}' needs the llm configuration and the output directory")
        adj = providers.HttpAdjudicator(session or providers.open_session(cfg, out_dir), model)
    else:
        return ProviderStub(model)                      # "none" and anything else: refuses
    return RecordingAdjudicator(adj, record_to) if record_to else adj


# ---------------------------------------------------------------------------------------------------------- the run
@dataclass
class RunStats:
    requests: int = 0
    cache_hits: int = 0
    calls: int = 0
    errors: int = 0
    not_run: int = 0                  # requests left undone because a spending cap stopped the run (they have no verdict; a rerun does them)
    stopped: str | None = None        # the reason, when a cap stopped the run

    def as_dict(self) -> dict:
        out = {"requests": self.requests, "cache_hits": self.cache_hits, "calls": self.calls, "errors": self.errors}
        if self.stopped:
            out.update({"not_run": self.not_run, "stopped": self.stopped})
        return out


def _cache_path(cache_dir: Path, key: str) -> Path:
    return cache_dir / f"{key}.json"


def _read_cache(path: Path) -> dict | None:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and "response" in rec else None


def adjudicate_items(items: list[dict], adj: Adjudicator, cache_dir: Path, retry_errors: bool = False) -> tuple[list[dict], RunStats]:
    """One verdict per item (`{"reference", "candidates"}`), in order. A verdict is `status: "ok"` with a validated choice, or `status: "error"`.
    Responses are cached under `cache_dir` by the key above, each as soon as it arrives, so an interrupted or capped run loses nothing.
    ProviderNotConfigured and FatalProviderError are re-raised after the finished work is cached. A spending cap (BudgetExhausted) stops the run
    cleanly: the requests not yet done get no verdict, `stats.stopped` says why. With `adj.concurrency` above 1 requests run in parallel threads."""
    stats = RunStats()
    prepared = []
    for item in items:
        ref, cands = item["reference"], item["candidates"]
        req = build_request(ref, cands)
        rh, key = request_hash(req), cache_key(adj.model, req)
        stats.requests += 1
        v = {"id": ref["id"], "kind": ref["kind"], "family": ref["family"], "text": ref["text"], "from": ref["from"], "solution": ref["solution"],
             "file": ref.get("file"), "line": ref.get("line"), "model": adj.model, "prompt_version": PROMPT_VERSION, "request_hash": rh,
             "candidates": [{"id": c["id"], "name": c["name"], "label": c["label"], "solution": c["solution"], "reasons": c["reasons"]} for c in cands]}
        st = {"v": v, "req": req, "key": key, "rh": rh, "raw": None, "err": None, "called": False, "skipped": False, "fatal": None, "budget": None}
        cached = _read_cache(_cache_path(cache_dir, key))
        if cached is not None:
            try:
                validate_response(cached["response"], req)
            except ResponseError:
                if retry_errors:
                    cached = None
        if cached is not None:
            st["raw"] = cached["response"]
            stats.cache_hits += 1
        prepared.append(st)

    stop = threading.Event()

    def work(st: dict) -> None:
        if stop.is_set():
            st["skipped"] = True
            return
        try:
            raw = adj.adjudicate(st["req"])
            atomic_write_bytes(_cache_path(cache_dir, st["key"]), (canonical({"key": st["key"], "model": adj.model, "prompt_version": PROMPT_VERSION,
                                                                            "request_hash": st["rh"], "response": raw}) + "\n").encode("utf-8"))
            st["raw"], st["called"] = raw, True
        except BudgetExhausted as e:
            st["budget"] = str(e)
            stop.set()
        except (ProviderNotConfigured, FatalProviderError) as e:
            st["fatal"] = e
            stop.set()
        except AdjudicatorError as e:
            st["err"] = str(e)

    todo = [st for st in prepared if st["raw"] is None]
    try:
        if adj.concurrency > 1 and len(todo) > 1:
            with ThreadPoolExecutor(max_workers=adj.concurrency) as pool:
                list(pool.map(work, todo))
        else:
            for st in todo:
                work(st)
    finally:
        adj.close()
    fatal = next((st["fatal"] for st in prepared if st["fatal"] is not None), None)
    if fatal is not None:
        raise fatal
    verdicts = []
    for st in prepared:
        v, req, err = st["v"], st["req"], st["err"]
        if st["budget"] or st["skipped"]:
            stats.not_run += 1
            stats.stopped = stats.stopped or st["budget"]
            continue
        if st["called"]:
            stats.calls += 1
        if err is None:
            try:
                v.update(validate_response(st["raw"], req))
                v["status"] = "ok"
            except ResponseError as e:
                err = f"invalid response: {e}"
        if err is not None:
            v.update({"status": "error", "error": err, "choice": None, "confidence": None, "evidence": "", "reason": ""})
            stats.errors += 1
        verdicts.append(v)
    if stats.not_run and not stats.stopped:
        stats.stopped = next((st["budget"] for st in prepared if st["budget"]), "stopped")
    return verdicts, stats
