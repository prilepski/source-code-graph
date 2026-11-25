# Cross-solution LLM linker (Phase 9 and Phase 9b)

Status: **stage 1 done (Phase 9); the provider-agnostic LLM layer is built (Phase 9b); stage 2, the first real call, is gated on owner decisions.** Stage 1 is everything that needs no model: extraction, candidate generation, the adjudication interface with a deterministic mock and a record/replay cassette, the guardrails and loading of `LIKELY_*` edges, the review queue with bulk decisions, calibration tooling and the safety tests. Phase 9b adds one adjudicator over two wire protocols (Anthropic Messages, OpenAI-style chat completions) with four providers, model selection (`auto` or `pinned`), per-model calibration, budget caps and the live gate. **No real model has been called, no real API key was read, no SDK is installed, and every provider test talks to a fake server on 127.0.0.1** (tests enforce that nothing connects unless `llm.live` is true, both spending caps are set and the key is in the environment). Stage 2 is the first real run, after the project owner's decisions listed in the decision gate below.

**Every label in this repository's calibration fixture was made by an AI assistant (Claude), not by a human.** The design requires a hand-labelled set before the threshold is chosen ("hand-label a calibration set first"); real calibration needs a human. The fixture shows that the tooling works. It is **not evidence of how accurate any model is**: its adjudicator is a rule-based mock, and the references are invented to exercise the rules.

## What it does

The deterministic linkers (section 8.1 of the design doc) leave what they cannot settle in the `unresolved` table with a reason: a ProgID nobody defines (`progid_not_found`), a SQL name that exists nowhere or in several places (`sql_object_not_found`, `sql_object_ambiguous`), an include that is missing or built from a variable, a `CreateObject(variable)`. In a mono-repo of many solutions some of those are real links under another spelling: a table renamed in another solution, a plural, a type prefix, a library renamed. Stage 1 finds the *candidates* for each such reference by rules, lets an **adjudicator** pick one candidate, `none` or `ambiguous` in a fixed JSON schema, and loads only the confident picks as `LIKELY_*` edges. Everything else goes to a review queue where people approve or reject in bulk. Approved decisions are stored and replayed on every rebuild.

```
built database ──extract──► summaries.json + references.jsonl ──candidates──► candidates.jsonl + no-candidates.jsonl
                                                                                   │
                       reports/review/queue.{jsonl,md} ◄── verdicts.jsonl ◄── adjudicate (mock | replay | live provider behind the gate)
                              │                                │
                  review approve / reject                      │
                              ▼                                ▼
                        decisions.jsonl ─────────────►  apply / build with llm.enabled  ──►  LIKELY_* edges (evidence_class llm, model, prompt_version)
```

Code: `src/legacy_graph/llmlink/` (`extract.py`, `candidates.py`, `adjudicate.py`, `queue.py`, `loading.py`, `calibrate.py`, `pipeline.py`, `cli.py`, `settings.py`, `names.py`, `model.py`; Phase 9b: `providers.py`, `transport.py`, `urlcheck.py`, `modelsel.py`). Tests: `tests/unit/test_llmlink_*.py`, `tests/e2e/test_llmlink_pipeline.py`, `tests/e2e/test_llmlink_live_fake.py` and the fake server `tests/fake_llm_server.py`. Fixture: `tests/llm_repo.py` (the real baseline repository `shop` plus a second, synthetic repository `legacy`), labels `tests/llm-eval/labels.jsonl`.

All files live under `<output.dir>/llm/` (persistent: a rebuild recreates `db/`, `reports/` and `work/` and leaves `llm/` alone) and `<output.dir>/reports/review/` (recreated by every build). The tool writes nothing outside `output.dir`. The database schema is unchanged (`user_version` stays 1, no table changed): `LIKELY_*` edges are ordinary rows of `edges` with `evidence_class` `llm`, a `models` row and a `prompt_version`.

## Commands

All take `--config` (the build configuration). Without an `llm` section in it, nothing changes anywhere.

