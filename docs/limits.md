# Limits and known gaps

This page copies the residue that the risk register of the design document records ([section 12](../designs/legacy-code-graph-design-and-plan.md#12-risks-and-mitigations)), so that nobody has to
find it in a table. It is not marketing: if something is not on this page it is either fine or nobody has looked.

## Read this first

- **The real repository has never been run.** Every number in this documentation, in the design document and in the accuracy reports comes from open-source corpora and synthetic fixtures. How many ProgIDs collide,
  how many iBATIS ids are built at run time, how many SQL names need a database hint, how long a build takes and how much memory it needs on the real mono-repo are all **unknown**.
- **All gold labels are AI-made.** Five gold sets exist (T-SQL, .NET, iBATIS, ASP/VB6, web/generators/pipelines). Every label was made by an AI assistant and **no human has reviewed any of them**. Each corpus was
  also used while its adapter was developed, so the accuracy figures are optimistic: held-out T-SQL corpora found four defects the tuning corpus never showed, and in Phases 5, 7 and 8 the first sample drawn found real defects
  in every adapter. Some chain evidence is synthetic (12 of 22 ASP chains). Pass thresholds were proposals.
- **No real model has been called.** The provider layer was tested only against a fake server; the calibration set was labelled by an AI assistant ([llm.md](llm.md)). GitHub Models was retired on 2026-07-30, so there is no `copilot` provider; GitHub Copilot is supported only as an MCP client of `legacy-graph mcp` (manual runs, [../designs/agent-baseline.md](../designs/agent-baseline.md)); a Copilot SDK adapter was deliberately not built.
- **MCP tool tuning needs a model run** and has not been done: how well an agent chooses among the 17 tools is unmeasured ([mcp.md](mcp.md)).

## What the graph does not know

Everything below is listed in the `unresolved` table or counted, never guessed ([coverage-and-unresolved.md](coverage-and-unresolved.md)).

| Area | Gap |
|---|---|
| T-SQL | About 1 false edge in 700 on the open-source gold set. Dynamic SQL built by concatenation is counted, not resolved. A reference to an object the repositories do not define is never an edge. Column-level lineage is as good as the adapters' column edges (table level for reads and writes). The T-SQL parser is pure Python and less complete than Microsoft's ScriptDOM; without the optional sqlfluff it is a token scanner. |
| .NET (codegraph) | codegraph resolves calls by name with no type inference and no project awareness. After the evidence-based policies, 94 of 94 reviewed edges were correct but **recall on a read-through sample is 0.78** (0.58 to 0.90); every miss was missing type inference. Cross-assembly calls with no project-reference path are dropped and listed. No Roslyn adapter exists. 376 of 35,016 methods needed a line-number suffix in their id. |
| Classic ASP, VBScript, VB6 | Lexical and name-based: nothing is evaluated. Late-bound `CreateObject`/`GetObject` are listed or counted, not followed. Calls through untyped receivers are found with a recall lower bound of only 0.55 and 0.38 on the two corpora. A ProgID that names more than one VB6 class (two builds of a project) is `progid_ambiguous` and nothing is picked; third-party components are `progid_not_found`. |
| iBATIS | Provider variants (one map per database) collapse into one statement, so a statement shows the union of the objects its variants touch: right for "may use", wrong for "does use in provider X" (4 of 19 chains in the measured sample ran through another provider's variant). Statement ids built at run time (constants, concatenation) are not followed. |
| Web, templates, scripts | References built at run time (`<%= x %>`, `@Model.Path`, `Join-Path $root $name`, `$(Var)`) are `unexpanded_variable`. One edge type carries several meanings (`IMPORTS` from a file to a type: backed by, model, served by) because edges have no properties; the snippet says which. Razor bundles and Orchard resource manifests are counted, not followed. |
| Cross-repository links | No deterministic linker resolves references **between** repositories; that is the job of the LLM linker, which has not yet been run with a real model. Cross-repository identity was tested on few repositories. |
| Pipelines and secrets | Command lines, variable values and secrets are never stored. A secret stored under a harmless key with a harmless-looking value in a config file is **not** detected. |
| Runtime artefacts | IIS configuration, SQL Agent jobs and deployment manifests are not graph inputs (open question 4 in the design document). |
| File encodings | UTF-16 and UTF-32 text files are read; UTF-32 is not tuned. The `codegraph` adapter hands files to codegraph as they are, so UTF-16 `.cs`, `.vb` and `.js` files are indexed only if codegraph reads them (not measured). Check `binary_skipped` in the coverage report. |

## Classification

The vendor, generated and demo rules are generic and **unvalidated on the real repository**. On the corpora 66% and 68% of web edges came from vendored library trees before the rules were extended; one known false positive remains
(`dnn.combobox.js` in a directory named `Selectize`). Review `classification-review-<repo>.md` for every repository.

## Performance and size

- Not measured on real data. Phase 0 measured a synthetic graph of 1M nodes and 5M edges (the in-memory graph loads in about 1.4 s, a hub impact query to depth 3 takes 0.34 s). The largest realistic graph built so far is 50,457 nodes and 123,825
  edges (39 MB). Targets are not asserted in CI.
- codegraph needs **2.6 to 3.2 GB at 5,000 files** and has no cache: a rebuild pays for it every time. A 2-core 6 GB machine will struggle; unmeasured.
- A rebuild is a full rebuild. There is no incremental indexing ([../designs/rebuild-performance.md](../designs/rebuild-performance.md) gives the reasoning and when to revisit it).
- The output directory is not locked: never run two builds on one `output.dir`.

## Security

- **`serve` and `mcp` have no authentication.** The viewer binds to loopback by default and checks `Host` and `Origin`; do not bind it to a shared network. The MCP server is as trusted as the process that starts it.
- `read_sql` rests on the authorizer of the SQLite build in use (one build behaved differently in testing and was worked around). Results include source file names and lines, which may matter to whoever receives a database
  (whether snippets may be stored in an output outside the source repositories is an open question for the owners; `output.include_snippets: false` drops the source lines).
- Reading untrusted repositories: nothing is evaluated or executed, adapters run isolated (`python -I`), XML entity declarations are refused. The native codegraph binary is trusted (pinned version, lockfile integrity, install scripts disabled).
- The viewer's protection against script injection is a source scan plus a helper, not a proof; a later change that used a new unsafe sink would not be caught by the scan.
- A supply-chain compromise of a vendored JavaScript release before it was vendored would not be seen.

## Platforms and tests

- Linux and Windows on Python 3.10 and 3.12 are tested in CI on every push; macOS only by a manual run and is not a condition for a release. The documentation's PowerShell and GitHub Actions examples have never been run.
- **No browser test runs in CI**: the viewer's layouts, clicks, double-clicks and expand/collapse are not tested automatically (the pages were rendered by hand in headless Chrome and not clicked through).
- MCP clients were not tested; the server is tested over real pipes by a hand-written client.
- Licenses: numpy is accepted with a named exception for the runtime libraries its wheels vendor; sqlfluff (a core dependency since 2026-11-25) pulls two MPL-2.0 packages, accepted by the project owner as unmodified library dependencies; see THIRD_PARTY_NOTICES.md.

## Still open

| Item | Why it is open |
|---|---|
| MCP tool tuning | Needs a model in the loop and real questions (30 to 50, section 10 of the design document); the baseline has 32 questions over a fixture and scores the tools, not an agent. |
| Incremental indexing | Not justified by the measurements so far; see [../designs/rebuild-performance.md](../designs/rebuild-performance.md). Revisit when the real repository has been built once. |
| LLM linker, stage 2 | Gated on the project owner's decisions (provider, data egress, redaction, budget, who labels). The code can call a model only behind `llm.live`, both caps and the key. |
| Human review of the gold labels, a run on the real repository | Needs people and access. |
| `trace_request` MCP tool | Not built (17 tools, not 18). |
| Per-variant iBATIS statements, a per-meaning relationship for `IMPORTS` | Schema changes that wait for the real repository to show whether they matter. |
