# Cross-solution LLM linker, stage 1 (Phase 9)

Status: **stage 1 done, stage 2 gated.** Stage 1 is everything that needs no model: extraction, candidate generation, the adjudication interface with a deterministic mock and a record/replay cassette, the guardrails and loading of `LIKELY_*` edges, the review queue with bulk decisions, calibration tooling and the safety tests. **No real model has been called, no API key was read, no LLM SDK is installed, and no code path touches the network** (tests enforce the last point). A real provider is stage 2, after the project owner's decisions listed in the decision gate below.

**Every label in this repository's calibration fixture was made by an AI assistant (Claude), not by a human.** The design requires a hand-labelled set before the threshold is chosen ("hand-label a calibration set first"); real calibration needs a human. The fixture shows that the tooling works. It is **not evidence of how accurate any model is**: its adjudicator is a rule-based mock, and the references are invented to exercise the rules.

## What it does

The deterministic linkers (section 8.1 of the design doc) leave what they cannot settle in the `unresolved` table with a reason: a ProgID nobody defines (`progid_not_found`), a SQL name that exists nowhere or in several places (`sql_object_not_found`, `sql_object_ambiguous`), an include that is missing or built from a variable, a `CreateObject(variable)`. In a mono-repo of many solutions some of those are real links under another spelling: a table renamed in another solution, a plural, a type prefix, a library renamed. Stage 1 finds the *candidates* for each such reference by rules, lets an **adjudicator** pick one candidate, `none` or `ambiguous` in a fixed JSON schema, and loads only the confident picks as `LIKELY_*` edges. Everything else goes to a review queue where people approve or reject in bulk. Approved decisions are stored and replayed on every rebuild.

```
built database ──extract──► summaries.json + references.jsonl ──candidates──► candidates.jsonl + no-candidates.jsonl
                                                                                   │
                       reports/review/queue.{jsonl,md} ◄── verdicts.jsonl ◄── adjudicate (mock | replay | [stage 2: real provider])
                              │                                │
                  review approve / reject                      │
                              ▼                                ▼
                        decisions.jsonl ─────────────►  apply / build with llm.enabled  ──►  LIKELY_* edges (evidence_class llm, model, prompt_version)
```

Code: `src/legacy_graph/llmlink/` (`extract.py`, `candidates.py`, `adjudicate.py`, `queue.py`, `loading.py`, `calibrate.py`, `pipeline.py`, `cli.py`, `settings.py`, `names.py`, `model.py`). Tests: `tests/unit/test_llmlink_*.py` and `tests/e2e/test_llmlink_pipeline.py`. Fixture: `tests/llm_repo.py` (the real baseline repository `shop` plus a second, synthetic repository `legacy`), labels `tests/llm-eval/labels.jsonl`.

All files live under `<output.dir>/llm/` (persistent: a rebuild recreates `db/`, `reports/` and `work/` and leaves `llm/` alone) and `<output.dir>/reports/review/` (recreated by every build). The tool writes nothing outside `output.dir`. The database schema is unchanged (`user_version` stays 1, no table changed): `LIKELY_*` edges are ordinary rows of `edges` with `evidence_class` `llm`, a `models` row and a `prompt_version`.

## Commands

All take `--config` (the build configuration). Without an `llm` section in it, nothing changes anywhere.

