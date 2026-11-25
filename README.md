# source-code-graph

Builds one portable code graph (SQLite) across a legacy Microsoft-stack mono-repo, with an MCP server and a viewer on top.
Design and plan: [designs/legacy-code-graph-design-and-plan.md](designs/legacy-code-graph-design-and-plan.md). **User guide: [docs/README.md](docs/README.md)** (install, configuration, build, viewer, MCP, scheduled rebuilds, troubleshooting, limits).

## Status

- Phase 0 (spikes and decisions): complete. Results: [designs/phase-0-results.md](designs/phase-0-results.md).
- Phase 1 (foundations): complete. `legacy-graph build` classifies files, runs adapters, merges and validates their output and loads it into
  one SQLite database with reports and a manifest.
- Phase 2 (project/build graph): complete. The built-in `project-build` adapter reads solutions and projects (`.sln`, `.vbg`, `.csproj`,
  `.vbproj`, `.sqlproj`, `.vbp`) into projects, assemblies, framework targets, references and file membership.
- Phase 3 (T-SQL): complete. The built-in `tsql` adapter reads `.sql` files into tables, columns, views, procedures, functions, triggers, foreign keys,
  reads/writes/executes between them, and SQLCMD includes, with per-edge evidence and confidence. Accuracy is measured without SQL Server:
  [designs/tsql-accuracy.md](designs/tsql-accuracy.md). 
