# The `llm` command group (stage 1: no model is called)

> **No real model is called by any of these commands, no API key is read, nothing leaves the machine, and there is no code path that touches the network** (tests enforce the last two).
> What exists is stage 1 of the cross-solution linker: everything that needs no model. The adjudicator is an interface with a deterministic **mock**, a record/replay **cassette**
> and a stub that refuses to run. Calling a real model (stage 2) waits for decisions that belong to the project owner: provider and pinned model, whether source snippets may leave the
> machine, redaction, a spending limit, and who labels the calibration set. The one calibration set in the repository was labelled **by an AI assistant, not by a human**, and shows that the
> tooling works; it says nothing about how accurate any model would be.

## What it is for

The deterministic linkers leave what they cannot settle in the `unresolved` table with a reason: a ProgID nobody defines, a SQL name that exists nowhere or in several places, an include
that is missing, a `CreateObject(variable)`. In a mono-repo of many solutions some of those are real links under another spelling. Stage 1 finds the **candidates** for each such reference by
rules (exact, normalised, fuzzy and keyword name matching, with the reason each was proposed), lets an adjudicator pick one candidate, `none` or `ambiguous` in a fixed JSON schema, and
loads only the confident picks as `LIKELY_*` edges (`evidence_class` `llm`, with the model name and prompt version). Everything else goes to a review queue where people approve or reject in bulk.
`LIKELY_*` edges are hidden by default in the viewer and the MCP tools (`include_likely`).

## Setup

The `llm` section of the configuration is optional and off by default ([configuration.md](configuration.md#llm) lists every key). To try the tooling without a model:

```json
"llm": {"enabled": true, "provider": "mock"}
```

`provider` is `none` (the default: the adjudicate step stops with `no provider configured`), `mock` or `replay` (reads `llm.cassette`). Any other value is a configuration error. Every command needs a
**built** database (`legacy-graph build` first) and takes `--config`.

## Commands

| Command | What it does |
|---|---|
| `legacy-graph llm extract --config FILE` | Reads the built database and writes `llm/summaries.json` (an interface summary per solution) and `llm/references.jsonl` (the unresolved outbound references). |
| `legacy-graph llm candidates --config FILE` | Writes `llm/candidates.jsonl` (bounded candidate lists with reasons) and `llm/no-candidates.jsonl` (every reference with none, and why). |
| `legacy-graph llm adjudicate --config FILE [--retry-errors]` | Runs the configured adjudicator (`mock` or `replay`) with a cache; writes `llm/verdicts.jsonl` and the review queue. |
| `legacy-graph llm run --config FILE [--retry-errors]` | The three above. |
| `legacy-graph llm review show --config FILE` | Re-renders `reports/review/queue.jsonl` and `queue.md` and prints the counts. |
| `legacy-graph llm review approve --config FILE ... --reviewer NAME` | Approves the selected queue entries; they become `LIKELY_*` edges at the next `apply` or build. |
| `legacy-graph llm review reject --config FILE ... --reviewer NAME` | Rejects them: suppressed, never loaded, never queued again. |
| `legacy-graph llm apply --config FILE` | Writes the `LIKELY_*` edges (accepted verdicts and approvals) into the built database and updates the manifest. Idempotent. |
| `legacy-graph llm calibrate --config FILE --labels FILE [--target-precision 0.95]` | Scores the verdicts against a labelled set; proposes a threshold (a proposal only: the owner decides). |

`llm calibrate` reads the verdicts, candidates and no-candidate log from `<output.dir>/llm/` by default; `--verdicts FILE`, `--candidates FILE` and `--no-candidates FILE` point it at others, and it writes
`reports/llm-calibration.json` and `.md`.

`review approve` and `review reject` select entries with `--ids`, `--min-confidence`, `--max-confidence`, `--kind`, `--family`, `--bucket`, `--solution` or `--all`, and take `--date`, `--note`,
`--dry-run`; `--include-accepted` also selects auto-accepted verdicts (to reject a wrong one) and `--candidate NODE_ID` approves one named candidate of one reference. Run with `--dry-run` first.

```
legacy-graph llm review approve --config config.json --bucket low_confidence --kind sql_object_not_found --min-confidence 0.88 --reviewer YOU --dry-run
legacy-graph llm apply --config config.json          # or build with "llm": {"enabled": true}: decisions are replayed on every rebuild
```

## Where things are

`<output.dir>/llm/` holds verdicts, decisions and the response cache. **A rebuild never deletes it**: approvals and rejections survive. `<output.dir>/reports/review/queue.md` is the page to review
(it is recreated by every build with `llm.enabled`). A build with `llm.enabled` replays the stored verdicts and decisions as edges; it never calls a model.
After a rebuild run `llm run` again to refresh verdicts for references that changed.

Formats, the guardrails, the calibration report and the decision gate for stage 2: [../designs/llm-linker.md](../designs/llm-linker.md).