| Command | What it does |
|---|---|
| `legacy-graph llm extract` | Reads the built database read-only. Writes `llm/summaries.json` (interface summary per solution plus the links between solutions) and `llm/references.jsonl` (unresolved outbound references). |
| `legacy-graph llm candidates` | Writes `llm/candidates.jsonl` (one request-to-be per reference with at least one candidate) and `llm/no-candidates.jsonl` (every reference with none, with the reason: the log that measures candidate recall). |
| `legacy-graph llm adjudicate [--retry-errors]` | Runs the configured adjudicator (`llm.provider`: `mock`, `replay` or a real provider behind the live gate; `none` refuses) with the cache. Writes `llm/verdicts.jsonl`, `llm/none-verdicts.jsonl`, `llm/cache/`, `llm/calls.jsonl` and the review queue. Exit 3 when a spending cap stopped it (finished requests are cached; rerun to continue). |
| `legacy-graph llm run` | The three above. |
| `legacy-graph llm choose-model [--refresh]` | Shows the recorded model choice of the task, or makes it (real provider, `llm.model_selection` `auto`); `--refresh` chooses again. |
| `legacy-graph llm review show` | Re-renders `reports/review/queue.{jsonl,md}` and prints the counts. |
| `legacy-graph llm review approve\|reject` | Bulk decision by `--ids`, `--min-confidence`/`--max-confidence`, `--kind`, `--family`, `--bucket`, `--solution`, or `--all`; `--reviewer` is required, `--date`, `--note`, `--dry-run`, and `--candidate NODE_ID` to approve one named candidate of one ambiguous, none or error entry. `--include-accepted` also selects auto-accepted verdicts (to reject a wrong one). |
| `legacy-graph llm apply` | Writes the `LIKELY_*` edges (accepted verdicts and approvals) into the built database and updates the manifest. Idempotent; the result is byte for byte what a full rebuild with the same stored files gives. |
| `legacy-graph llm calibrate --labels FILE [--target-precision 0.95]` | Scores the verdicts against a labelled set; writes `reports/llm-calibration.{json,md}`. The report names the model every number belongs to; verdicts of more than one model are refused. |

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
  "base_url": null, "org": null, "api_key_env": null, "live": false, "max_calls": null, "max_output_tokens_total": null,
  "max_output_tokens": 512, "concurrency": 1, "timeout_seconds": 60, "max_retries": 3,
  "model_selection": "auto", "models_file": null, "threshold_model": null,
  "threshold": 0.9, "approved_confidence": 0.85, "max_candidates": 5, "fuzzy_threshold": 0.85,
  "include_snippets": false, "snippet_context_lines": 2, "snippet_max_chars": 600, "include_vendor": false,
  "min_name_length": 5, "low_specificity_names": [], "common_name_solutions": 3
}
```

Every key is documented with its default and range in `docs/configuration.md`. `provider` is `none` (refuses), `mock`, `replay` (reads `cassette`, a path inside `output.dir` or absolute), `claude`, `copilot`, `openai-compatible` or `anthropic-compatible`. Any other value is a configuration error. `threshold` 0.9 is a **placeholder**: the owner chooses it after calibration, for one model (`threshold_model`). `include_snippets` is false by default and a snippet is attached only when `output.include_snippets` is also true; it is a few lines around the reference taken from the repository, bounded and passed through the same redaction the query library uses (connection strings, passwords, tokens, keys), and never read from outside the repository.

## The provider layer (Phase 9b)

One `Adjudicator` implementation, `providers.HttpAdjudicator`, behind the unchanged entry point `adjudicate.get_adjudicator`. `RecordingAdjudicator` and `ReplayAdjudicator` work on top of it unchanged (a test records against the fake server and replays offline with the server's connection counter unchanged).

| Provider | Wire protocol | Default address | Key variable |
|---|---|---|---|
| `claude` | `anthropic`: `POST {base}/v1/messages`, `x-api-key`, `anthropic-version: 2023-06-01`; list `GET {base}/v1/models?limit=1000` (paged with `after_id`) | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` |
| `copilot` | `openai`: `POST {base}/chat/completions`, `Authorization: Bearer`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`; catalog `GET https://models.github.ai/catalog/models` | `https://models.github.ai/inference`; with `llm.org` `https://models.github.ai/orgs/{org}/inference` | `GITHUB_TOKEN` |
| `openai-compatible` | `openai`; list `GET {base}/models` | `llm.base_url` (required) | `LLM_API_KEY` |
| `anthropic-compatible` | `anthropic` | `llm.base_url` (required) | `LLM_API_KEY` |