- Phase 4 (.NET and JavaScript): complete. The built-in `codegraph` adapter maps codegraph 1.6.2 (C#, VB.NET, JavaScript) into types, methods, calls, instantiation, inheritance and type use, checks cross-project edges against the project references, and runs on a staging copy so the repository is untouched. Accuracy: [designs/codegraph-accuracy.md](designs/codegraph-accuracy.md). 
- Phase 5 (XML, iBATIS, services): complete (tag `phase-5`). The built-in `xml` adapter reads iBATIS/MyBatis maps and configuration, application config (secrets redacted), XSD, XSLT, WSDL and ASMX/SVC; the new link stage connects C# call sites to statements, statements to stored procedures and tables, and endpoints to their classes. Accuracy: [designs/ibatis-accuracy.md](designs/ibatis-accuracy.md).
- Phase 6 (MCP v1): complete (tag `phase-6`). `legacy-graph mcp` serves a built graph to MCP clients over stdio through
  a shared query library (`legacy_graph.query`): 17 read-only tools, trust filters, cited evidence on every edge. Agent baseline: 32 questions, all answered
  with cited evidence ([designs/agent-baseline.md](designs/agent-baseline.md)); the iBATIS data in that baseline comes from the Phase 5 `xml` adapter and link stage.
- Phase 7 (classic ASP and VB6/COM): complete (tag `phase-7`). The built-in `vb6-asp` adapter reads ASP pages and includes, VBScript and VB6 classes and modules into pages, includes, procedures, classes and COM components, with includes, calls, instantiation by ProgID, page references and SQL found in ADO strings; the new `com` and `adosql` linkers connect a ProgID to the VB6 class that implements it, a method call to the procedure, and SQL names to tables and procedures. Accuracy: [designs/asp-vb6-accuracy.md](designs/asp-vb6-accuracy.md).
- Phase 8 (web markup, generators, pipelines): complete (tag `phase-8`). The built-in `web` adapter reads Web Forms pages and controls, Razor views, HTML, style sheets and HTML components (page to code-behind, master page, user controls, partial views, scripts, style sheets), the `web` linker ties pages and views to their .NET types, handlers and controllers, the `generators` adapter reads T4 and CodeSmith templates and what they generate, and the `pipeline` adapter reads PowerShell, batch and CI YAML for build and deployment dependencies. Vendor noise is controlled in the classifier. Accuracy: [designs/web-generators-pipelines-accuracy.md](designs/web-generators-pipelines-accuracy.md).
- Phase 6b (viewer): complete (tag `phase-6b`). `legacy-graph serve` opens a local, read-only web page over a built graph: Explorer, Lineage (a table traced to its procedures, iBATIS statements, .NET methods and pages), Coverage and an edge inspector with the evidence of every edge, with the MCP trust filters and DOT/Mermaid export; a build also writes `mcp/mcp.json`. Design and usage: [designs/viewer.md](designs/viewer.md).
- Phase 9 (cross-solution LLM linker), **stage 1 done; Phase 9b (provider-agnostic LLM layer) built, stage 2 still gated** (draft, on branch `dev/phase-9b`). `legacy-graph llm extract|candidates|adjudicate|run|choose-model|review|apply|calibrate` (see below and [designs/llm-linker.md](designs/llm-linker.md)). One adjudicator interface over two wire protocols (Anthropic Messages and OpenAI-style chat completions) with providers `claude`, `openai-compatible` and `anthropic-compatible` (the last two reached by `llm.base_url`; no vendor is named), standard-library HTTP only, model selection `auto` or `pinned`, per-model calibration; **no real model has been called, and none can be unless `llm.live` is true, both spending caps are set and the key is in the environment** (all provider tests run against a fake server on 127.0.0.1). There is no GitHub Copilot provider: GitHub Models was retired on 2026-07-30, and Copilot is supported only as an MCP client of `legacy-graph mcp` (manual runs, [designs/agent-baseline.md](designs/agent-baseline.md)); a Copilot SDK adapter was considered and deliberately not built. Real calls wait for the project owner's decisions (provider, snippet policy, redaction, budget, who labels the calibration set). The calibration fixture's labels were made by an AI assistant and demonstrate the tooling only.

- Phase 10 (hardening), **stage 1 done; MCP tool tuning and incremental indexing remain open**. The user guide in [docs/](docs/README.md) (checked by tests against the code); scheduled rebuilds: a build now publishes its database, reports and manifest only when complete and verified, so a failed build leaves the previous graph untouched and a running `serve` or `mcp` keeps working across a rebuild, `legacy-graph status` and the content hash in `manifest.json` tell a script whether anything changed, with cron, Task Scheduler and GitHub Actions recipes ([docs/scheduled-rebuilds.md](docs/scheduled-rebuilds.md)); per-adapter and per-technology coverage in `reports/coverage.md` and the viewer; measured rebuild cost and the decision for nightly full rebuilds ([designs/rebuild-performance.md](designs/rebuild-performance.md)). Open: MCP tool tuning needs a model run, and incremental indexing is not justified by the measurements; the real repository has still never been run.

## Install

```
./install.sh                          # macOS / Linux
powershell -ExecutionPolicy Bypass -File .\install.ps1      # Windows
```

The script checks for Python 3.10+, offers to install it with your package manager (Homebrew, apt, dnf, zypper, pacman, apk, or winget)
if it is missing, and then runs `install.py`, which creates `.venv` and installs `legacy-graph` with its production dependencies only
(a development and test install is `--dev`). Nothing system-wide is installed without asking (`--yes` / `-Yes` answers yes for unattended use).

| Option (`install.sh` / `install.ps1`) | Effect |
|---|---|
| `--check` / `-Check` | Report what is present and what is missing; change nothing. |
| `--dev` / `-Dev` | Also install `requirements-dev.txt`: pytest, and the T-SQL parser bake-off and spike tools. Some of these are not permissively licensed (igraph, used only by a benchmark, is GPL), which is why they are never part of the default install. |
| `--with-codegraph` / `-WithCodegraph` | Also install codegraph 1.6.2 (needs Node.js 18+; the script can install it). Installed with `npm ci --ignore-scripts` from a lockfile with integrity hashes. |
| `--with-antlr` / `-WithAntlr` | Also install ANTLR 4.13.2 and its Python runtime (needs Java 11+; the script can install it). The jar is downloaded from Maven Central and checked against a pinned SHA-256 before use. |
| `--dry-run` / `-DryRun` | Print the steps without running them. |

`python install.py` can also be run directly (it needs Python 3.10+ and uses only the standard library); versions and checksums are
pinned in `tools.lock.json`. Nothing downloaded is executed during installation.

## Use

```
pip install -e .
legacy-graph validate-config --config config.json
legacy-graph build --config config.json [--keep-intermediate] [-v]
legacy-graph status --out /path/to/output          # read-only: what was built, the content hash; exit code 2 if missing or inconsistent
```

`config.json` lists the repositories to index and the output directory (an absolute path, or relative to the config file; it can be
inside a repository). Example:

```json
{
  "version": 1,
  "output": {"dir": "/path/to/output", "include_snippets": true, "keep_intermediate": false},
  "repositories": [{"name": "aqs", "path": "/path/to/aqs", "ref": "main"}],
  "adapters": [
    {"builtin": "project-build"},
    {"builtin": "tsql"},
    {"builtin": "codegraph"},
    {"name": "mine", "command": ["python", "my_adapter.py", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}", "--out", "{out_dir}"]}
  ],
  "classification": {"rules": [{"origin": "vendor", "path_glob": "legacy/lib/*"}], "ignore_globs": ["*.bak"]}
}
```

Output (only inside `output.dir`, which must be empty or created by this tool):

```
<output.dir>/
  .codegraph-output       marker: the tool refuses to write into other non-empty directories
  manifest.json           schema version, repository commits, counts, database content hash
  db/codegraph.sqlite     the graph: one portable file
  reports/                coverage.json/.md, classification-<repo>.json, classification-review-<repo>.md, rejected.jsonl
  work/                   intermediate JSONL (removed unless keep_intermediate); work/cache survives rebuilds
  viewer/                 the static web viewer for `legacy-graph serve` (copied at build and on serve; theme.json is generated from the schema)
  mcp/mcp.json            a ready-to-use MCP client configuration for `legacy-graph mcp`
```

`{"builtin": "project-build"}` runs the adapter shipped with this package (as `python -I -m legacy_graph.adapters.project_build`, so nothing in
the repository being read can shadow a Python module). It uses the classifier's file list, so membership edges only point at files that
are graph nodes, and projects inherit the origin (first-party, vendor, ...) of their file. Anything it cannot resolve (a file a project lists
that is not on disk, an MSBuild variable, a path outside the repository, an unsupported project type) is listed in the `unresolved` table
instead of being guessed.

`{"builtin": "tsql"}` reads the `.sql` files. It takes the database of a file from the SSDT project that lists it, keeps a content-hash cache in
`work/cache/tsql`, uses all cores, and writes `stats.json` (parse and fallback rate, dynamic SQL, resolution), which appears in `reports/coverage.md`.
References to objects the repository does not define are never turned into edges: system objects are counted, the rest is listed in `unresolved`.
sqlfluff is installed with the tool and gives a second opinion (`evidence_class` parser): it is MIT-licensed and depends on two MPL-2.0 packages, installed
unmodified from PyPI (see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)); if it cannot be imported the adapter runs on its own token scanner and says so in its statistics.