| Command | What it does |
|---|---|
| `legacy-graph llm extract` | Reads the built database read-only. Writes `llm/summaries.json` (interface summary per solution plus the links between solutions) and `llm/references.jsonl` (unresolved outbound references). |
| `legacy-graph llm candidates` | Writes `llm/candidates.jsonl` (one request-to-be per reference with at least one candidate) and `llm/no-candidates.jsonl` (every reference with none, with the reason: the log that measures candidate recall). |
| `legacy-graph llm adjudicate [--retry-errors]` | Runs the configured adjudicator (`llm.provider`: `mock` or `replay`; `none` refuses) with the cache. Writes `llm/verdicts.jsonl`, `llm/none-verdicts.jsonl`, `llm/cache/` and the review queue. |
| `legacy-graph llm run` | The three above. |
| `legacy-graph llm review show` | Re-renders `reports/review/queue.{jsonl,md}` and prints the counts. |
| `legacy-graph llm review approve\|reject` | Bulk decision by `--ids`, `--min-confidence`/`--max-confidence`, `--kind`, `--family`, `--bucket`, `--solution`, or `--all`; `--reviewer` is required, `--date`, `--note`, `--dry-run`, and `--candidate NODE_ID` to approve one named candidate of one ambiguous, none or error entry. `--include-accepted` also selects auto-accepted verdicts (to reject a wrong one). |
| `legacy-graph llm apply` | Writes the `LIKELY_*` edges (accepted verdicts and approvals) into the built database and updates the manifest. Idempotent; the result is byte for byte what a full rebuild with the same stored files gives. |
| `legacy-graph llm calibrate --labels FILE [--target-precision 0.95]` | Scores the verdicts against a labelled set; writes `reports/llm-calibration.{json,md}`. |

Example on the fixture (mock adjudicator; see the formats below):

```
$ legacy-graph llm run --config config.json
... "extract": {"references": 30, "solutions": 4, ...}, "candidates": {"with_candidates": 20, "without_candidates": 10, "candidate_pairs": 21, ...},
    "adjudicate": {"requests": 20, "calls": 20, "cache_hits": 0, "accepted_by_threshold": 9, "pending": 11, ...}
$ legacy-graph llm review approve --config config.json --bucket low_confidence --kind sql_object_not_found --min-confidence 0.88 --reviewer dana
{"decided": 6, "review_queue": {"pending": 5, ...}, ...}
$ legacy-graph llm apply --config config.json         # or: set llm.enabled and run `legacy-graph build`
{"auto_loaded": 9, "approved_loaded": 6, "edges": 15, "edges_added": 15, ...}
```

A build with `"llm": {"enabled": true}` runs an `llm` stage after the link stage: it replays `llm/verdicts.jsonl` and `llm/decisions.jsonl` through the assembler's `add_edges` (**no model call, ever, in a build**) and re-renders the review queue; the coverage report lists the stage's counts under "Linkers" as `llm-linker`.

## Configuration (optional, off by default)

```json
"llm": {
  "enabled": false, "provider": "none", "model": "mock-adjudicator-1", "cassette": null, "record": false,
  "threshold": 0.9, "approved_confidence": 0.85, "max_candidates": 5, "fuzzy_threshold": 0.85,
  "include_snippets": false, "snippet_context_lines": 2, "snippet_max_chars": 600, "include_vendor": false,
  "min_name_length": 5, "low_specificity_names": [], "common_name_solutions": 3
}
```

`provider` is `none` (refuses), `mock` or `replay` (reads `cassette`, a path inside `output.dir` or absolute). Any other value is a configuration error. `threshold` 0.9 is a **placeholder**: the owner chooses it after calibration. `include_snippets` is false by default and a snippet is attached only when `output.include_snippets` is also true; it is a few lines around the reference taken from the repository, bounded and passed through the same redaction the query library uses (connection strings, passwords, tokens, keys), and never read from outside the repository.

## Formats