The two `-compatible` providers exist as a generic test of the abstraction: any HTTP endpoint that speaks one of the two protocols is reached by its address; no vendor is named in code, tests, configuration examples or documentation, and the tests use `llm.example.internal` or the loopback fake. The provider table is one small dictionary (`providers.PRESETS`).

**What goes on the wire.** One user message holding the canonical JSON of the stage-1 request, the model id, an output limit (`llm.max_output_tokens`) and temperature 0. Nothing else: no system prompt, no tools, no JSON mode, no structured-output flag. The instructions inside the request ask for the JSON object; `adjudicate.validate_response` is the only trust boundary, and an answer that fails it (not JSON, a JSON answer in a code fence, an unknown choice, a cut-off answer) is an error record that `--retry-errors` can run again, never repaired. `adjudicate.check_request_allowed` is an allow-list applied before every send: exactly the fields `build_request` makes, scalar values, fixed instructions and schema; any other field raises `RequestNotAllowed` and nothing is sent (tested for each level of the request). The prompt version is unchanged (`xsol-link-1`), because the request is.

**Parameters.** Temperature 0 is sent. A model that refuses it (HTTP 400 naming `temperature`) is called without it from then on; an OpenAI-style endpoint that wants `max_completion_tokens` instead of `max_tokens` (HTTP 400 naming it) gets that. Both adaptations happen once per run and `calls.jsonl` records whether temperature was sent. This is based on the shape of such errors, not on a documented guarantee, and is tested only against the fake server.

**Failures.** 429, 5xx, timeouts and connection failures are retried up to `llm.max_retries` times with exponential backoff (1 s, 2 s, 4 s ... capped at 30 s); `Retry-After` (seconds or an HTTP date) is honoured up to 120 s. After the retries: a 5xx or network failure is an error record for that request and the run goes on, and five in a row stop the run; a 429 stops the run (`FatalProviderError`). 401 and 403 (bad key), 404 (wrong address or model), a TLS failure and a refused URL stop the run at once. Other 4xx are error records. Redirects are never followed (a redirect would carry the key to another host). Responses are limited to 4 MiB; a body shorter than its `Content-Length` is an error ("truncated"); a timeout applies to every request. A stopped run keeps everything finished in `llm/cache/`; the same command continues.

**Budget.** `llm.max_calls` counts every HTTP attempt (listing, model choice, retries included). `llm.max_output_tokens_total` is enforced by reserving `max_output_tokens` before each attempt and replacing the reservation by the reported usage afterwards (no usage reported: the whole reservation counts), so the cap is never exceeded, also with `llm.concurrency` up to 8 threads in flight. When a cap is reached the run stops cleanly: verdicts of the finished requests are written, `stats.stopped` and `not_run` say why and how many, the CLI exits 3 and prints how to resume, and `llm/state.json` marks the run incomplete.

**Hygiene.** The key is read from the environment variable (`llm.api_key_env`, default per provider) when the session is opened, held in memory and sent in one header. It is replaced by `***` in every error text the provider layer builds (a test has the fake server echo the key in its error body), and a test plants a fake key and searches the whole output directory, the call log, the verdicts and the captured stderr. TLS verification is `ssl.create_default_context()` with no switch to relax it (a test checks `CERT_REQUIRED`, and that `https://` to a plain-http server fails instead of downgrading). `http://` is refused, in the configuration and again in the transport, unless the host is `localhost` or a loopback address (a test makes name resolution fail to prove nothing is resolved for a refused host). Proxies are not used for loopback. The client identifies itself only as `User-Agent: legacy-graph`; the fake server records every header and a test asserts nothing else is sent. `llm/calls.jsonl` has one line per attempt (`ts`, `provider`, `model`, `task`, `attempt`, `request_hash`, `temperature_sent`, `status`, `latency_ms`, `input_tokens` and `output_tokens` when the provider reports them, `error` for a network error) and no body, header or key.

