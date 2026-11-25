# The `llm` command group

> **Nothing here calls a model unless you open the live gate.** The defaults are inert: `llm.provider` is `none`, `llm.live` is `false`, there are no spending caps, and no key is read. A real call
> needs **all four** of: a real `llm.provider`, `llm.live: true`, both caps (`llm.max_calls` and `llm.max_output_tokens_total`), and the key in an environment variable. Whether source text
> may leave the machine at all (`llm.include_snippets`, redaction, which repositories), the budget and who labels the calibration set are decisions of the project owner; the defaults keep every
> one of them closed ([designs/llm-linker.md](../designs/llm-linker.md#decision-gate-for-a-live-run-for-the-project-owner-nothing-here-is-decided)).
> **No real model has been called while this was built or tested**: every provider test runs against a fake server on `127.0.0.1`. The one calibration set in the repository was labelled
> **by an AI assistant, not by a human**, and shows that the tooling works; it says nothing about how accurate any model would be.

## What it is for

The deterministic linkers leave what they cannot settle in the `unresolved` table with a reason: a ProgID nobody defines, a SQL name that exists nowhere or in several places, an include
that is missing, a `CreateObject(variable)`. In a mono-repo of many solutions some of those are real links under another spelling. The linker finds the **candidates** for each such reference by
rules (exact, normalised, fuzzy and keyword name matching, with the reason each was proposed), lets an adjudicator pick one candidate, `none` or `ambiguous` in a fixed JSON schema, and
loads only the confident picks as `LIKELY_*` edges (`evidence_class` `llm`, with the model name and prompt version). Everything else goes to a review queue where people approve or reject in bulk.
`LIKELY_*` edges are hidden by default in the viewer and the MCP tools (`include_likely`).

## Setup

The `llm` section of the configuration is optional and off by default ([configuration.md](configuration.md#llm) lists every key). To try the tooling without a model:

```json
"llm": {"enabled": true, "provider": "mock"}
```

`provider` is `none` (the default: the adjudicate step stops with `no provider configured`), `mock`, `replay` (reads `llm.cassette`) or one of the real providers below. Every command needs a
**built** database (`legacy-graph build` first) and takes `--config`.

## Providers

The same code runs against any of these. There is no SDK and no new dependency (standard library `urllib`); nothing depends on a provider-specific feature (no tool calling, no JSON mode, no
structured-output flag): the instructions ask for one JSON object and the strict validator is the only trust boundary. An answer that does not validate (including a JSON answer wrapped in a
code fence) is an **error record**, never repaired by guessing.

| `llm.provider` | Wire protocol | Address | Key variable (default) |
|---|---|---|---|
| `claude` | Anthropic Messages API: `POST {base_url}/v1/messages`, headers `x-api-key` and `anthropic-version` | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` |
| `copilot` | OpenAI-style chat completions: `POST {base_url}/chat/completions`, `Authorization: Bearer`, plus `Accept: application/vnd.github+json` and `X-GitHub-Api-Version` | `https://models.github.ai/inference` (with `llm.org`: `https://models.github.ai/orgs/NAME/inference`) | `GITHUB_TOKEN` |
| `openai-compatible` | OpenAI-style chat completions, `Authorization: Bearer` | `llm.base_url` (required) | `LLM_API_KEY` |
| `anthropic-compatible` | Anthropic Messages, `x-api-key` | `llm.base_url` (required) | `LLM_API_KEY` |

`openai-compatible` and `anthropic-compatible` test that the layer is generic: any HTTP endpoint that speaks one of the two protocols is reached by its `llm.base_url`, for example
`https://llm.example.internal/v1`. `llm.api_key_env` names another environment variable.

**GitHub Models has been retired.** GitHub's documentation states that as of 2026-07-30 GitHub Models, including its inference API and model catalog, "are no longer available to any customer".
The `copilot` preset is kept because the wire protocol is a plain chat-completions one and the code is tested against a fake server, but the default host no longer serves requests: every
`copilot` error message says so. Use `llm.base_url` to point it at an OpenAI-compatible gateway you control, or use another provider. The GitHub Copilot SDK is a different, agent-style
product and is out of scope here (it is the route for agent use; see [../designs/llm-linker.md](../designs/llm-linker.md#github-models-what-was-verified-and-what-was-not)).

The model sent to the provider is a model **id** (for GitHub Models it carried a publisher prefix such as `openai/gpt-4.1`). Temperature 0 is sent; a model that refuses it (HTTP 400 naming
`temperature`) is called without it from then on, and `calls.jsonl` records whether it was sent.

## The live gate

`legacy-graph llm adjudicate`, `llm run` and `llm choose-model` can connect only when **all** hold; otherwise they stop before anything connects, with `no call is made: ...` listing what is missing:

1. `llm.provider` is a real provider.
2. `llm.live` is `true`.
3. Both `llm.max_calls` and `llm.max_output_tokens_total` are set (the configuration is refused when `live` is true without them).
4. The key is in the environment variable (`llm.api_key_env`, default per provider). It is read from the environment only; it is never written to a file, a log, the cache, a cassette, the manifest or an
   error message (the key is replaced by `***` in any provider text that echoes it).

The request sent to a model is exactly the stage-1 request ([../designs/llm-linker.md](../designs/llm-linker.md#formats)): the reference text, file and line, the source node, the candidates and why each
was proposed, and, only with `llm.include_snippets` and `output.include_snippets`, a bounded redacted snippet. An allow-list refuses to send any other field. TLS certificate verification is always
on; `http://` is refused except for `localhost` and loopback addresses; redirects are not followed; the client identifies itself only as `legacy-graph`; every request has a timeout and a size
limit; 429 and 5xx are retried `llm.max_retries` times with exponential backoff that honours `Retry-After`; at most `llm.concurrency` (1 to 8) requests run at once.

**Budget.** The caps stop the run cleanly: `llm adjudicate` prints `stopped: budget cap reached: ...`, writes the verdicts that are done, and exits **3**. Finished requests are in the cache
(`llm/cache/`), so the same command run again after raising the cap does only the rest. Every HTTP attempt counts as a call; each call reserves `llm.max_output_tokens` of the output allowance before
it is sent, so the cap is never exceeded, also with concurrency. A provider that reports no usage is counted at the full reservation. `llm/calls.jsonl` has one line per attempt (time, provider, model,
task, attempt, status, latency, token usage when reported, whether temperature was sent) and **no request or response body**.

A bad key, an unknown model or address, TLS failure, a 429 that does not clear and five failed requests in a row stop the run (exit 1); finished requests stay cached.

A live configuration (all values are placeholders; the host is made up):

```json
{
  "version": 1,
  "output": {"dir": "graph-output"},
  "repositories": [{"name": "aqs", "path": "/work/aqs"}],
  "adapters": [{"builtin": "project-build"}, {"builtin": "tsql"}],
  "llm": {"enabled": true, "provider": "openai-compatible", "base_url": "https://llm.example.internal/v1",
          "live": true, "max_calls": 2000, "max_output_tokens_total": 200000, "model_selection": "pinned"}
}
```

## Choosing the model

`llm.model_selection` has two modes. In both, the chosen model id is what is stored as `model` on every verdict, decision and edge, and it is part of every cache key.

**`pinned`** The models file ([examples/llm-models.json](examples/llm-models.json), default `llm-models.json` next to the configuration, or `llm.models_file`) maps provider, then task, to a model id, and gives
each provider a `selector`:

```json
{"version": 1, "providers": {"claude": {"selector": "ID-OF-THE-SELECTOR-MODEL", "tasks": {"adjudicate": "ID-OF-THE-PINNED-MODEL"}}}}
```

The loader refuses unknown keys, empty ids, unknown providers and tasks, and the `REPLACE_WITH_...` placeholders of the shipped example: the owner must put real ids there. `adjudicate` is the only
task now; the format has room for more.

**`auto`** (the default). A model chooses the model, once:

1. The provider's models are listed (Anthropic `GET /v1/models`, OpenAI-compatible `GET /models`, the GitHub Models catalog `GET /catalog/models`). Each listing is optional: when it is unavailable
   the ids of the pinned file are the catalog, and the choice record says so.
2. The provider's `selector` model (from the models file; an auto run with no selector is a configuration error, never a guess) gets a task descriptor (the task, the number of requests, the p95
   request size in characters, the output size, the need for strict JSON) and the catalog entries (id and the metadata the API gave: context window, output limit, modality, tier; nothing is invented)
   and answers with one model id and a one-line reason. **No source code or repository content is ever sent in this call.**
3. The id must be in the catalog; otherwise it is rejected and the pinned task model is used, or the run fails closed when there is none.
4. The choice is recorded in `<output.dir>/llm/model-choice.json` (provider, task, model, reason, selector, catalog source and hash, prompt version, time) and **replayed on every later run**: a build or a
   rerun never chooses again, so the same inputs give the same model. `legacy-graph llm choose-model --config FILE` shows the recorded choice (making one if there is none); `--refresh` chooses again.

An LLM choosing a model is not deterministic; the record is what makes runs reproducible. Review `model-choice.json` before a calibration.

## One calibration, one model

A threshold is calibrated for one model. `llm calibrate` records the model, says in the report which model every number belongs to, and refuses a verdict file that mixes models. Set
`llm.threshold_model` to the model the threshold was calibrated for: a candidate pick by **any other** model is then not accepted by the threshold (queue bucket `uncalibrated`; a reviewer's approval
still works), by `llm apply` and by the build alike, and the calibration report says that the configured threshold is not applied to those verdicts. Without `threshold_model` the threshold applies to
every model and `llm adjudicate` prints a warning for a real provider.

## Commands

| Command | What it does |
|---|---|
| `legacy-graph llm extract --config FILE` | Reads the built database and writes `llm/summaries.json` (an interface summary per solution) and `llm/references.jsonl` (the unresolved outbound references). |
| `legacy-graph llm candidates --config FILE` | Writes `llm/candidates.jsonl` (bounded candidate lists with reasons) and `llm/no-candidates.jsonl` (every reference with none, and why). |
| `legacy-graph llm adjudicate --config FILE [--retry-errors]` | Runs the configured adjudicator (`mock`, `replay` or a live provider behind the gate) with a cache; writes `llm/verdicts.jsonl` and the review queue. Exit 3 when a cap stopped it. |
| `legacy-graph llm run --config FILE [--retry-errors]` | The three above. |
| `legacy-graph llm choose-model --config FILE [--refresh]` | Shows the recorded model choice of the task, or makes it (a real provider, `auto`); `--refresh` chooses again. |
| `legacy-graph llm review show --config FILE` | Re-renders `reports/review/queue.jsonl` and `queue.md` and prints the counts. |
| `legacy-graph llm review approve --config FILE ... --reviewer NAME` | Approves the selected queue entries; they become `LIKELY_*` edges at the next `apply` or build. |
| `legacy-graph llm review reject --config FILE ... --reviewer NAME` | Rejects them: suppressed, never loaded, never queued again. |
| `legacy-graph llm apply --config FILE` | Writes the `LIKELY_*` edges (accepted verdicts and approvals) into the built database and updates the manifest. Idempotent. |
| `legacy-graph llm calibrate --config FILE --labels FILE [--target-precision 0.95]` | Scores the verdicts against a labelled set; proposes a threshold for the model that made them (a proposal only: the owner decides). |

Exit codes: 0 success, 1 failure (including a closed gate), 2 configuration error (the configuration or the models file), 3 the run is incomplete because a spending cap stopped it.

`llm calibrate` reads the verdicts, candidates and no-candidate log from `<output.dir>/llm/` by default; `--verdicts FILE`, `--candidates FILE` and `--no-candidates FILE` point it at others, and it writes
`reports/llm-calibration.json` and `.md`.

`review approve` and `review reject` select entries with `--ids`, `--min-confidence`, `--max-confidence`, `--kind`, `--family`, `--bucket`, `--solution` or `--all`, and take `--date`, `--note`,
`--dry-run`; `--include-accepted` also selects auto-accepted verdicts (to reject a wrong one) and `--candidate NODE_ID` approves one named candidate of one reference. Run with `--dry-run` first.

```
legacy-graph llm review approve --config config.json --bucket low_confidence --kind sql_object_not_found --min-confidence 0.88 --reviewer YOU --dry-run
legacy-graph llm apply --config config.json          # or build with "llm": {"enabled": true}: decisions are replayed on every rebuild
```

## Where things are

`<output.dir>/llm/` holds verdicts, decisions, the response cache, `calls.jsonl`, `model-choice.json` and cassettes. **A rebuild never deletes it**: approvals and rejections survive.
`<output.dir>/reports/review/queue.md` is the page to review (it is recreated by every build with `llm.enabled`). A build with `llm.enabled` replays the stored verdicts and decisions as edges;
**it never calls a model**. After a rebuild run `llm run` again to refresh verdicts for references that changed. The cache and the cassettes contain model answers (identifiers and short evidence);
decide who may read `output.dir`.

Formats, the guardrails, the calibration report, what was verified against the providers' documentation and what was not, and the decision gate: [../designs/llm-linker.md](../designs/llm-linker.md).
