"""Candidate generation (design doc 8.2 step 3): for each unresolved reference, a BOUNDED list of possible targets in other solutions, each with
the rule that proposed it. No model.

Rules, strongest first (a candidate keeps the strongest rule that fired; the score is the rule's, not a probability):

  exact_name        1.00  the same name, case-insensitively, with the qualifiers (schema, database, library, namespace) not contradicting
  normalized_name   0.90  equal after removing case, `_`, `-`, spaces, brackets and a type prefix (usp_, tbl, vw ...); a different schema or database
                          prefix is ignored (noted as qualifier_differs, and penalised for ProgIDs, types and files where the library or namespace matters)
  token_set         0.88  the same words in another order (`OrderArchive`, `ArchiveOrder`)
  fuzzy_name        <0.89 similarity (difflib ratio) of the normalised names at least `fuzzy_threshold`
  keyword           0.40-0.70 for references nothing above matched: at least two shared content words
  hint_literal      0.50  a late-bound expression whose string literals name the library or class (`"Acme." & kind`)

A low-specificity name (too short, generic words such as GetUser or Utils, listed, or defined in many solutions) is proposed only with
corroboration: a project reference from the reference's solution to the candidate's, a database both use, or the same namespace or library.
Without it the reference goes to the no-candidate log, as does every reference nothing matched, so candidate recall can be measured.

Extension point: `SOURCES` maps a source name to a function `(reference, parsed, index, cfg) -> {entry_index: (score, [reasons])}`. An embedding
search would be registered there (stage 2, if the owner decides on one); it is not built.
"""
from __future__ import annotations

import difflib
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from . import names
from .model import FAMILIES
from .names import Parsed
from .settings import LlmCfg

FAMILY_CATEGORIES = {"sql": ("tables", "procedures"), "com": ("com_progids",), "ibatis": ("ibatis_ids",), "type": ("types", "com_progids"),
                     "include": ("asp_pages",)}
QUALIFIER_SENSITIVE = {"com", "type", "include"}
MAX_TOKEN_FANOUT = 300             # a word shared by more entries than this does not narrow anything down: it is not used to find candidates
MAX_POOL = 400
MAX_PREFIX_SCAN = 2000           # normalised names examined per reference in the typo and plural scan
SCORES = {"exact_name": 1.0, "normalized_name": 0.9, "token_set": 0.88}


@dataclass
class Entry:
    id: str
    label: str
    name: str
    solution: str
    file: str | None
    line: int | None
    parsed: Parsed
    props: dict = field(default_factory=dict)
    ctoks: frozenset = frozenset()

    @property
    def database(self) -> str | None:
        d = self.parsed.extra.get("database") or self.props.get("database")
        return str(d).casefold() if d and d != "_" else None


@dataclass
class Index:
    family: str
    entries: list[Entry]
    by_exact: dict[str, list[int]]
    by_norm: dict[str, list[int]]
    by_token: dict[str, list[int]]
    by_prefix: dict[str, list[str]]                  # first three characters of a normalised name -> the normalised names (for typos and plurals)
    solutions_of_name: dict[str, set[str]]           # normalised name -> solutions that define it (for the "common name" test)


def build_indexes(summaries: dict) -> dict[str, Index]:
    out = {}
    for fam, cats in FAMILY_CATEGORIES.items():
        entries: list[Entry] = []
        seen = set()
        for skey, sol in sorted(summaries.get("solutions", {}).items()):
            for cat in cats:
                for it in sol.get(cat, ()):
                    if (it["id"], skey) in seen or it["label"] not in FAMILIES[fam].labels:
                        continue
                    seen.add((it["id"], skey))
                    p = names.parse_entry(fam, it["label"], it["name"], it["id"], it.get("props", {}), it.get("file"))
                    if not p.name:
                        continue
                    entries.append(Entry(it["id"], it["label"], it["name"], skey, it.get("file"), it.get("line"), p, it.get("props", {}),
                                         frozenset(names.content_tokens(p.name))))
        by_exact, by_norm, by_token = defaultdict(list), defaultdict(list), defaultdict(list)
        sols: dict[str, set[str]] = defaultdict(set)
        for i, e in enumerate(entries):
            by_exact[e.parsed.name.casefold()].append(i)
            by_norm[e.parsed.n].append(i)
            if e.parsed.n_noprefix != e.parsed.n:
                by_norm[e.parsed.n_noprefix].append(i)
            for t in e.ctoks:
                by_token[t].append(i)
            sols[e.parsed.n_noprefix].add(e.solution)
        by_prefix: dict[str, list[str]] = defaultdict(list)
        for k in sorted(by_norm):
            by_prefix[k[:3]].append(k)
        out[fam] = Index(fam, entries, dict(by_exact), dict(by_norm), dict(by_token), dict(by_prefix), dict(sols))
    return out