**The live gate** (`providers.check_live_gate`, run before a session exists, so before anything can connect): `llm.live` true, **and** both `llm.max_calls` and `llm.max_output_tokens_total`, **and** the key in the environment. The configuration loader also refuses `live` without both caps. Opening a session does not connect. Every test of the gate counts connections on the fake server (zero). Mutation checks: removing the `live` test, the cap test, the key test or the scrub from `providers.py` each makes the corresponding tests fail (run by hand; `tests/unit/test_llmlink_providers.py` also contains tests that apply the same mutations in memory and require the guard tests to fail).

## Choosing the model (Phase 9b)

`llm.model_selection` is `auto` (the default) or `pinned`. The chosen model id is what is stored as `model` on every verdict, decision and edge and in every cache key, as a pinned name always was.

**The models file** (`llm.models_file`, default `llm-models.json` next to the configuration; shipped example `docs/examples/llm-models.json`): `{"version": 1, "providers": {"<provider>": {"selector": "<id>", "tasks": {"adjudicate": "<id>"}}}}`. The loader (`modelsel.load_models_file`) refuses unknown keys, empty ids, unknown providers and tasks, and any id that starts with `REPLACE_WITH_`: the shipped example holds only such placeholders, so it is refused until the owner puts real ids there. `TASKS = ("adjudicate",)`; a new task is one name and a prompt.

**`pinned`** uses `providers.<provider>.tasks.<task>`; no call is made to choose.

**`auto`**:

1. *List* the provider's models: Anthropic `GET /v1/models`, OpenAI-compatible `GET /models`, GitHub catalog `GET /catalog/models` (only on the default host). Entries are reduced to the id and the scalar metadata the API gave (context window, output limit, modalities, tier, lifecycle, ...), retired models dropped, nothing invented, at most 500. Listing is optional: when it is unavailable (404, 405, an unexpected shape) the ids of the pinned file (the selector and the task models) are the catalog, and the record says `catalog_source: "pinned-file"`.
2. *Select*: the provider's `selector` model gets one request (`legacy-graph.llm-model-selection/1`, prompt `model-select-1`, temperature 0) with a five-field task descriptor (`task`, `requests`, `p95_request_chars`, `required_output_tokens`, `strict_json`), the catalog entries and the list of valid ids, and answers with exactly `{"model": ..., "reason": ...}`. **No source code, identifier or other repository content is in this call**: it has its own allow-list (`modelsel.check_selection_allowed`) and a test plants a marker identifier in the references and searches every byte sent in the selection call. No selector in the file is a configuration error (exit 2), never a guess.
3. *Validate*: the id must be in the catalog. Otherwise (a hallucinated id, not the strict shape, a failed call) the answer is rejected and the pinned task model is used (`source: "pinned-fallback"`, the rejected answer recorded); with no pinned task model the run fails closed.
4. *Record* in `<output.dir>/llm/model-choice.json`: `provider`, `task`, `model`, `reason`, `selector`, `catalog_source`, `catalog_hash`, `catalog_size`, `prompt_version`, `chosen_at`, `source`, and `rejected` when there was one. Every later run **replays** the record for the same provider and task without any call (a test asserts the server sees no connection); a build never chooses. `legacy-graph llm choose-model --refresh` chooses again and replaces the record. Switching provider is a new provider and task, so it chooses once for it.

Auto selection is not deterministic by nature (the selector is a model); the recorded choice is what makes a run reproducible, and the record names the selector, the catalog hash and the prompt version so a choice can be audited. The selector may prefer a different model after a catalog change; nothing re-chooses until the owner asks.