**Reference** (`llm/references.jsonl`), one per distinct (source node, unresolved kind, text):
`{"id": "r_<16 hex of sha256(from, kind, text)>", "kind": "sql_object_not_found", "family": "sql", "text": "dbo.OrdersArchive", "from": "ibatis:Orders.ArchiveOrder", "from_label", "from_name", "solution": "shop/(no solution)", "solutions": [...], "repo", "scope": "cross" | "any", "file": "shop/src/Orders/Maps/Orders.xml", "line": 6, "occurrences": [{file, line}, ...up to 5], "producer", "snippet"?}`.
The id has no line number, so decisions survive edits elsewhere in a file. Families and kinds: `sql` (`sql_object_not_found`, `sql_object_ambiguous`, `sql_not_found`, `sql_ambiguous`, `cross_database_not_in_repository`, `linked_server`), `com` (`progid_not_found`, `progid_ambiguous`, `late_bound_createobject`), `ibatis` (`ibatis_call_ambiguous`, `ibatis_statement_not_found`), `type` (`type_not_found`, `type_ambiguous`, `not_supported_by_project_references`, `unresolved_extends|implements|instantiates`), `include` (`missing_include`, `include_ambiguous`, `unexpanded_include`). A kind not listed (for example `unexpanded_variable`) is counted as `skipped_kind:<kind>` in the extraction statistics, never dropped silently. `scope: "any"` (the narrow section 8.3 cases: late-bound `CreateObject`, includes built from variables or missing, and the `*_ambiguous` kinds) also allows candidates in the reference's own solution; `cross` references only get candidates in other solutions. References of vendor code are skipped unless `include_vendor`.

**Solution.** A node's solution is the one of the project that holds its file (`File -MEMBER_OF_PROJECT-> Project`, whose `solution` comes from the `.sln` or `.vbg`), written `<repo>/<solution name>`; nodes without one are grouped under `<repo>/(no solution)`. Grouping is strict, not guessed: on the fixture the iBATIS map is listed by no project file, so its statements sit in `shop/(no solution)` (a directory-based fallback would be a heuristic; it is not applied).

**Interface summary** (`llm/summaries.json`): per solution `projects`, `assemblies` (output assemblies built by its projects), `tables` (tables and views), `procedures` (procedures and functions), `services` (WSDL services and operations), `com_progids` (VB6 classes with a ProgID or type name), `ibatis_ids`, `asp_pages` (pages and includes), `config_keys`, `types` (public .NET types and JS classes), each entry `{id, label, name, file, line, props}`; plus `links`: `solution_references` (a project of A references a project or assembly of B) and `solution_databases`, the corroboration signals.

