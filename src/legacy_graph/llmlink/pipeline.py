"""The stages of the stage-1 pipeline as functions over a build configuration. Each reads the previous stage's file from `<output.dir>/llm/`
and writes its own; nothing is written outside the output directory and nothing is sent anywhere.

    extract      db/codegraph.sqlite  ->  llm/summaries.json, llm/references.jsonl
    candidates   those                ->  llm/candidates.jsonl (one request-to-be per reference), llm/no-candidates.jsonl (the recall log)
    adjudicate   candidates.jsonl     ->  llm/verdicts.jsonl, llm/none-verdicts.jsonl, llm/cache/, reports/review/queue.{jsonl,md}
    apply        verdicts + decisions ->  LIKELY_* edges in db/codegraph.sqlite (see loading.py)
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from ..config import Config
from . import candidates as cand_mod
from . import extract as extract_mod
from .adjudicate import adjudicate_items, get_adjudicator
from .model import CHOICE_NONE, atomic_write_bytes, read_jsonl_list, write_jsonl_atomic
from .queue import write_queue
from .settings import llm_dir

DB_RELATIVE = ("db", "codegraph.sqlite")


class PipelineError(RuntimeError):
    pass


def _db(cfg: Config) -> Path:
    p = cfg.output.dir.joinpath(*DB_RELATIVE)
    if not p.is_file():
        raise PipelineError(f"no database at {p}; run `legacy-graph build` first")
    return p


def _write_json(path: Path, obj) -> None:
    atomic_write_bytes(path, (json.dumps(obj, sort_keys=True, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PipelineError(f"{path} does not exist; run the previous stage first (extract, candidates, adjudicate)") from None


def _state(cfg: Config) -> dict:
    p = llm_dir(cfg.output.dir) / "state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _save_state(cfg: Config, **update) -> None:
    st = _state(cfg)
    st.update(update)
    _write_json(llm_dir(cfg.output.dir) / "state.json", st)


def run_extract(cfg: Config) -> dict:
    d = llm_dir(cfg.output.dir)
    ex = extract_mod.extract(_db(cfg), cfg.llm, {r.name: r.path for r in cfg.repositories}, cfg.output.include_snippets)
    _write_json(d / "summaries.json", ex.summaries_json())
    write_jsonl_atomic(d / "references.jsonl", ex.references)
    _save_state(cfg, db_content_hash=ex.db_hash, extract=ex.stats)
    return ex.stats


def run_candidates(cfg: Config) -> dict:
    d = llm_dir(cfg.output.dir)
    summaries = _read_json(d / "summaries.json")
    refs = read_jsonl_list(d / "references.jsonl")
    items, none = cand_mod.run(refs, summaries, cfg.llm)
    write_jsonl_atomic(d / "candidates.jsonl", items)
    write_jsonl_atomic(d / "no-candidates.jsonl", none)
    stats = {"references": len(refs), "with_candidates": len(items), "without_candidates": len(none),
             "candidate_pairs": sum(len(i["candidates"]) for i in items), "no_candidate_reasons": dict(sorted(Counter(n["reason"] for n in none).items()))}
    _save_state(cfg, candidates=stats)
    return stats


def adjudicator_for(cfg: Config):
    out = cfg.output.dir
    cassette = None
    if cfg.llm.cassette:
        c = Path(cfg.llm.cassette)
        cassette = c if c.is_absolute() else out / c
    record_to = llm_dir(out) / "cassettes" / "recorded.jsonl" if cfg.llm.record else None
    return get_adjudicator(cfg.llm.provider, cfg.llm.model, cassette, record_to)


def run_adjudicate(cfg: Config, adjudicator=None, retry_errors: bool = False) -> dict:
    d = llm_dir(cfg.output.dir)
    if not (d / "candidates.jsonl").is_file():
        raise PipelineError(f"{d / 'candidates.jsonl'} does not exist; run `llm extract` and `llm candidates` first")
    items = read_jsonl_list(d / "candidates.jsonl")
    adj = adjudicator or adjudicator_for(cfg)               # raises ProviderNotConfigured for provider "none"
    verdicts, stats = adjudicate_items(items, adj, d / "cache", retry_errors)
    write_jsonl_atomic(d / "verdicts.jsonl", verdicts)
    write_jsonl_atomic(d / "none-verdicts.jsonl", (v for v in verdicts if v.get("choice") == CHOICE_NONE))
    no_cand = len(read_jsonl_list(d / "no-candidates.jsonl"))
    q = write_queue(cfg.output.dir, cfg.llm, no_cand)
    out = {**stats.as_dict(), **q, "model": adj.model, "no_candidates": no_cand}
    _save_state(cfg, adjudicate=out)
    return out


def run_all(cfg: Config, adjudicator=None, retry_errors: bool = False) -> dict:
    return {"extract": run_extract(cfg), "candidates": run_candidates(cfg), "adjudicate": run_adjudicate(cfg, adjudicator, retry_errors)}
