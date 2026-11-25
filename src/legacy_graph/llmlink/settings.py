"""The optional `llm` section of the build configuration. Off by default; no key here can enable a real model call (there is none in stage 1).

    "llm": {
      "enabled": false,                 # true: a build loads accepted decisions (the stored verdicts and approvals) as LIKELY_* edges
      "provider": "none",               # "none" | "mock" | "replay" ; "none" refuses to run (see the decision gate in designs/llm-linker.md)
      "model": "mock-adjudicator-1",    # the pinned model name recorded on every edge; for "mock" and "replay" a label, not a service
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

from dataclasses import dataclass, field
from pathlib import Path

PROVIDERS = ("none", "mock", "replay")
DEFAULT_MODEL = "mock-adjudicator-1"
_KEYS = {"enabled", "provider", "model", "cassette", "record", "threshold", "approved_confidence", "max_candidates", "fuzzy_threshold",
         "include_snippets", "snippet_context_lines", "snippet_max_chars", "include_vendor", "min_name_length", "low_specificity_names",
         "common_name_solutions"}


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


def _num(d: dict, key: str, lo: float, hi: float, errs: list[str], default, integer: bool = False):
    v = d.get(key, default)
    ok = isinstance(v, int) if integer else isinstance(v, (int, float))
    if isinstance(v, bool) or not ok or not lo <= v <= hi:
        errs.append(f"$.llm.{key}: must be {'an integer' if integer else 'a number'} between {lo} and {hi}")
        return default
    return v if integer else float(v)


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
    for k in ("enabled", "record", "include_snippets", "include_vendor"):
        v = raw.get(k, False)
        if not isinstance(v, bool):
            errs.append(f"$.llm.{k}: must be true or false")
            v = False
        flags[k] = v
    provider = raw.get("provider", "none")
    if provider not in PROVIDERS:
        errs.append(f"$.llm.provider: must be one of {list(PROVIDERS)} (a real provider is not built; see designs/llm-linker.md), got {provider!r}")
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
    return LlmCfg(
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
