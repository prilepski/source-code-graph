# Architecture

A short map. The full design, the data contract and the decision log are in [../designs/legacy-code-graph-design-and-plan.md](../designs/legacy-code-graph-design-and-plan.md).

```
config.json (repositories[] + output.dir)
   |
   v
classify      every file gets an origin (first-party, vendor, generated, demo) and a content hash          classifier.py, cache.py
   |
   v
adapters      subprocesses, one per technology; each writes nodes.jsonl, edges.jsonl (+ errors, unresolved)  adapters/
   |            project-build  tsql  xml  codegraph  vb6-asp  web  generators  pipeline
   v
assemble      merge, validate against the schema, dedupe, reject what is wrong, sort deterministically      assemble.py, records.py, schema/
   |
   v
link          deterministic linkers resolve what adapters could only name                                   linkers/
   |            ibatis  services  com  adosql  web
   v
(llm replay)  optional: stored verdicts and reviewer decisions as LIKELY_* edges; never calls a model        llmlink/
   |
   v
load + verify build the SQLite file in a staging area, then integrity, foreign keys, counts, content hash   loader.py, verify.py
   |
   v
reports       coverage (per adapter, per technology), classification review, rejected records             report.py, review.py, query/breakdown.py
   |
   v
publish       database, reports, manifest replace the previous ones (database first, manifest last)         orchestrator.py, output.py
   |
   +--> db/codegraph.sqlite --> query library (query/) --> MCP server (mcp/), viewer (viewer/)
```

## Principles

1. **Adapters know nothing about the store; the loader knows nothing about parsers.** The JSONL contract and the schema are the only interfaces.
2. **Adapters are subprocesses.** A non-zero exit code fails the build; per-file parse failures go to `errors.jsonl`. Built-in adapters run as `python -I -m legacy_graph.adapters.<name>` so a repository cannot shadow a Python module.
3. **Deterministic first, a model last, and only over bounded candidates.** No model is called today.
4. **Every edge carries provenance:** file, line, snippet (optional), producer, evidence class (`parser`, `codegraph`, `regex`, `config`, `structural`, `llm`) and a confidence.
5. **Dangling edges are rejected,** never auto-created. A reference nobody can settle is an `unresolved` row with a reason: the tool never guesses.
6. **The tool writes only inside `output.dir`** and never modifies a repository. Nothing read is evaluated or executed.
7. **Determinism is logical:** the same inputs give the same sorted rows and the same content hash; byte-identical files are not required.

## The pieces

| Piece | Where | Notes |
|---|---|---|
| Command line | `src/legacy_graph/cli.py` | `build`, `validate-config`, `status`, `serve`, `mcp`, `llm`. |
| Configuration | `config.py` | Strict: unknown keys are errors. |
| Build pipeline | `orchestrator.py`, `output.py` | The stages above; the output layout and the atomic publish. |
| Schema | `schema/*.yaml`, `schema_def.py`, `ids.py`, `records.py` | Node labels, relationship types, endpoint rules, canonical ids; packaged data shared by the adapters, the MCP server and the viewer. |
| Database | `loader.py`, `verify.py` | Integer surrogate keys, the canonical id in `nodes.key`, full-text index, `PRAGMA application_id` and `user_version`, one file, no journal. |
| Query library | `query/` | The **only** code that reads the database: SQL for bounded queries, a numpy CSR graph for deep traversals, trust filters, redaction, a guarded `read_sql`. Opens the file read-only per call. |
| MCP server | `mcp/` | A small stdio JSON-RPC server written for this project (no SDK dependency); the 17 tools are thin calls into `query/`. |
| Viewer | `viewer/` | `serve`: a standard-library HTTP server (GET only, loopback) with a JSON API that **is** the MCP tools plus a few viewer queries, and a static ES-module frontend with vendored Cytoscape.js. |
| Cross-solution linker | `llmlink/` | Extraction, candidates, adjudicator interface (mock, cassette, inert stub, and HTTP providers behind the live gate: `providers.py`, `transport.py`, `modelsel.py`), review queue, per-model calibration. |
| Installers | `install.py`, `install.sh`, `install.ps1`, `tools.lock.json` | Pinned and checksum-verified; nothing downloaded is executed. |

## Output and storage

SQLite is the only store; one portable file, opened read-only by the consumers, written only by the loader. The in-memory graph of the query library is an accelerator, not a requirement: the SQL path answers
on its own when the structure is not loaded. Runtime dependencies are PyYAML and numpy; there is no network access at run time.

## Tests

`tests/unit` and `tests/e2e` (including an end-to-end build of a two-repository fixture with a real adapter subprocess, and the scheduled-rebuild tests), `tests/corpora` (license-gated open-source repositories as read-only
inputs), per-adapter evaluation folders with their gold sets, and `tests/js` for the viewer's pure logic. Run: `cd tests && python -m pytest -q`.
