"""`legacy-graph llm ...`: the command group of the cross-solution linker. Every command takes `--config` (the build configuration) and
works inside its `output.dir`. None of them contacts anything unless `llm.provider` is a real provider AND `llm.live` is true AND both spending caps
are set AND the key is in the environment (the live gate); `adjudicate`, `run` and `choose-model` are the only commands that can then connect.

    llm extract      interface summaries and unresolved references from the built database
    llm candidates   bounded candidate lists (and the log of references with none)
    llm adjudicate   run the configured adjudicator (mock, replay or a live provider) with the cache; write verdicts and the review queue
    llm run          the three above
    llm choose-model show, or (--refresh) make again, the recorded model choice of the task
    llm review show|approve|reject   the queue; bulk decisions by ids, confidence range, kind, family, bucket
    llm apply        write the LIKELY_* edges (accepted verdicts and approvals) into the built database
    llm calibrate    score the verdicts against a labelled set; propose a threshold (a proposal only)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from ..config import ConfigError, load_config
from ..schema_def import load_schema
from . import calibrate as calib
from . import loading, pipeline, queue
from .adjudicate import AdjudicatorError, BudgetExhausted, ProviderNotConfigured
from .modelsel import ModelSelectionError
from .model import atomic_write_bytes, read_jsonl_list
from .settings import llm_dir

EXIT_OK, EXIT_FAILED, EXIT_CONFIG, EXIT_INCOMPLETE = 0, 1, 2, 3


def add_llm_parser(sub) -> None:
    p = sub.add_parser("llm", help="cross-solution LLM linker: extract, candidates, adjudicate (mock, replay or a live provider behind the live gate), choose-model, review, apply, calibrate")
    ls = p.add_subparsers(dest="llm_cmd", required=True)

    def cmd(name, help_):
        c = ls.add_parser(name, help=help_)
        c.add_argument("--config", required=True)
        return c
    cmd("extract", "interface summaries per solution and unresolved outbound references, from the built database")
    cmd("candidates", "bounded candidate lists with reasons; log of references with no candidate")
    a = cmd("adjudicate", "run the configured adjudicator (mock, replay or a live provider) with the cache; write verdicts and the review queue")
    a.add_argument("--retry-errors", action="store_true", help="re-run requests whose cached response is invalid")
    r = cmd("run", "extract, candidates and adjudicate")
    r.add_argument("--retry-errors", action="store_true")

    m = cmd("choose-model", "show the recorded model choice of the task, or make it (a live provider, llm.model_selection auto)")
    m.add_argument("--refresh", action="store_true", help="choose again (one selection call) and replace the recorded choice")

    rv = ls.add_parser("review", help="the review queue and bulk decisions")
    rs = rv.add_subparsers(dest="review_cmd", required=True)
    for name, help_ in (("show", "re-render reports/review/queue.{jsonl,md} and print the summary"),
                        ("approve", "approve the selected entries: they become LIKELY_* edges at the next apply or build"),
                        ("reject", "reject the selected entries: suppressed, never loaded, never queued again")):
        c = rs.add_parser(name, help=help_)
        c.add_argument("--config", required=True)
        if name == "show":
            continue
        c.add_argument("--ids", nargs="+", default=[], metavar="ID", help="reference ids (r_...)")
        c.add_argument("--min-confidence", type=float)
        c.add_argument("--max-confidence", type=float)
        c.add_argument("--kind", action="append", default=[], help="unresolved kind, repeatable (sql_object_not_found, progid_not_found, ...)")
        c.add_argument("--family", action="append", default=[], help="sql, com, ibatis, type, include")
        c.add_argument("--bucket", action="append", default=[], help="low_confidence, uncalibrated, ambiguous, none, error (accepted with --include-accepted)")
        c.add_argument("--solution", action="append", default=[])
        c.add_argument("--include-accepted", action="store_true", help="also select verdicts that were auto-accepted (to reject a wrong one)")
        c.add_argument("--all", action="store_true", help="select every pending entry (needed when no other filter is given)")
        c.add_argument("--candidate", help="approve this candidate of the one selected reference (for ambiguous, none and error entries)")
        c.add_argument("--reviewer", required=True, help="your name, stored with the decision")
        c.add_argument("--date", help="YYYY-MM-DD (default: today, UTC)")
        c.add_argument("--note", default="")
        c.add_argument("--dry-run", action="store_true")
    cmd("apply", "write the LIKELY_* edges (accepted verdicts and approvals) into the built database")
    k = cmd("calibrate", "score verdicts against a labelled set; precision and recall by threshold; a proposed threshold")
    k.add_argument("--labels", required=True, help="labelled set (JSONL), see llmlink/calibrate.py")
    k.add_argument("--target-precision", type=float, default=0.95)
    k.add_argument("--verdicts", help="default: <output.dir>/llm/verdicts.jsonl")
    k.add_argument("--candidates", help="default: <output.dir>/llm/candidates.jsonl")
    k.add_argument("--no-candidates", help="default: <output.dir>/llm/no-candidates.jsonl")


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True))


def run_llm(args) -> int:
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(e, file=sys.stderr)
        return EXIT_CONFIG
    try:
        return _dispatch(args, cfg)
    except ProviderNotConfigured as e:
        print(f"cannot adjudicate: {e}", file=sys.stderr)
        return EXIT_FAILED
    except BudgetExhausted as e:                       # the cap was reached before the first request (the model choice used it up)
        print(f"stopped: {e}. Nothing was adjudicated; raise the cap and run the same command again", file=sys.stderr)
        return EXIT_INCOMPLETE
    except ModelSelectionError as e:
        print(f"llm {args.llm_cmd} failed: {e}", file=sys.stderr)
        return EXIT_CONFIG
    except (pipeline.PipelineError, AdjudicatorError, calib.LabelError, ValueError, RuntimeError, OSError) as e:
        print(f"llm {args.llm_cmd} failed: {e}", file=sys.stderr)
        return EXIT_FAILED


def _dispatch(args, cfg) -> int:
    c = args.llm_cmd
    if c == "extract":
        _print(pipeline.run_extract(cfg))
    elif c == "candidates":
        _print(pipeline.run_candidates(cfg))
    elif c == "adjudicate":
        res = pipeline.run_adjudicate(cfg, retry_errors=args.retry_errors)
        _print(res)
        return _after_run(res)
    elif c == "run":
        res = pipeline.run_all(cfg, retry_errors=args.retry_errors)
        _print(res)
        return _after_run(res["adjudicate"])
    elif c == "choose-model":
        _print(pipeline.run_choose_model(cfg, refresh=args.refresh))
    elif c == "review":
        return _review(args, cfg)
    elif c == "apply":
        rep = loading.apply_to_database(cfg.output.dir, cfg.llm, load_schema())
        rep["review_queue"] = queue.write_queue(cfg.output.dir, cfg.llm)
        _print(rep)
    elif c == "calibrate":
        return _calibrate(args, cfg)
    return EXIT_OK


def _after_run(res: dict) -> int:
    """A spending cap that stopped the run is not a failure of the tool but the run is incomplete: say so and exit with its own code."""
    if res.get("stopped"):
        print(f"stopped: {res['stopped']}. {res.get('not_run', 0)} request(s) are not done; finished ones are cached, so rerunning the same command "
              "(after raising the cap) continues from there", file=sys.stderr)
        return EXIT_INCOMPLETE
    return EXIT_OK


def _review(args, cfg) -> int:
    out = cfg.output.dir
    if args.review_cmd == "show":
        _print(queue.write_queue(out, cfg.llm, len(read_jsonl_list(llm_dir(out) / "no-candidates.jsonl"))))
        print(f"see {out / 'reports' / 'review' / 'queue.md'}")
        return EXIT_OK
    selectors = bool(args.ids or args.kind or args.family or args.bucket or args.solution or args.min_confidence is not None
                     or args.max_confidence is not None)
    if not selectors and not args.all:
        print("select what to decide: --ids, --kind, --family, --bucket, --solution, --min-confidence/--max-confidence, or --all", file=sys.stderr)
        return EXIT_FAILED
    verdicts, decisions = queue.load_verdicts(out), queue.load_decisions(out)
    sel = queue.select(verdicts, decisions, cfg.llm, ids=args.ids, min_confidence=args.min_confidence, max_confidence=args.max_confidence,
                       kinds=args.kind, families=args.family, buckets=args.bucket, solutions=args.solution, include_accepted=args.include_accepted)
    if args.dry_run:
        _print({"would_decide": args.review_cmd, "selected": len(sel), "ids": [v["id"] for v in sel][:200]})
        return EXIT_OK
    res = queue.decide(out, cfg.llm, args.review_cmd, sel, reviewer=args.reviewer, date=args.date, candidate=args.candidate, note=args.note)
    res["selected"] = len(sel)
    res["ids"] = res["ids"][:200]
    if args.ids:                                     # an id that was not selected is unknown, already decided, or auto-accepted (see --include-accepted)
        res["ids_not_selected"] = sorted(set(args.ids) - {v["id"] for v in sel})
    res["review_queue"] = queue.write_queue(out, cfg.llm)
    _print(res)
    print("decisions are stored in llm/decisions.jsonl; run `legacy-graph llm apply` (or the next build with llm.enabled) to load them")
    return EXIT_OK


def _calibrate(args, cfg) -> int:
    d = llm_dir(cfg.output.dir)
    labels = calib.load_labels(Path(args.labels))
    verdicts = read_jsonl_list(Path(args.verdicts) if args.verdicts else d / "verdicts.jsonl")
    items = read_jsonl_list(Path(args.candidates) if args.candidates else d / "candidates.jsonl")
    none = read_jsonl_list(Path(args.no_candidates) if args.no_candidates else d / "no-candidates.jsonl")
    rep = calib.score(labels, verdicts, items, none, args.target_precision, cfg.llm.threshold, cfg.llm.threshold_model)
    reports = cfg.output.dir / "reports"
    atomic_write_bytes(reports / "llm-calibration.json", (json.dumps(rep, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    text = calib.render(rep)
    atomic_write_bytes(reports / "llm-calibration.md", text.encode("utf-8"))
    print(text)
    return EXIT_OK