**Per-model calibration.** A threshold is calibrated for one model. `llm calibrate` refuses a verdict file that contains more than one model, writes `model` and a `configured` block (the configured threshold, `llm.threshold_model`, and whether the threshold applies to these verdicts) into `reports/llm-calibration.json`, and opens `llm-calibration.md` with `Model: X. Every number below belongs to this model only`. `llm.threshold_model` binds the configured threshold to a model: `queue.bucket_of` puts a candidate pick by another model in the bucket `uncalibrated` (never accepted by the threshold; a reviewer's approval still works), so `llm apply`, a build with `llm.enabled` and the queue all agree; `llm apply` reports `verdict_models` and `queued_uncalibrated` and the manifest records the models and `threshold_model`. Without `threshold_model` nothing changes for existing users and `llm adjudicate` warns when a real provider runs unbound.

## GitHub Models: what was verified and what was not

Checked on 2026-11-25 with the official pages, fetched by the tool (not recalled):

- `docs.github.com/en/rest/models/inference`, `docs.github.com/en/rest/models/catalog` and `docs.github.com/en/github-models` all state: **"As of July 30, 2026, GitHub Models has been fully retired."** and "The playground, model catalog, inference API, and bring your own key (BYOK) are no longer available to any customer", and point to Azure AI Foundry and GitHub Copilot. A web search found the same notice on the GitHub changelog (July 2026), a June 2026 stop for new customers and brownouts on 16 and 23 July (secondary sources, not checked against the changelog entries themselves).
- Consequence: **the endpoint, header and catalog details of the `copilot` preset could not be verified against the official documentation, because the documentation of those routes has been withdrawn.** They are written from memory of the documentation as it was before the retirement: `POST https://models.github.ai/inference/chat/completions` (and `/orgs/{org}/inference/chat/completions`), `Authorization: Bearer <token>` with the `models:read` permission, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, an OpenAI-style body and response, `GET https://models.github.ai/catalog/models` returning a list of objects with `id` (publisher-prefixed such as `openai/gpt-4.1`), `name`, `publisher`, `rate_limit_tier`, supported modalities and token limits. An attempt to read an archived copy was refused by the fetch tool. None of this was tried against a live service (the hard rule), and by the notice above none could succeed against the default host today. The preset is kept because the owner decided it, because the protocol is the plain OpenAI-style one that the fake server exercises, and because `llm.base_url` can point it at a compatible gateway; every `copilot` error message that stops a run carries the retirement note. **The owner should decide whether to keep the preset or retire it.**
- The GitHub Copilot SDK is out of scope: it is the route for agent-style use of Copilot, not a chat-completions endpoint, and it would add a dependency. No unpublished Copilot endpoint is used.

## Anthropic: what was verified and what was not

Checked on 2026-11-25 against `platform.claude.com/docs/en/api/models-list` (fetched): `GET /v1/models` returns `data[]` with `id`, `display_name`, `created_at`, `lifecycle` (`active`, `deprecated`, `retired`; retired models appear only when asked for), `max_input_tokens`, `max_tokens`, `capabilities`, plus `has_more`, `first_id`, `last_id`; query parameters `limit` (default 20, 1 to 1000), `after_id`, `before_id`; `anthropic-version` is an optional header. `platform.claude.com/docs/en/api/messages` (first 100,000 of 1.3 million characters read): `POST /v1/messages`, required `model`, `max_tokens`, `messages`; `temperature` is an optional field. **Not verified from the documentation:** the `x-api-key` header name and the `2023-06-01` version value (general knowledge; the models-list example on that page uses `Authorization: Bearer` with a newer version date, which suggests the service accepts more than one scheme, but the layer uses `x-api-key` as the owner decided), the response shape the code reads (`content[].text`, `usage.input_tokens`, `usage.output_tokens`, `stop_reason`), which models refuse a temperature (handled adaptively), and the error body shape (read as `error.message`). Not tried against the live service.

**OpenAI-style chat completions** (used by `copilot`, `openai-compatible`): not verified against any provider's documentation in this work (no vendor is named on purpose); the shape read is `choices[0].message.content`, `choices[0].finish_reason` (`length` is a cut-off answer), `usage.prompt_tokens`, `usage.completion_tokens`, errors as `error.message`.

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
| Nothing leaves the machine unless the live gate is open | no module imports an SDK; exactly one module (`transport.py`) imports a network library, and `urlcheck.py` only `urllib.parse` (syntax-tree test); mock, replay and `none` run with `socket` made to fail (test); a real provider connects only with `llm.live`, both caps and the key (tests count connections on the fake server: zero); the request allow-list; no runtime dependency was added |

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

## Decision gate for a live run (for the project owner; nothing here is decided)

No real call may be made until the owner has decided each of these. The code enforces it: a real provider connects only when `llm.live` is `true` **and** both `llm.max_calls` and `llm.max_output_tokens_total` are set **and** the key is in the environment; the defaults (`provider` `none`, `live` false, no caps, `include_snippets` false) keep every decision closed. Each decision below has an explicit configuration key with a fail-closed default.

| # | Decision | Configuration key(s) and fail-closed default |
|---|---|---|
| 1 | Provider, contract (retention, training use, region) and the exact model | `llm.provider` (`none`), `llm.model_selection` (`auto`), the models file (no file: refused; placeholders: refused), `llm.base_url`, `llm.org`. The model id is recorded on every edge and is part of every cache key. |
| 2 | Whether source text may leave the machine, and which fields | `llm.include_snippets` (false; also needs `output.include_snippets`), `llm.snippet_context_lines`, `llm.snippet_max_chars`, `llm.include_vendor` (false), `llm.max_candidates`. The request is exactly the stage-1 schema (names, paths, lines, reasons; a snippet only when both switches are on) and an allow-list refuses any other field; the model-choice call carries counts and catalog entries only. |
| 3 | Redaction | The query library's rules are applied to snippets (connection strings, `password=`, URL credentials, bearer tokens, AWS keys, PEM private keys): a conservative second lock, not a guarantee. More (host names, customer names, comments, hashed paths) is a decision and not built. |
| 4 | Spending limit and expected call count | `llm.max_calls` and `llm.max_output_tokens_total` (none: no live run), `llm.max_output_tokens` (512), `llm.concurrency` (1), `llm.max_retries` (3). Count: one call per reference with a candidate (fixture: 20 requests, about 1,683 characters each, about 420 input tokens at four characters per token, about 60 output tokens), plus one model-choice call and one listing per provider and refresh. Every attempt counts, retries included. Prices are not estimated here. |
| 5 | Who labels the calibration set, and for which model | `llm.threshold`, `llm.threshold_model`. 50 to 100 links hand-labelled by a person who knows the system, one calibration per model. The fixture's 27 labels are by an AI assistant and cannot stand in. |
| 6 | How outputs are stored | `<output.dir>/llm/` (`cache/`, `verdicts.jsonl`, `calls.jsonl`, `model-choice.json`, `cassettes/`): model answers (identifiers and short evidence) and call metadata; no key, no header, no request body. Decide retention, access, whether `output.dir` may be shared. |
| 7 | The threshold | Chosen from the calibration of the real set for the model in use, not from the mock; 0.9 is a placeholder. |
| 8 | Whether the `copilot` preset stays | GitHub Models was retired on 2026-07-30 (see above). |

## Known limits

- The adjudicator behind the numbers above is a mock; they are about the tooling. No real model has been run, so provider behaviour (answers wrapped in code fences, refusal of temperature, rate-limit behaviour, answer quality) is unmeasured; the provider layer is tested against a fake server only.
- The two `-compatible` providers speak the two protocols as recalled, not as a particular product documents them; a product that deviates (another error body, a different usage field) needs a small adapter in `providers.py`.
- Only the task `adjudicate` exists; auto selection for other tasks has no prompt.
- Candidate generation is by names only (exact, normalised, fuzzy, keyword); a link whose names share nothing is not found. No embedding step.
- Extraction reads the database, which stores `unresolved` records without their extra keys (`how`, `method`, `db`), so a hint those keys carried is not used.
- A solution grouping is by project membership only: files no project lists (iBATIS maps, ASP sites) are in `<repo>/(no solution)`.
- `LIKELY_CALLS` also means "instantiates" for ProgIDs and `LIKELY_DEPENDS_ON` "includes" or "uses the type": the schema has no `LIKELY_INSTANTIATES`; the snippet and the reference kind say which.
- After a rebuild, run `llm run` to refresh verdicts for changed references; a build replays the stored verdicts for references that still exist (a verdict of a reference that is gone is counted `stale_reference` and not loaded) and every approval whose endpoints still exist.
- One verdict per (source node, kind, text); two spellings of one name are two references.