# ---------------------------------------------------------------------------------------------------------- the rules
def _qualifiers_compatible(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """True when one qualifier chain is empty or a trailing part of the other (`dbo` vs `shop.dbo`, `acme` vs `acme`)."""
    if not a or not b:
        return True
    n = min(len(a), len(b))
    return a[-n:] == b[-n:]


def _name_source(ref: dict, p: Parsed, ix: Index, cfg: LlmCfg) -> dict[int, tuple[float, list[str]]]:
    found: dict[int, tuple[float, list[str]]] = {}
    if not p.name:
        return found
    sensitive = ix.family in QUALIFIER_SENSITIVE

    def add(i: int, rule: str, score: float) -> None:
        e = ix.entries[i]
        reasons = [rule]
        if not _qualifiers_compatible(p.qualifiers, e.parsed.qualifiers):
            reasons.append(f"qualifier_differs:ref={'.'.join(p.qualifiers)};candidate={'.'.join(e.parsed.qualifiers)}")
            score *= 0.75 if sensitive else 0.97
        elif p.qualifiers and e.parsed.qualifiers and rule != "exact_name":
            reasons.append("qualifiers_agree")
        if i not in found or score > found[i][0]:
            found[i] = (round(score, 3), reasons)

    for i in ix.by_exact.get(p.name.casefold(), ()):
        e = ix.entries[i]
        if sensitive and not _qualifiers_compatible(p.qualifiers, e.parsed.qualifiers):
            add(i, "normalized_name", SCORES["normalized_name"])           # same name, other library or namespace: not "exact"
        else:
            add(i, "exact_name", SCORES["exact_name"])
    for key in {p.n, p.n_noprefix}:
        if len(key) >= 3:
            for i in ix.by_norm.get(key, ()):
                add(i, "normalized_name", SCORES["normalized_name"])
    pool: set[int] = set()
    ctoks = set(names.content_tokens(p.name))
    for t in ctoks:
        ids_ = ix.by_token.get(t, ())
        if len(ids_) <= MAX_TOKEN_FANOUT:
            pool.update(ids_)
    nn = p.n_noprefix
    if len(nn) >= 4:
        for i in list(ix.by_norm.get(nn, ())):
            pool.add(i)
    pool_list = sorted(pool)[:MAX_POOL]
    for i in pool_list:
        if i in found:
            continue
        e = ix.entries[i]
        if ctoks and ctoks == set(e.ctoks) and len(ctoks) >= 2:
            add(i, "token_set", SCORES["token_set"])
            continue
        en = e.parsed.n_noprefix
        sm = difflib.SequenceMatcher(None, nn, en)
        if sm.real_quick_ratio() < cfg.fuzzy_threshold or sm.quick_ratio() < cfg.fuzzy_threshold:
            continue
        r = sm.ratio()
        if r >= cfg.fuzzy_threshold:
            add(i, f"fuzzy_name:{r:.2f}", min(r, 0.89) * 0.99)
    # similar names that share no word (a plural, a typo) are not in the token pool: look at same-length-ish names starting alike
    if len(nn) >= 5:
        for en in ix.by_prefix.get(nn[:3], ())[:MAX_PREFIX_SCAN]:
            if abs(len(en) - len(nn)) > max(2, len(nn) // 4):
                continue
            for i in ix.by_norm[en][:50]:
                if i in found:
                    continue
                sm = difflib.SequenceMatcher(None, nn, ix.entries[i].parsed.n_noprefix)
                if sm.real_quick_ratio() >= cfg.fuzzy_threshold and sm.quick_ratio() >= cfg.fuzzy_threshold:
                    r = sm.ratio()
                    if r >= cfg.fuzzy_threshold:
                        add(i, f"fuzzy_name:{r:.2f}", min(r, 0.89) * 0.99)
    return found


def _keyword_source(ref: dict, p: Parsed, ix: Index, cfg: LlmCfg) -> dict[int, tuple[float, list[str]]]:
    found: dict[int, tuple[float, list[str]]] = {}
    if p.name:
        ctoks = set(names.content_tokens(p.name))
        if len(ctoks) >= 2:
            counts: dict[int, int] = defaultdict(int)
            for t in ctoks:
                ids_ = ix.by_token.get(t, ())
                if len(ids_) <= MAX_TOKEN_FANOUT:
                    for i in ids_:
                        counts[i] += 1
            for i, c in counts.items():
                if c >= 2:
                    shared = sorted(ctoks & set(ix.entries[i].ctoks))
                    found[i] = (round(min(0.4 + 0.1 * c, 0.7), 3), ["keyword:" + ",".join(shared)])
        return found
    hint = {t for lit in p.hint_literals for t in names.content_tokens(lit)}
    if hint:
        for i, e in enumerate(ix.entries):
            if hint <= set(names.content_tokens(".".join((*e.parsed.qualifiers, e.parsed.name)))):
                found[i] = (0.5, ["hint_literal:" + ",".join(sorted(hint))])
    return found


SOURCES: dict[str, Callable] = {"name": _name_source, "keyword": _keyword_source}


# ---------------------------------------------------------------------------------------------------------- corroboration
def corroboration(ref: dict, p: Parsed, e: Entry, links: dict) -> list[str]:
    out = []
    refs_of = links.get("solution_references", {})
    dbs_of = links.get("solution_databases", {})
    if any(e.solution in refs_of.get(s, ()) for s in ref["solutions"]):
        out.append("project_reference")
    ref_dbs = {d for s in ref["solutions"] for d in dbs_of.get(s, ())}
    if p.extra.get("database"):
        ref_dbs.add(str(p.extra["database"]).casefold())
    e_dbs = set(dbs_of.get(e.solution, ()))
    if e.database:
        e_dbs.add(e.database)
    if ref_dbs & e_dbs:
        out.append("shared_database")
    if ref["family"] != "sql" and p.qualifiers and p.qualifiers == e.parsed.qualifiers:
        out.append("namespace")
    return out


# ---------------------------------------------------------------------------------------------------------- the whole step
def generate(ref: dict, indexes: dict[str, Index], links: dict, cfg: LlmCfg,
             extra_sources: dict[str, Callable] | None = None) -> tuple[list[dict], dict | None]:
    """Candidates for one reference, bounded by `cfg.max_candidates`, and, when there are none, the log record that says why."""
    ix = indexes[ref["family"]]
    p = names.parse_reference(ref["kind"], ref["family"], ref["text"])
    sources = dict(SOURCES)
    sources.update(extra_sources or {})
    merged: dict[int, tuple[float, list[str]]] = {}
    for name_, fn in sources.items():
        if name_ == "keyword" and merged:
            continue                                               # keywords are for leftovers
        for i, (score, reasons) in fn(ref, p, ix, cfg).items():
            if i not in merged or score > merged[i][0]:
                merged[i] = (score, reasons)
    own = set(ref["solutions"])
    cross_only = ref["scope"] == "cross"
    eligible = {i: v for i, v in merged.items()
                if ix.entries[i].id != ref["from"] and (not cross_only or ix.entries[i].solution not in own)}
    log = {"id": ref["id"], "kind": ref["kind"], "family": ref["family"], "text": ref["text"], "from": ref["from"], "solution": ref["solution"],
           "file": ref["file"], "line": ref["line"]}
    if not ix.entries:
        return [], {**log, "reason": "no_interface_entries_for_family"}
    if not eligible:
        reason = "no_name_to_match" if not p.name and not p.hint_literals else "no_name_match"
        return [], {**log, "reason": reason}
    extra_names = frozenset(cfg.low_specificity_names)
    common = len(ix.solutions_of_name.get(p.n_noprefix, ()))
    low = names.is_low_specificity(p, cfg.min_name_length, extra_names, common, cfg.common_name_solutions) if p.name else None
    cands, dropped = [], []
    for i, (score, reasons) in eligible.items():
        e = ix.entries[i]
        corr = corroboration(ref, p, e, links)
        cand_low = None
        if score < SCORES["normalized_name"]:
            cand_low = names.is_low_specificity(e.parsed, cfg.min_name_length, extra_names,
                                                len(ix.solutions_of_name.get(e.parsed.n_noprefix, ())), cfg.common_name_solutions)
        if (low or cand_low) and not corr:
            dropped.append(e.id)
            continue
        cands.append({"id": e.id, "label": e.label, "name": e.name, "solution": e.solution, "file": e.file, "line": e.line, "score": score,
                      "reasons": reasons + ([f"low_specificity:{low or cand_low}"] if (low or cand_low) else []), "corroboration": corr,
                      "same_solution": e.solution in own})
    if not cands:
        return [], {**log, "reason": "low_specificity_uncorroborated", "low_specificity": low or "candidate", "dropped": sorted(dropped)[:5]}
    cands.sort(key=lambda c: (-c["score"], c["solution"], c["id"]))
    if len(cands) > cfg.max_candidates:
        for c in cands[:1]:
            c["truncated_from"] = len(cands)
        cands = cands[:cfg.max_candidates]
    return cands, None


def run(references: list[dict], summaries: dict, cfg: LlmCfg) -> tuple[list[dict], list[dict]]:
    """(items, no_candidates): `items` are `{"reference": ..., "candidates": [...]}` in reference order."""
    indexes = build_indexes(summaries)
    links = summaries.get("links", {})
    items, none = [], []
    for ref in references:
        cands, log = generate(ref, indexes, links, cfg)
        if cands:
            items.append({"reference": ref, "candidates": cands})
        else:
            none.append(log)
    return items, none