`{"builtin": "codegraph"}` needs codegraph (`python install.py --with-codegraph`, Node.js 18+) and should come after `project-build`, which gives it the assembly names
and the project references. It indexes only first-party, generated and demo `.cs`, `.vb` and `.js` files, in a copy of them under `work/`: the repository is never
written to, telemetry and every other network feature of codegraph are switched off, and codegraph's own database is read and discarded. Plan for 2.6 to 3.2 GB of
memory at about 5,000 files (codegraph's own).

`{"builtin": "vb6-asp"}` reads classic ASP (`.asp`, `.asa`, `.inc` and every file a page includes), VBScript (`.vbs`) and VB6 (`.vbp` projects with their `.cls` and `.bas`). It is lexical (nothing is evaluated or executed) and should come after `project-build` (for `MEMBER_OF_PROJECT`) and `tsql` (so the SQL names it finds in strings can be linked). What it cannot settle is listed in `unresolved`: a `CreateObject` with a non-literal argument (`late_bound_createobject`), an include built at run time, an ambiguous `virtual` include or ProgID, a name two scopes define differently. SQL names that the repository does not define stay `sql_object_not_found`.
`{"builtin": "web"}`, `{"builtin": "generators"}` and `{"builtin": "pipeline"}` (Phase 8) read `.aspx`, `.ascx`, `.master`, `.cshtml`, `.htm`, `.html`, `.xhtml`, `.htc`, `.css`, `.less`, `.scss`;
`.tt`, `.ttinclude`, `.cst` and the generator metadata of project files (`LastGenOutput`, `DependentUpon`, CodeSmith `.csp`); `.ps1`, `.psm1`, `.bat`, `.cmd`, `.yml`, `.yaml`. List `project-build` first:
`web` and `generators` use its file membership (the application root of `~/x` is the project directory) and `pipeline` its Solution and Project nodes. The web linker needs the `.NET`
types, so `codegraph` should come before the link stage (it always does). Nothing is evaluated or executed: expressions and variable-built paths are listed in `unresolved`
(`unexpanded_variable`), external URLs are counted by host, templates are not run, YAML is read with a safe loader, and no command line, variable value or secret is stored.
Vendor files (as the classifier decides) are not read; a first-party page that references a vendor script keeps its edge, and the target node is marked `vendor`.

An adapter is any executable that writes `nodes.jsonl` and `edges.jsonl` (and optionally `errors.jsonl`, `unresolved.jsonl`) into the
`{out_dir}` it is given; the record format is in section 5 of the design doc. A non-zero exit code fails the build.

## Cross-solution linker (optional; no model is called unless the live gate is open)

The `llm` section of the configuration is off by default. With a built database, `legacy-graph llm run --config config.json` extracts per-solution
interface summaries and the unresolved references, proposes bounded candidates by name (with the reason each was proposed), and lets the configured
adjudicator (`"provider": "mock"`, `"replay"` or, behind the live gate, `"claude"`, `"openai-compatible"`, `"anthropic-compatible"`; `"none"` refuses to run) pick a candidate, `none` or `ambiguous`. Verdicts at or above `llm.threshold`
become `LIKELY_*` edges (`evidence_class` `llm`, with model and prompt version); everything else is in `<output.dir>/reports/review/queue.md`.

```
legacy-graph llm review approve --config config.json --bucket low_confidence --kind sql_object_not_found --min-confidence 0.88 --reviewer YOU
legacy-graph llm review reject  --config config.json --ids r_0123456789abcdef --reviewer YOU
legacy-graph llm apply --config config.json          # or build with "llm": {"enabled": true}: decisions are replayed on every rebuild
legacy-graph llm calibrate --config config.json --labels labels.jsonl --target-precision 0.95      # proposes a threshold; the owner decides
```

`LIKELY_*` edges stay hidden in the query library and the MCP tools unless `include_likely` is set. Decisions live in `<output.dir>/llm/decisions.jsonl`
and survive rebuilds. Formats, guardrails, the decision gate for a real provider and the known limits: [designs/llm-linker.md](designs/llm-linker.md).

## Serve the graph to an agent (MCP)

```
legacy-graph mcp --config config.json          # reads output.dir from the build configuration
legacy-graph mcp --out /path/to/output         # or a built output directory directly (no repositories needed)
```

The server speaks the Model Context Protocol over stdio (newline-delimited JSON-RPC; stdout carries protocol messages only). It is **read-only**: the
database is opened with `mode=ro` per call and closed again (so a rebuild can replace it, also on Windows), `--immutable` is for a read-only share,
and the server never writes a file. It refuses a database with a different `application_id` or schema version. Client configuration (Claude Code,
Claude Desktop and others use the same shape):

```json
{"mcpServers": {"legacy-graph": {"command": "legacy-graph", "args": ["mcp", "--out", "/path/to/output"]}}}
```

Tools (all read-only; names resolve through `resolve_name`, an ambiguous name returns candidates and is never guessed):

| Group | Tools |
|---|---|
| Orientation | `get_schema`, `graph_stats`, `list_scopes` |
| Discovery | `search_nodes`, `get_node`, `resolve_name` |
| Traversal | `callers_of`, `callees_of`, `dependencies_of`, `dependents_of`, `neighbors`, `trace_path` |
| Domain analysis | `impact_of`, `table_usage`, `where_used_ibatis` |
| Provenance | `explain_edge`, `read_sql` (one SELECT; read-only connection, authorizer, row and time limits) |

Every traversal tool takes the trust filters `min_confidence` (default 0.8), `evidence_classes` (default: all but `llm`), `include_vendor` (default false),
`include_likely` (default false) and `origins`; every result states the filters applied, and every edge carries file, line, snippet (when stored), producer,
evidence class and confidence so an answer can be cited. Strings in results are passed through a redactor for credentials and connection strings (a
second lock; adapters should never store them). Results are capped and paged (`limit`, `next_cursor`, `truncated`). `trace_request` (ASP page or service
operation to tables) waits for Phase 7. The query library behind the tools is `legacy_graph.query` (`QueryEngine`), shared with the viewer.
The agent baseline questions, and how they are scored without a language model, are in [designs/agent-baseline.md](designs/agent-baseline.md).

A build also writes `<output.dir>/mcp/mcp.json`, a ready-to-use client configuration for `legacy-graph mcp` (the standard `mcpServers` shape, the output directory by absolute path, no secret).
`--require-version` in it makes the server refuse to start under another version of the tool than the one the graph was built with.

## Look at the graph (viewer)

```
legacy-graph serve --out /path/to/output          # or --config config.json; then open http://127.0.0.1:8765/
```

A local web page over the same query library, read-only (GET only, no write path, no database file served), bound to `127.0.0.1` (`--host` anything else prints a
warning: there is no authentication). Views: **Explorer** (repository, solution, project, file, symbol tree synced with a canvas, search, details, double-click to expand a
neighbourhood), **Lineage** (pick a table, column, procedure, iBATIS statement, page or type and see what reaches it or what it reaches as a left-to-right layered graph, with a depth
control), **Coverage** (counts by technology, origin and producer, parse failures, unresolved references) and the **Edge inspector** (file, line, snippet, producer, evidence class,
confidence, model and prompt version). The filters are the MCP trust controls with the same defaults; the graph on the canvas exports as DOT or Mermaid. A schema-version or
application-id mismatch is refused (non-zero exit; the page shows the reason if the database is replaced while running), a rebuilt database is picked up without a restart.
The frontend is plain ES modules with vendored, MIT-licensed Cytoscape.js libraries (no build step, nothing loaded from the network); everything shown from the repository is rendered
as text and the page is served with a strict Content-Security-Policy. Details, endpoints, limits: [designs/viewer.md](designs/viewer.md).

## Development

```
./install.sh --dev                      # or: pip install -e . -r requirements-dev.txt
cd tests && pytest
```

The viewer's JavaScript logic is tested with `node --test` (`tests/js/`; run from pytest when Node is installed).

Platform independence is a requirement: everything must run on Windows, macOS and Linux with Python 3.10+ (and Node only for codegraph).
CI runs the tests on all three systems with Python 3.10 and 3.12.

## License

Legacy Graph is free software under the [Apache License 2.0](LICENSE) ([NOTICE](NOTICE)). Anyone may use, modify and redistribute it, including on commercial code.
The license covers this tool only: it places no terms on the code you analyse or on the graphs the tool writes.
Everything else that ships with it, is installed with it or is used to test it is listed with its license in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Two of the Python packages that sqlfluff needs (`pathspec`, `tqdm`) are MPL-2.0 (file-level copyleft); they are installed unmodified from PyPI and nothing is owed by
this project's own code. That file explains what to do if you redistribute them yourself.

## How phases work

Work follows the phases in section 11 of the design doc. A phase is finished only when:

1. all tests pass (locally, and in CI once it exists);
2. the code is committed and pushed to `main`;
3. the commit is tagged `phase-<n>`.

The next phase does not start before that.
