"""The optional `llm` section of the build configuration. Off by default. A real model call needs ALL of: a real provider, `live: true`, both spending
caps (`max_calls`, `max_output_tokens_total`) and the API key in the environment variable named by `api_key_env` (see providers.check_live_gate).

    "llm": {
      "enabled": false,                 # true: a build loads accepted decisions (the stored verdicts and approvals) as LIKELY_* edges
      "provider": "none",               # "none" | "mock" | "replay" | "claude" | "copilot" | "openai-compatible" | "anthropic-compatible"; "none" refuses to run
      "model": "mock-adjudicator-1",    # the model label of "mock" and "replay"; a real provider's model comes from model_selection (pinned file or auto)
      "base_url": null,                 # required for the two "-compatible" providers (https, or http on loopback only); optional override for the others
      "org": null,                      # "copilot" only: bills an organisation (path /orgs/{org}/inference)
      "api_key_env": null,              # the environment variable that holds the key (default per provider); the key is never read from a file
      "live": false,                    # a real call needs true AND both caps AND the key in the environment
      "max_calls": null, "max_output_tokens_total": null,   # the spending caps (every HTTP attempt counts as a call); required for a live run
      "max_output_tokens": 512,         # per call
      "concurrency": 1, "timeout_seconds": 60, "max_retries": 3,
      "model_selection": "auto",        # "auto" | "pinned" (see designs/llm-linker.md)
      "models_file": null,              # default: llm-models.json next to the configuration file
      "threshold_model": null,          # the model `threshold` was calibrated for; a verdict of another model is not auto-accepted
      "cassette": "llm/cassettes/replay.jsonl",   # for "replay": recorded responses (a path inside output.dir, or absolute to read one)
      "record": false,                  # true: append every response to llm/cassettes/recorded.jsonl (mock runs only in stage 1)
      "threshold": 0.9,                 # verdicts at or above become edges; below goes to the review queue. A placeholder until calibrated
      "approved_confidence": 0.85,      # the confidence stored on an edge a reviewer approved
      "max_candidates": 5,              # bound on the candidate list per reference
      "fuzzy_threshold": 0.85,          # minimum similarity of a fuzzy name match
      "include_snippets": false,        # true: a bounded source snippet (redacted) is part of the request; also needs output.include_snippets
      "snippet_context_lines": 2,       # lines of context around the reference, each side
      "snippet_max_chars": 600,
      "include_vendor": false,          # true: vendor code is a source of references and a possible target
      "min_name_length": 5,             # shorter normalised names are low-specificity
      "low_specificity_names": [],      # extra names (case-insensitive) that need corroboration
      "common_name_solutions": 3        # a name defined in this many other solutions is low-specificity
    }
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

REAL_PROVIDERS = ("claude", "copilot", "openai-compatible", "anthropic-compatible")
PROVIDERS = ("none", "mock", "replay", *REAL_PROVIDERS)
SELECTION_MODES = ("auto", "pinned")
MAX_CONCURRENCY = 8
COMPATIBLE = ("openai-compatible", "anthropic-compatible")
DEFAULT_MODEL = "mock-adjudicator-1"
_KEYS = {"enabled", "provider", "model", "cassette", "record", "threshold", "approved_confidence", "max_candidates", "fuzzy_threshold",
         "include_snippets", "snippet_context_lines", "snippet_max_chars", "include_vendor", "min_name_length", "low_specificity_names",
         "common_name_solutions", "base_url", "org", "api_key_env", "live", "max_calls", "max_output_tokens_total", "max_output_tokens", "concurrency",
         "timeout_seconds", "max_retries", "model_selection", "models_file", "threshold_model"}


@dataclass(frozen=True)
class LlmCfg:
    enabled: bool = False
    provider: str = "none"
    model: str = DEFAULT_MODEL
    cassette: str | None = None
    record: bool = False
    threshold: float = 0.9
    approved_confidence: float = 0.85
    max_candidates: int = 5
    fuzzy_threshold: float = 0.85
    include_snippets: bool = False
    snippet_context_lines: int = 2
    snippet_max_chars: int = 600
    include_vendor: bool = False
    min_name_length: int = 5
    low_specificity_names: tuple[str, ...] = field(default_factory=tuple)
    common_name_solutions: int = 3
    base_url: str | None = None
    org: str | None = None
    api_key_env: str | None = None
    live: bool = False
    max_calls: int | None = None
    max_output_tokens_total: int | None = None
    max_output_tokens: int = 512
    concurrency: int = 1
    timeout_seconds: int = 60
    max_retries: int = 3
    model_selection: str = "auto"
    models_file: str | None = None
    threshold_model: str | None = None

    @property
    def is_real(self) -> bool:
        return self.provider in REAL_PROVIDERS


def _num(d: dict, key: str, lo: float, hi: float, errs: list[str], default, integer: bool = False):
    v = d.get(key, default)
    ok = isinstance(v, int) if integer else isinstance(v, (int, float))
    if isinstance(v, bool) or not ok or not lo <= v <= hi:
        errs.append(f"$.llm.{key}: must be {'an integer' if integer else 'a number'} between {lo} and {hi}")
        return default
    return v if integer else float(v)


def _opt_str(raw: dict, key: str, errs: list[str]) -> str | None:
    v = raw.get(key)
    if v is not None and (not isinstance(v, str) or not v.strip()):
        errs.append(f"$.llm.{key}: must be a non-empty string or null")
        return None
    return v.strip() if v else None


def _opt_cap(raw: dict, key: str, errs: list[str]) -> int | None:
    v = raw.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        errs.append(f"$.llm.{key}: must be a positive integer or null")
        return None
    return v


def parse_llm(raw: object, errs: list[str]) -> LlmCfg:
    """Parse the `llm` section; problems are appended to `errs` (JSON-path prefixed, like the rest of the configuration)."""
    if raw is None:
        return LlmCfg()
    if not isinstance(raw, dict):
        errs.append("$.llm: must be an object")
        return LlmCfg()
    for k in sorted(set(raw) - _KEYS):
        errs.append(f"$.llm: unknown key '{k}' (allowed: {sorted(_KEYS)})")
    flags = {}
    for k in ("enabled", "record", "include_snippets", "include_vendor", "live"):
        v = raw.get(k, False)
        if not isinstance(v, bool):
            errs.append(f"$.llm.{k}: must be true or false")
            v = False
        flags[k] = v
    provider = raw.get("provider", "none")
    if provider not in PROVIDERS:
        errs.append(f"$.llm.provider: must be one of {list(PROVIDERS)} (see docs/llm.md), got {provider!r}")
        provider = "none"
    model = raw.get("model", DEFAULT_MODEL)
    if not isinstance(model, str) or not model.strip():
        errs.append("$.llm.model: must be a non-empty string (the pinned model name)")
        model = DEFAULT_MODEL
    cassette = raw.get("cassette")
    if cassette is not None and (not isinstance(cassette, str) or not cassette.strip()):
        errs.append("$.llm.cassette: must be a path string")
        cassette = None
    names = raw.get("low_specificity_names", [])
    if not isinstance(names, list) or not all(isinstance(x, str) and x.strip() for x in names):
        errs.append("$.llm.low_specificity_names: must be a list of strings")
        names = []
    base_url = _opt_str(raw, "base_url", errs)
    if base_url is not None:
        try:
            from .urlcheck import check_base_url
            base_url = check_base_url(base_url)
        except ValueError as e:
            errs.append(f"$.llm.base_url: {e}")
            base_url = None
    if provider in COMPATIBLE and base_url is None and not any(e.startswith("$.llm.base_url") for e in errs):
        errs.append(f"$.llm.base_url: is required for provider '{provider}'")
    org = _opt_str(raw, "org", errs)
    if org is not None and provider != "copilot":
        errs.append("$.llm.org: applies to provider 'copilot' only")
    elif org is not None and (base_url is not None or not re.fullmatch(r"[A-Za-z0-9._-]+", org)):
        errs.append("$.llm.org: must be a GitHub organisation name and cannot be combined with llm.base_url")
    selection = raw.get("model_selection", "auto")
    if selection not in SELECTION_MODES:
        errs.append(f"$.llm.model_selection: must be one of {list(SELECTION_MODES)}, got {selection!r}")
        selection = "auto"
    max_calls, max_total = _opt_cap(raw, "max_calls", errs), _opt_cap(raw, "max_output_tokens_total", errs)
    if flags["live"] and (max_calls is None or max_total is None):
        errs.append("$.llm.live: true needs both spending caps, llm.max_calls and llm.max_output_tokens_total")
    return LlmCfg(
        base_url=base_url, org=org, api_key_env=_opt_str(raw, "api_key_env", errs), max_calls=max_calls, max_output_tokens_total=max_total,
        max_output_tokens=_num(raw, "max_output_tokens", 16, 32000, errs, 512, True), concurrency=_num(raw, "concurrency", 1, MAX_CONCURRENCY, errs, 1, True),
        timeout_seconds=_num(raw, "timeout_seconds", 1, 600, errs, 60, True), max_retries=_num(raw, "max_retries", 0, 10, errs, 3, True),
        model_selection=selection, models_file=_opt_str(raw, "models_file", errs), threshold_model=_opt_str(raw, "threshold_model", errs),
        provider=provider, model=model.strip(), cassette=cassette,
        threshold=_num(raw, "threshold", 0.0, 1.0, errs, 0.9),
        approved_confidence=_num(raw, "approved_confidence", 0.0, 1.0, errs, 0.85),
        max_candidates=_num(raw, "max_candidates", 1, 20, errs, 5, True),
        fuzzy_threshold=_num(raw, "fuzzy_threshold", 0.5, 1.0, errs, 0.85),
        snippet_context_lines=_num(raw, "snippet_context_lines", 0, 10, errs, 2, True),
        snippet_max_chars=_num(raw, "snippet_max_chars", 50, 4000, errs, 600, True),
        min_name_length=_num(raw, "min_name_length", 1, 30, errs, 5, True),
        common_name_solutions=_num(raw, "common_name_solutions", 2, 100, errs, 3, True),
        low_specificity_names=tuple(sorted({x.strip().casefold() for x in names})), **flags)


def llm_dir(out_dir: Path) -> Path:
    """Everything this package persists lives here, inside the output directory. A rebuild does not delete it (only db/, reports/ and work/ are
    recreated), so decisions and the response cache survive."""
    return Path(out_dir) / "llm"
