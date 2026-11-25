"""Calibration tooling (design doc 8.2: "calibrate on a hand-labelled set before running at scale; set the auto-load threshold from measured precision").

A labelled set is a JSONL file, one record per reference:

    {"ref": "r_0123456789abcdef", "true": "<candidate node id>" | "none", "labeller": "a name", "labeller_type": "human" | "ai" | "synthetic",
     "date": "YYYY-MM-DD", "note": "optional"}

`ref` may be replaced by the natural key `"from": "<node id>", "kind": "...", "text": "..."` (what a person can read in the unresolved report).
`true` is the node id the reference really names, or `none` when no candidate is right. `labeller_type` says who made the label; a report over
labels that are not all `human` says so in its first lines: such labels are proposals, not ground truth.

`calibrate` scores the adjudicator's verdicts against the labels:

  * for every threshold t: precision = TP / (TP + FP) over the verdicts that would load at t, recall = TP / (labelled true links), both with
    Wilson 95% intervals; TP is a verdict at or above t naming the labelled node, FP any other verdict at or above t;
  * candidate recall: of the labelled true links, how many had the true node in the candidate list (a link candidate generation never offered
    cannot be found by any model);
  * a PROPOSED threshold for a target precision: the lowest t whose precision is at least the target (point estimate) and the lowest whose Wilson
    lower bound is (conservative). A proposal only. The project owner chooses the threshold.

A calibration belongs to ONE model: the verdicts must all come from the same model (otherwise it is refused), the report says which model every number
belongs to, and when the configuration binds its threshold to a model (`llm.threshold_model`) that is another one, the report says that this threshold
is not applied to these verdicts (they are queued as `uncalibrated`; see queue.bucket_of).
"""
from __future__ import annotations

import datetime
import math
from collections import Counter
from pathlib import Path

from .model import CHOICE_NONE, read_jsonl_list, ref_id

LABELLER_TYPES = ("human", "ai", "synthetic")


class LabelError(ValueError):
    pass


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for k successes in n trials; (0, 1) for n = 0."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def load_labels(path: Path) -> dict[str, dict]:
    """The labels keyed by reference id; every problem in the file is reported at once."""
    errs, out = [], {}
    for no, rec in enumerate(read_jsonl_list(path), 1):
        w = f"{path}: record {no}"
        rid = rec.get("ref")
        if rid is None and all(isinstance(rec.get(k), str) and rec.get(k) for k in ("from", "kind", "text")):
            rid = ref_id(rec["from"], rec["kind"], rec["text"])
        if not isinstance(rid, str) or not rid:
            errs.append(f"{w}: needs 'ref' or the natural key 'from', 'kind' and 'text'")
            continue
        if not isinstance(rec.get("true"), str) or not rec["true"]:
            errs.append(f"{w}: 'true' must be a node id or 'none'")
        if not isinstance(rec.get("labeller"), str) or not rec["labeller"].strip():
            errs.append(f"{w}: 'labeller' is required")
        if rec.get("labeller_type") not in LABELLER_TYPES:
            errs.append(f"{w}: 'labeller_type' must be one of {list(LABELLER_TYPES)}")
        try:
            datetime.date.fromisoformat(str(rec.get("date")))
        except ValueError:
            errs.append(f"{w}: 'date' must be YYYY-MM-DD")
        if rid in out:
            errs.append(f"{w}: reference {rid} is labelled twice")
        out[rid] = rec
    if errs:
        raise LabelError("invalid label file:\n  " + "\n  ".join(errs))
    return out


def _predicted(v: dict | None, t: float) -> str | None:
    if v and v.get("status") == "ok" and v.get("choice") not in (None, CHOICE_NONE, "ambiguous") and v["confidence"] >= t:
        return v["choice"]
    return None


def verdict_models(verdicts: list[dict]) -> list[str]:
    return sorted({v["model"] for v in verdicts if isinstance(v.get("model"), str) and v["model"]})


