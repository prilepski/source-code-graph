"""The stages of the pipeline as functions over a build configuration. Each reads the previous stage's file from `<output.dir>/llm/`
and writes its own; nothing is written outside the output directory. Nothing is sent anywhere unless the live gate is open (providers.py).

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
from . import modelsel, providers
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


def _cassette_paths(cfg: Config) -> tuple[Path | None, Path | None]:
    out = cfg.output.dir
    cassette = None
    if cfg.llm.cassette:
        c = Path(cfg.llm.cassette)
        cassette = c if c.is_absolute() else out / c
    return cassette, (llm_dir(out) / "cassettes" / "recorded.jsonl" if cfg.llm.record else None)


def _items(cfg: Config) -> list[dict]:
    d = llm_dir(cfg.output.dir)
    if not (d / "candidates.jsonl").is_file():
        raise PipelineError(f"{d / 'candidates.jsonl'} does not exist; run `llm extract` and `llm candidates` first")
    return read_jsonl_list(d / "candidates.jsonl")


def adjudicator_for(cfg: Config, items: list[dict] | None = None, refresh: bool = False):
    """The adjudicator of the configured provider. For a real provider: the live gate first (LiveGateError, nothing has connected), then the model
    (pinned file, the recorded choice, or one selection call), then the adjudicator. Returns (adjudicator, model choice or None)."""
    out = cfg.output.dir
    cassette, record_to = _cassette_paths(cfg)
    if not cfg.llm.is_real:
        return get_adjudicator(cfg.llm.provider, cfg.llm.model, cassette, record_to), None
    session = providers.open_session(cfg.llm, out)
    choice = modelsel.resolve_model(cfg.llm, cfg.path, out, session, items=items if items is not None else _items(cfg), refresh=refresh)
    return get_adjudicator(cfg.llm.provider, choice.model, cassette, record_to, cfg=cfg.llm, out_dir=out, session=session), choice


def run_choose_model(cfg: Config, refresh: bool = False) -> dict:
    """`llm choose-model`: the model of the task, chosen (or replayed) and recorded. Needs the live gate only when a selection call has to be made."""
    if not cfg.llm.is_real:
        raise PipelineError(f"llm choose-model needs a real provider (llm.provider is '{cfg.llm.provider}')")
    out = cfg.output.dir
    items = _items(cfg)
    needs_call = cfg.llm.model_selection == "auto" and (refresh or modelsel.stored_choice(out, cfg.llm.provider, "adjudicate") is None)
    session = providers.open_session(cfg.llm, out) if needs_call else None
    return modelsel.resolve_model(cfg.llm, cfg.path, out, session, items=items, refresh=refresh).as_dict()


def run_adjudicate(cfg: Config, adjudicator=None, retry_errors: bool = False) -> dict:
    d = llm_dir(cfg.output.dir)
    items = _items(cfg)
    choice = None
    if adjudicator is None:
        adjudicator, choice = adjudicator_for(cfg, items)         # raises ProviderNotConfigured for provider "none", LiveGateError for a closed gate
    verdicts, stats = adjudicate_items(items, adjudicator, d / "cache", retry_errors)
    write_jsonl_atomic(d / "verdicts.jsonl", verdicts)
    write_jsonl_atomic(d / "none-verdicts.jsonl", (v for v in verdicts if v.get("choice") == CHOICE_NONE))
    no_cand = len(read_jsonl_list(d / "no-candidates.jsonl"))
    q = write_queue(cfg.output.dir, cfg.llm, no_cand)
    out = {**stats.as_dict(), **q, "model": adjudicator.model, "no_candidates": no_cand}
    if choice is not None:
        out["model_choice"] = {"mode": choice.mode, "source": choice.source, "notes": list(choice.notes)}
    if cfg.llm.is_real and cfg.llm.threshold_model is None:
        out["warning"] = ("llm.threshold_model is not set: the threshold is applied to this model's verdicts without a calibration for it; run "
                          "`llm calibrate` on a human-labelled set and set llm.threshold and llm.threshold_model")
    session = getattr(getattr(adjudicator, "inner", adjudicator), "session", None)
    if session is not None:
        out["budget"] = {"calls": session.budget.calls, "output_tokens": session.budget.output_used}
    _save_state(cfg, adjudicate={**out, "complete": not stats.stopped})
    return out


def run_all(cfg: Config, adjudicator=None, retry_errors: bool = False) -> dict:
    return {"extract": run_extract(cfg), "candidates": run_candidates(cfg), "adjudicate": run_adjudicate(cfg, adjudicator, retry_errors)}