**Candidate record** (`llm/candidates.jsonl`): `{"reference": {...}, "candidates": [{"id": "<node id>", "label", "name", "solution", "file", "line", "score", "reasons": [...], "corroboration": [...], "same_solution"}]}`. At most `max_candidates` (5), best first; `truncated_from` says how many there were. Rules (the strongest that fired; the score is the rule's, not a probability): `exact_name` 1.0, `normalized_name` 0.9 (case, `_`, `-`, spaces, brackets, a type prefix such as `usp_`, `tbl`, `vw`; a different schema or database prefix is ignored and noted as `qualifier_differs`, with a 0.75 factor for ProgIDs, types and files where the library or namespace matters), `token_set` 0.88 (the same words reordered), `fuzzy_name:<ratio>` below 0.89 (difflib ratio at least `fuzzy_threshold`), `keyword:<words>` 0.4 to 0.7 (only for references nothing above matched; at least two shared content words), `hint_literal:<words>` 0.5 (a late-bound expression such as `"Acme." & kind` whose literal names the library). **Low specificity** (a name shorter than `min_name_length` after the type prefix, made only of generic words such as `GetUser` or `Utils`, listed in `low_specificity_names`, or defined in `common_name_solutions` solutions) is proposed only with corroboration: `project_reference` (the reference's solution references the candidate's), `shared_database` (a database both use, or named in the text), `namespace` (the same library or namespace); otherwise the reference goes to the no-candidate log as `low_specificity_uncorroborated` with the dropped candidates. No-candidate reasons: `no_name_match`, `no_name_to_match`, `no_interface_entries_for_family`, `low_specificity_uncorroborated`. **Extension point:** `candidates.SOURCES` maps a source name to a function `(reference, parsed, index, cfg) -> {entry: (score, reasons)}`; an embedding search would be registered there. It is not built.

**Adjudication request** (built by `adjudicate.build_request`; exactly these fields): `{"schema": "legacy-graph.llm-request/1", "prompt_version": "xsol-link-1", "temperature": 0, "instructions": "...", "reference": {id, kind, family, text, file, line, source: {id, label, name, solution}, snippet?}, "candidates": [{id, label, name, solution, file, line, reasons, corroboration}], "choices": [<candidate ids>, "none", "ambiguous"], "response_schema": {...}}`.
**Response** (strict; anything else is an error record, never an edge): `{"choice": "<candidate id>" | "none" | "ambiguous", "confidence": 0..1, "evidence": "<= 300 chars", "reason": "<= 500 chars"}` with exactly those keys, a number (not a boolean or string) for the confidence, a candidate choice with non-empty evidence, and a choice that is one of the request's choices (a candidate id that is not in the request is rejected). Cache key: `sha256(prompt_version, pinned model name, canonical request)`; a hit is never run again (also not for a response that failed validation, unless `--retry-errors`). Changing the model name or `PROMPT_VERSION` is a new key. Temperature 0 is part of the request and recorded.

**Verdict** (`llm/verdicts.jsonl`): `{"id": <reference id>, "status": "ok"|"error", "choice", "confidence", "evidence", "reason", "error", "model", "prompt_version", "request_hash", "kind", "family", "text", "from", "solution", "file", "line", "candidates": [{id, name, label, solution, reasons}]}`.

**Decision** (`llm/decisions.jsonl`, persistent, sorted, one per (reference, candidate)): `{"ref", "action": "approve"|"reject", "candidate", "to"?, "from", "kind", "family", "text", "solution", "file", "line", "model", "prompt_version", "model_confidence", "evidence", "reviewer", "decided_at": "YYYY-MM-DD", "note"}`. An approval **replaces** the model's verdict for that reference (the edge is the approved one) and wins on every rebuild; a rejection suppresses the pair (with no candidate, the whole reference) and the entry never returns to the queue.

**Queue** (`reports/review/queue.jsonl` and `queue.md`): pending entries only, in the buckets `low_confidence`, `ambiguous`, `none`, `error`, each with the reference, the verdict, the candidates with their reasons and the commands to decide. `none` verdicts are also listed in `llm/none-verdicts.jsonl`.

**Edge** (in the database; the producer tells who decided):

| Field | Value |
|---|---|
| `rel` | `LIKELY_CALLS` (SQL, ProgID, iBATIS references; code unit to code unit, endpoint or SQL object), else `LIKELY_DEPENDS_ON` (types, includes, anything the schema does not allow for `LIKELY_CALLS`) |
| `evidence_class` | `llm` |
| `model`, `prompt_version` | the pinned model name and `xsol-link-1`, from the verdict (kept on approved edges too) |
| `confidence` | the verdict's confidence (auto); `llm.approved_confidence` (0.85, above the default filter 0.8) for an approved edge |
| `producer` | `llm-linker@1` (at or above the threshold) or `llm-review@1` (a reviewer approved) |
| `file`, `line`, `snippet` | the reference's location; the model's `evidence` text (dropped when `output.include_snippets` is false, as for every edge) |

Several references of one source naming the same target make one edge (the approved one first, then the highest confidence).

## Guardrails (what is enforced, and where)

| Rule (design doc 8.2) | Enforcement |
|---|---|
| Both endpoints must exist | `loading.endpoints_exist` before `add_edges`, and `add_edges` again (dangling endpoints are rejected). A test breaks the first on purpose and checks that the guard test fails. |
| `evidence_class=llm`, `model`, `prompt_version`, `confidence`, `LIKELY_*` | the edge builder; `records.validate_edge` rejects `llm` evidence on any other relationship and requires model and prompt version |
| Below the threshold, `ambiguous`, `none` and errors go to the review queue | `queue.bucket_of`; nothing in the queue is in the graph |
| Approved decisions cached and replayed | `llm/decisions.jsonl`, loaded on every build with `llm.enabled` and by `llm apply`; they win over the model and survive `reports/` being deleted |
| Temperature 0, pinned model, cache keyed by input hashes | request field and `cache_key`; unchanged inputs make no call |
| Low-specificity names need corroboration | `candidates.generate` |
| Log all `none` verdicts and every reference with no candidate | `llm/none-verdicts.jsonl`, `llm/no-candidates.jsonl`; `calibrate` reports candidate recall |
| Calibrate before choosing the threshold | `llm calibrate`; the threshold stays a configuration value the owner sets |
| `LIKELY_*` hidden by default in the query library and MCP | unchanged `TrustFilter` (`include_likely` false, `llm` evidence excluded, confidence 0.8); a test loads edges into a real database and checks `dependencies_of`, `neighbors`, `callers_of`, `impact_of` and the MCP tool call; `explain_edge` shows model and prompt version |
| Nothing leaves the machine | no module imports a network library or SDK (syntax-tree test), the pipeline runs with `socket` made to fail (test), no runtime dependency was added |

## Calibration tooling and the synthetic fixture

A labelled set is JSONL: `{"ref" | ("from","kind","text"), "true": "<node id>" | "none", "labeller", "labeller_type": "human"|"ai"|"synthetic", "date", "note"?}`. `calibrate` reports, for every threshold, precision (TP / (TP + FP) over the verdicts that would load) and recall (TP / labelled true links) with Wilson 95% intervals, the candidate recall (labelled links whose true node was in the candidate list; links candidate generation never offers cannot be found by any model), and a **proposed** threshold for a target precision: the lowest threshold whose precision reaches the target (point estimate) and the lowest whose Wilson lower bound does (conservative). A proposal only; the owner decides. A report over labels that are not all `human` says so in its first lines.

The fixture (`tests/llm_repo.py`): the real baseline repository `shop` (untouched) and a synthetic second repository `legacy` with a SQL project `Crm` and a VB6 project `Acme` in one solution and a classic ASP site in none, built by the real adapters (`project-build`, `tsql`, `xml`, `vb6-asp`) and the real link stage: 4 solution groups, 33 interface entries, **30 unresolved references, 20 with candidates (21 candidate pairs), 10 logged without**. 27 of them are labelled by an AI assistant (18 true links, 9 none, including traps: a linked server's table that looks like a Crm table, a same-named class of another vendor, generic names). With the mock adjudicator and threshold 0.9:

| threshold | loaded | TP | FP | FN | precision (95%) | recall (95%) |
|---|---|---|---|---|---|---|
| 0.0 | 19 | 17 | 2 | 1 | 0.895 (0.686 to 0.971) | 0.944 (0.742 to 0.990) |
| 0.82 | 17 | 16 | 1 | 2 | 0.941 (0.730 to 0.990) | 0.889 (0.672 to 0.969) |
| 0.89 | 15 | 14 | 1 | 4 | 0.933 (0.702 to 0.988) | 0.778 (0.548 to 0.910) |
| **0.90** | **9** | **9** | **0** | **9** | **1.000 (0.701 to 1.000)** | **0.500 (0.290 to 0.710)** |
| 0.92 | 1 | 1 | 0 | 17 | 1.000 (0.207 to 1.000) | 0.056 (0.010 to 0.258) |

Candidate recall 17 of 18 (0.944; 0.742 to 0.990); the one miss is `dbo.GetUser`, withheld on purpose because a generic name without corroboration is not proposed. Proposal for target precision 0.95: point estimate 0.90 (precision 1.0, 9 links, recall 0.5); no conservative proposal (nine correct links cannot show 0.95; the lower bound is 0.70). **This demonstrates the tooling. It says nothing about a model's accuracy: the adjudicator is a mock that reads the candidate reasons, the 27 labels were made by an AI assistant from the names, and the 30 references were written to exercise the rules.**

## Decision gate for stage 2 (for the project owner; nothing here is decided)

No real call may be made until the owner has decided each of these. Stage 1 leaves a documented extension point (`adjudicate.get_adjudicator`, `ProviderStub`) and a configuration that refuses to run: `"provider": "none"` (the default) stops `llm adjudicate` with "no provider configured; see the decision gate in the design doc".

1. **Provider and model.** Which service, which exact pinned model version (it is recorded on every edge and is part of every cache key), under which contract (data retention, training use, region).
2. **Whether source snippets may leave the machine, and which fields.** The request contains: the reference text (an identifier such as `dbo.OrdersArchive`), its file path and line, the source node's id, label, name and solution, and for each candidate its id, name, label, solution, path and line, the rule that proposed it. Without snippets that is names and paths only; with `include_snippets` it adds up to `snippet_context_lines` on each side of the reference line. Paths and solution names can themselves be sensitive. The owner decides: names only, names and paths, or snippets too; and which repositories or solutions are excluded.
3. **Redaction rules.** The existing query redaction (connection strings, `password=`, URL credentials, bearer tokens, AWS keys, PEM private keys) is applied to snippets; it is a conservative second lock, not a guarantee. Decide whether more is needed (host names, server names, customer names, comments), and whether paths are hashed.
4. **Spending limit and expected call count.** One call per reference that has at least one candidate. On the fixture: 30 references, 20 requests, 21 candidate pairs, at most 2 candidates per request; the requests are 33,658 characters in all (mean 1,683, about 420 input tokens each at four characters per token, about 8,400 input tokens in total; the answer is about 60 tokens each, about 1,200 in all; no snippets). The real count is `references with candidates` (from `llm candidates`), at most `max_candidates` per request: 1,000 references means 1,000 calls of roughly 600 input tokens with five candidates, or about 800 with a snippet; the first run is the whole count and later runs only the changed requests (the cache). The owner sets a hard limit on calls and cost; a run can also be capped by editing `max_candidates` or running per solution. Prices are not estimated here.
5. **Who labels the calibration set.** The design asks for 50 to 100 links across one or two solution pairs, hand-labelled before the threshold is chosen. The fixture's 27 labels are by an AI assistant and cannot stand in. Decide who (a person who knows the system), how many, and whether two people label a sample to measure agreement.
6. **How outputs are stored.** Responses are cached in `<output.dir>/llm/cache/` (one JSON file per request: the key, the model, the prompt version, the response) and verdicts and decisions are plain JSONL beside them. Decide retention, access, whether `output.dir` may be shared, and whether the cache is deleted after calibration. Cassettes (`llm/cassettes/`) contain the same responses.
7. **The threshold.** Chosen from the calibration of the real set, not from the mock; the stage-1 value 0.9 is a placeholder.

## Known limits of stage 1

- The adjudicator in this repository is a mock; the precision and recall numbers above are about the tooling.
- Candidate generation is by names only (exact, normalised, fuzzy, keyword); a link whose names share nothing is not found. No embedding step.
- Extraction reads the database, which stores `unresolved` records without their extra keys (`how`, `method`, `db`), so a hint those keys carried is not used.
- A solution grouping is by project membership only: files no project lists (iBATIS maps, ASP sites) are in `<repo>/(no solution)`.
- `LIKELY_CALLS` also means "instantiates" for ProgIDs and `LIKELY_DEPENDS_ON` "includes" or "uses the type": the schema has no `LIKELY_INSTANTIATES`; the snippet and the reference kind say which.
- After a rebuild, run `llm run` to refresh verdicts for changed references; a build replays the stored verdicts for references that still exist (a verdict of a reference that is gone is counted `stale_reference` and not loaded) and every approval whose endpoints still exist.
- One verdict per (source node, kind, text); two spellings of one name are two references.