def score(labels: dict[str, dict], verdicts: list[dict], candidate_items: list[dict] | None = None, no_candidates: list[dict] | None = None,
          target_precision: float = 0.95, configured_threshold: float | None = None, threshold_model: str | None = None) -> dict:
    models = verdict_models(verdicts)
    if len(models) > 1:
        raise LabelError(f"the verdicts come from more than one model ({', '.join(models)}); a calibration belongs to one model: "
                         "run `llm adjudicate` for one model and calibrate that")
    model = models[0] if models else None
    by_ref = {v["id"]: v for v in verdicts}
    cands = {i["reference"]["id"]: {c["id"] for c in i["candidates"]} for i in (candidate_items or [])}
    nocand = {r["id"] for r in (no_candidates or [])}
    positives = {r: l["true"] for r, l in labels.items() if l["true"] != CHOICE_NONE}
    negatives = [r for r, l in labels.items() if l["true"] == CHOICE_NONE]
    unmatched = sorted(r for r in labels if r not in by_ref and r not in nocand and r not in cands)

    ts = sorted({0.0, *(v["confidence"] for v in verdicts if v.get("status") == "ok" and v.get("choice") not in (CHOICE_NONE, "ambiguous"))})
    curve = []
    for t in ts:
        tp = fp = 0
        for r, lab in labels.items():
            p = _predicted(by_ref.get(r), t)
            if p is None:
                continue
            if lab["true"] == p:
                tp += 1
            else:
                fp += 1
        fn = len(positives) - tp
        plo, phi = wilson(tp, tp + fp)
        rlo, rhi = wilson(tp, len(positives))
        curve.append({"threshold": t, "loaded": tp + fp, "tp": tp, "fp": fp, "fn": fn,
                      "precision": round(tp / (tp + fp), 4) if tp + fp else None, "precision_lo": round(plo, 4), "precision_hi": round(phi, 4),
                      "recall": round(tp / len(positives), 4) if positives else None, "recall_lo": round(rlo, 4), "recall_hi": round(rhi, 4)})

    def first(pred):
        for row in curve:
            if row["loaded"] and pred(row):
                return row
        return None
    point = first(lambda r: r["precision"] >= target_precision)
    cons = first(lambda r: r["precision_lo"] >= target_precision)
    have = sum(1 for r, c in positives.items() if c in cands.get(r, ()))
    no_cand_pos = sum(1 for r in positives if r in nocand)
    crlo, crhi = wilson(have, len(positives))
    types = Counter(l["labeller_type"] for l in labels.values())
    return {
        "model": model,
        "configured": {"threshold": configured_threshold, "threshold_model": threshold_model,
                       "applies_to_these_verdicts": threshold_model is None or threshold_model == model},
        "labels": {"total": len(labels), "true_links": len(positives), "none": len(negatives), "by_labeller_type": dict(sorted(types.items())),
                   "labellers": sorted({l["labeller"] for l in labels.values()}), "all_human": set(types) == {"human"},
                   "without_verdict_or_candidates": unmatched},
        "candidate_recall": {"true_links": len(positives), "true_node_in_candidates": have, "no_candidate_at_all": no_cand_pos,
                             "candidates_without_the_true_node": len(positives) - have - no_cand_pos,
                             "recall": round(have / len(positives), 4) if positives else None, "lo": round(crlo, 4), "hi": round(crhi, 4)},
        "curve": curve,
        "target_precision": target_precision,
        "proposal": {"note": "A proposal only. The project owner decides the threshold.",
                     "point_estimate": ({"threshold": point["threshold"], "precision": point["precision"], "loaded": point["loaded"], "recall": point["recall"]}
                                        if point else None),
                     "conservative_wilson_lower_bound": ({"threshold": cons["threshold"], "precision_lo": cons["precision_lo"], "loaded": cons["loaded"],
                                                          "recall": cons["recall"]} if cons else None),
                     "unreachable": point is None},
    }


def render(report: dict) -> str:
    lab, cr, prop = report["labels"], report["candidate_recall"], report["proposal"]
    out = ["# LLM linker calibration", ""]
    cfgd = report.get("configured", {})
    out += [f"**Model: {report.get('model') or '(no verdicts)'}.** Every number below belongs to this model only; a threshold calibrated here is not evidence for another model.", ""]
    if cfgd.get("threshold_model") is not None and not cfgd.get("applies_to_these_verdicts"):
        out += [f"**The configured threshold {cfgd.get('threshold')} is bound to model {cfgd['threshold_model']} (llm.threshold_model), not to this one:** "
                "it is not applied to these verdicts, which are queued as `uncalibrated`.", ""]
    elif cfgd.get("threshold_model") is None and cfgd.get("threshold") is not None:
        out += [f"The configured threshold {cfgd['threshold']} is not bound to a model (llm.threshold_model is not set).", ""]
    if not lab["all_human"]:
        out += ["**These labels were not all made by a human** "
                f"({', '.join(f'{k}: {v}' for k, v in lab['by_labeller_type'].items())}). Real calibration needs a human-labelled set; "
                "treat every number below as a demonstration of the tooling, not as evidence of model accuracy.", ""]
    out += [f"- labels: {lab['total']} ({lab['true_links']} true links, {lab['none']} none); labellers: {', '.join(lab['labellers'])}",
            f"- candidate recall: {cr['true_node_in_candidates']} of {cr['true_links']} true links had the true node in the candidate list "
            f"({cr['recall']}, Wilson 95% {cr['lo']} to {cr['hi']}); {cr['no_candidate_at_all']} had no candidate at all, "
            f"{cr['candidates_without_the_true_node']} had candidates without the true node"]
    if lab["without_verdict_or_candidates"]:
        out.append(f"- labelled references with no verdict and not in the candidate or no-candidate logs: {len(lab['without_verdict_or_candidates'])}")
    out += ["", f"## Precision and recall by threshold (target precision {report['target_precision']})", "",
            "| threshold | loaded | TP | FP | FN | precision | 95% interval | recall | 95% interval |", "|---|---|---|---|---|---|---|---|---|"]
    for r in report["curve"]:
        out.append(f"| {r['threshold']} | {r['loaded']} | {r['tp']} | {r['fp']} | {r['fn']} | {'' if r['precision'] is None else r['precision']} | "
                   f"{r['precision_lo']} to {r['precision_hi']} | {'' if r['recall'] is None else r['recall']} | {r['recall_lo']} to {r['recall_hi']} |")
    out += ["", "## Proposed threshold", "", prop["note"], ""]
    if prop["unreachable"]:
        out.append(f"No threshold reaches precision {report['target_precision']} on this set: more labels, or better candidates or a better model, are needed.")
    else:
        p = prop["point_estimate"]
        out.append(f"- point estimate: {p['threshold']} (precision {p['precision']}, {p['loaded']} links loaded, recall {p['recall']})")
        c = prop["conservative_wilson_lower_bound"]
        out.append(f"- conservative (Wilson lower bound at least the target): " + (f"{c['threshold']} (lower bound {c['precision_lo']}, {c['loaded']} loaded, recall {c['recall']})"
                                                                                   if c else "none: the set is too small to show it"))
    return "\n".join(out) + "\n"
