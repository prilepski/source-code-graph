# Legacy Mono-Repo Code Graph: Design and Implementation Plan

Status: draft v2 · Date: 2026-11-24

v2 changes: SQLite (plus an in-memory graph for deep traversals) replaces Neo4j; config file gains an `output` section and a defined output layout (sections 4.2, 4.3); viewer added to scope (section 9.6); repo-prefixed IDs for multi-repo input; Python for everything we own; platform-independent (no .NET in the default pipeline), with a Python T-SQL parser stack evaluated in section 3.4 (sqlfluff plus token-scanner fallback, DacFx dropped, Roslyn optional). See section 14 for the decision log.

---

## 1. Context

### 1.1 The problem

We have a large legacy mono-repo (internally referred to as the "AQS" graph) that mixes many generations of Microsoft-stack technology: SQL Server projects, classic ASP with VBScript, VB6/COM, .NET Framework 4.x (C# and VB.NET), XML-driven configuration and iBATIS mappings, and a long tail of web, templating and build formats.

Engineers and AI agents cannot reliably answer questions such as:

- Which code paths read or write table X (or column Y)?
- What breaks if this stored procedure changes?
- Which ASP page or .NET service ends up calling this iBATIS map ID?
- Which solutions depend on which assemblies, COM components, services or databases?

Off-the-shelf code-graph tools cover only a fraction of these technologies (see section 3). We want one **common graph**, stored as a single portable SQLite file, that links every technology, plus **one MCP server** and **one viewer** that let agents and engineers traverse and analyse it.

### 1.2 Source inventory

The checkout inventory below comes from the project's own support list. Counts are approximate **file counts**, not lines of code, and include generated, vendored and legacy material. In particular, the large XML, SQL and ASP counts need filtering before being treated as first-party code.

#### Core indexing priorities

| Rank | Technology / formats | Approx. files | Relationships the index should extract |
|---|---|---|---|
| 1 | SQL Server T-SQL / SSDT (`.sql`, `.sqlproj`; 10 SQL projects) | 19,993 `.sql` | Tables, columns, keys, views, functions, procedures, triggers, SQL-to-SQL calls, object references, cross-database/DACPAC references. Account for SQLCMD variables and dynamic SQL where possible. |
| 2 | XML and XML-based application metadata (`.xml`, `.config`, `.xsd`, `.xsl/.xslt`, `.wsdl`, `.dtd`, `.resx`) | 8,999 `.xml`; also 204 `.config`, 273 `.xsl`, 144 `.xsd`, 22 `.wsdl`, 66 `.dtd`, 117 `.resx` | Not one undifferentiated language. Extract configuration settings, schema/type definitions, service contracts, transformations, resources, and application-to-SQL mappings. In particular, link iBATIS map IDs to SQL and application callers. |
| 3 | C# / .NET (`.cs`; old-style `.csproj`) | 5,193 `.cs`; 114 `.csproj` | Types, methods, calls, inheritance, project/assembly references, and links to SQL, services, markup and generated code. .NET Framework projects, mostly 4.8 with older targets too. |
| 4 | Classic ASP with embedded VBScript (`.asp`, `.vbs`) | 2,940 `.asp`; 85 `.vbs` | Server-side script blocks, includes, script references, page-to-handler behaviour, calls through COM/ActiveX. Pages include other ASP/HTML files. |
| 5 | Visual Basic 6 / COM / ActiveX (`.cls`, `.bas`, `.vbp`, `.vbg`) | 2,338 `.cls`; 400 `.vbp`; 9 `.vbg`; 7 `.bas` | Class/module definitions, project membership, COM references, referenced DLL/type libraries, calls across VB6, .NET interop and ASP. Lives under the legacy `AQSVB_DEPRECATED` area. |
| 6 | VB.NET / .NET (`.vb`; old-style `.vbproj`) | 1,701 `.vb`; 76 `.vbproj` | Same semantic relationships as C#, including cross-language references between C# and VB.NET projects. |
| 7 | JavaScript (`.js`, `.jsm`) | 759 `.js`; 135 `.jsm` | Imports/references, function calls, links between scripts and HTML/ASP/Web Forms. Some `.jsm` is bundled XULRunner code, so distinguish vendor from application code. |
| 8 | ASP.NET and web markup (`.cshtml`, `.aspx`, `.htm`, `.html`, `.xhtml`) | 309 `.cshtml`; 71 `.aspx`; 502 `.htm`; 89 `.html`; 9 `.xhtml` | Link views/pages to code-behind, handlers, controllers, scripts, styles and services. Support Web Forms and older ASP.NET conventions, not just modern Razor. |

#### Important supporting formats

- **Web styling:** CSS (532), LESS (90), SCSS (15), legacy IE behaviours (`.htc`, 30). Resolve references from pages to scripts/styles/behaviours; full semantic analysis is low priority.
- **XML transformations and contracts:** XSLT (276 `.xsl/.xslt`), XSD (144), WSDL (22), ASMX (18), SVC (5), ASAX (6). Link service endpoints, operations, contracts, generated clients and transformations.
- **Code generation:** CodeSmith templates (`.cst`, 242) and T4 templates (`.tt`, 50). Link template inputs and generators to generated C#/VB outputs.
- **Build and project metadata:** Visual Studio solutions (26 `.sln`), C#/VB projects (114 `.csproj`, 76 `.vbproj`), SQL projects (10 `.sqlproj`), plus legacy VB6 project files. Essential for project membership, build dependencies, target frameworks and reference resolution.
- **Automation/configuration:** PowerShell (36 `.ps1`), batch (57 `.bat`, 2 `.cmd`), YAML (23 `.yml`, including Azure Pipelines). Extract build/deployment dependencies and file inputs rather than ordinary call graphs.
- **COM/XPCOM and legacy browser integration:** COM/type-library references matter for VB6 and ASP interop. The checkout also contains XUL/XULRunner-era assets; much is bundled, so index application-facing interfaces selectively.

#### Lower priority or likely vendored

PHP (8 files) and ActionScript (6 files), mostly demo or third-party; bundled XULRunner assets and JavaScript libraries. For the main graph: **exclude or label as vendor/demo first**, add language support only if agents need to trace into them.

#### Required project/build support (graph inputs, not optional metadata)

- Old-style Visual Studio/MSBuild `.sln`, `.csproj`, `.vbproj`
- SSDT `.sqlproj`, DACPAC references, SQLCMD variables
- VB6 `.vbp`/`.vbg` files and COM references
- ASP.NET Web Forms/MVC and ASMX/WCF service conventions
- CodeSmith/T4 generation mappings

#### Practical order (from the inventory owner)

1. Project/build resolution first.
2. Then T-SQL, C#, VB.NET, Classic ASP/VBScript, VB6/COM.
3. Then XML/iBATIS, services, web markup and JavaScript.
4. Finally generators, styling, and pipeline/configuration relationships.
5. Keep vendor/generated-code classification in the **first pass**, or large file collections will distort both the graph and agent retrieval.

---

## 2. Goals and non-goals

### Goals

1. **Orchestrate** many different parsers behind one strict adapter contract.
2. **Load** all results into one SQLite database with a shared schema and stable, canonical IDs. No database server is required to build, ship or query it.
3. Provide **one MCP server** with task-shaped tools for traversal, impact analysis and tracing across technologies.
4. Make every edge **auditable**: who produced it (parser, codegraph, regex, LLM), with what evidence and confidence.
5. Support **cross-solution** links (26 solutions) using deterministic matching plus an LLM adjudicator.
6. Be **reproducible**: pinned tool and model versions, content-hash caching, deterministic IDs.
7. Be **configuration-driven and relocatable**: one JSON config lists the source repositories and the output directory; all results are written only inside that directory, which can be anywhere (including inside another repo).
8. Ship a **viewer** for exploration and lineage (upstream/downstream) alongside the MCP, both reading the same database through one shared query library.

### Non-goals (v1)

- Full semantic analysis of CSS/LESS/SCSS, PHP, ActionScript or bundled XULRunner code.
- Real-time incremental indexing (full rebuilds with a content-hash cache first).
- Committing, pushing or publishing results to any target repository. This project only writes to the configured output directory.
- A whole-graph "hairball" visualisation. The viewer is neighbourhood- and lineage-oriented.
- Running a graph database server (Neo4j or similar). An optional Neo4j export may be added later behind the JSONL contract.
- Runtime/dynamic analysis (no tracing of live systems).

---

## 3. Prior art assessment

### 3.1 codegraph (colbymchenry/codegraph)

- Tree-sitter + SQLite knowledge graph served over MCP; local, no API keys.
- Languages documented in its README include TypeScript, JavaScript, Python, Go, Rust, Java, C#, **VB.NET**, PHP, Ruby, C/C++, Swift, Kotlin, plus Terraform, Svelte, Vue, Liquid and Pascal/Delphi, among others.
- **Covers from our inventory:** C#, VB.NET, JavaScript (ranks 3, 6, 7; roughly 7.5k files).
- **Not covered (no evidence found):** T-SQL (only open PRs), Classic ASP/VBScript, VB6/COM, ASPX/Razor, the XML family, MSBuild/SSDT/VB6 project files, CodeSmith/T4.
- Resolution is syntactic and name-based; no project/reference awareness found (confirmed in Phase 4: no type inference either; the adapter checks its cross-project edges against the project references, see `designs/codegraph-accuracy.md`). It also writes its index into the directory it indexes, reports nothing about directories it skips by default, and sends anonymous telemetry unless switched off.
- **Extensible:** adding a language is a `LanguageDef` file plus one registry entry; a custom-extractor path exists for non-tree-sitter formats.

### 3.2 multi-repo-graph (prilepski/multi-repo-graph)

Public, MIT-licensed batch indexer. What it does (from its README):

- Stages 0-8: validate, clone, `codegraph index` (worker pool), export, Neo4j ingest, verify, artifacts, publish and deploy.
- Neo4j **portfolio graph** using the "java-graph" schema: Repositories, Packages/Files, Types, Methods/Fields, inheritance, imports, name-level `CALLS` with counts; same-FQN types merge across repos.
- Cross-repo `INTEGRATES` edges derived from name references, with evidence classes (submodule/code/config/comment/docs).
- Versioned snapshots (Neo4j dumps + codegraph DBs) in a "workspace" repo; a WebGL viewer; verification gates (exact counts + sampled edge checks).
- Two MCP servers: **MFLens** (60+4 tools over the portfolio graph, "unchanged java-graph contract") and **codegraph-portfolio** (5 fan-out tools over per-repo codegraph DBs).

**Fit for this project:**

| Aspect | Assessment |
|---|---|
| Orchestration pattern | Good reference (staged pipeline, verification gates, snapshots). Its Neo4j ingest is not reused. |
| Schema | OO-centric (Type/Method/Field). Does not model tables, procs, ASP pages, COM classes, iBATIS maps or projects. |
| Parsers | Only codegraph's. No documented plug-in point for external adapters (not verified in source). |
| Unit of work | Many repos; ours is one mono-repo with 26 solutions. |
| MCP | See section 9.1. |
| Viewer | Reuse the ideas (no build step, lazy neighbourhood API with caps, tree panel plus canvas, filter chips, stats pane). Do not reuse the code: one ~80K-character HTML file, hard-wired to Repository/Package/Type/Method labels, force-directed layout, Neo4j-backed. See section 9.6. |

**Decision:** build a new orchestrator with our own schema, **reusing codegraph as one adapter** and borrowing multi-repo-graph's ideas (staged pipeline, verification gates, snapshot artifacts). Re-evaluate forking after the Phase 0 spike if its ingest or snapshot code proves reusable.

### 3.3 Parsers and libraries to use

| Need | Candidate | Notes |
|---|---|---|
| T-SQL | **sqlfluff** (`tsql` dialect) plus an in-house token scanner | Pure Python, cross-platform. Evaluated in section 3.4. Primary parser: sqlfluff; the scanner is the fallback and cross-check. |
| SSDT projects / DACPAC references | Our own `.sqlproj` XML reader (stdlib/lxml) | Reads files and references directly. DacFx is **not used**: building legacy `.sqlproj` files needs Windows/SSDT (section 3.4). |
| C#/VB.NET | codegraph (Node subprocess, tree-sitter) plus our Python `.csproj`/`.vbproj` reader | No .NET build required. |
| C#/VB.NET semantics (optional) | Roslyn, syntax-only, as an optional adapter | Only if the Phase 0 measurement shows codegraph's call resolution is too coarse. Needs a .NET install but no project build. Not part of the default pipeline. |
| VB6 | ANTLR4 VB6 grammar (ProLeap-derived), Python runtime | Syntax only; COM semantics are ours to add. Parser generation needs Java once, at development time, not at runtime. Verify Python-runtime speed in Phase 0. |
| ASP | Custom splitter + VBScript parse | Needs `<% %>` block extraction and `#include` handling. |
| XML family | `lxml` / stdlib `xml.etree` | iBATIS, WSDL, XSD, config, resx. |
| T-SQL oracle (dev only) | ScriptDOM or `sys.sql_expression_dependencies` on a deployed database | Used once to measure parser accuracy; never a runtime dependency. |

### 3.4 T-SQL parser evaluation (Python, 2026-11-24)

Constraint: the tooling must run on Windows, macOS and Linux without a .NET install. Four Python libraries were tested on 26 synthetic SSDT-style samples written for this evaluation (procs, functions, triggers, MERGE, dynamic SQL, cursors, SQLCMD variables, cross-database and linked-server names, `INSERT ... EXEC`, XML methods, PIVOT). Expected: 53 object references, 16 writes, 8 execs. All libraries received the same `GO` splitting and SQLCMD preprocessing.

| Library | References found (of 53) | Clean parses (of 26) | Writes (of 16) | Execs (of 8) | Speed (1 core) |
|---|---|---|---|---|---|
| sqlfluff 4.1 (`tsql`) | 49 | 25 | 10 | 7 | about 9.5 KB/s, linear (19 to 24 KB/s on the real corpus below) |
| sqlglot 30.34 | 33 | 16 | 6 | 3 | about 470 KB/s |
| sqloxide 0.61 | 15 | 9 | not measured | not measured | very fast |
| sqllineage 1.5.6 | 8 | 8 | not measured | not measured | slow |
| Token scanner (about 25 lines of regex) | 52 | n/a | 15 | 8 | fast |

Findings:

- **sqlfluff** is the most accurate parser and degrades gracefully: unparsable regions are marked, not fatal. It failed on XML `.value('(@id)[1]', ...)` syntax.
- **sqlglot** is about 50 times faster but weaker on T-SQL. It hard-fails on `INSERT ... EXEC` and some function bodies, falls back to a raw `Command` on `BEGIN TRY`, and in one case **silently dropped** the `FROM ... JOIN` of `UPDATE ... OUTPUT ... INTO ... FROM` with no warning.
- **sqloxide** rejects procedure parameters (`CREATE PROCEDURE dbo.p @a INT AS`). **sqllineage** refuses `CREATE PROCEDURE`, `TRIGGER` and `INDEX`. Neither is usable.
- The **token scanner** matched or beat every parser on this corpus, but it is blind to structure (no alias resolution, no column lineage) and was tuned on the same corpus, so its score is optimistic.
- Not tested: the ANTLR T-SQL grammar (a tool download was blocked during the evaluation), sqlparse, tree-sitter SQL grammars.
- Throughput planning: about 3 hours of single-core time per 100 MB of SQL (about 18 minutes on 10 cores), mitigated by multiprocessing and the content-hash cache. Total SQL size is not yet known.

Caveats: the corpus is small, synthetic and written by us.

**Real-corpus bake-off (Phase 0, WideWorldImporters SSDT projects from `microsoft/sql-server-samples`, 409 `.sql` files, 10.2 MB; `tests/tsql-eval/bakeoff.py`).** There is no independent oracle in this environment (no SQL Server), so these numbers show robustness and cross-agreement, not accuracy.

| Library | Files parsed cleanly (of 392 under 200 KB) | Throughput per core |
|---|---|---|
| sqlfluff | 365 (93%) | 19 to 24 KB/s |
| sqlglot | 176 (45%) | about 800 to 1,100 KB/s |
| sqloxide | 86 (22%) | about 5,000 KB/s (but fails on most files) |
| token scanner | 409 of 409 (never fails) | about 5,000 to 6,000 KB/s |

- sqlfluff's 27 degraded files are SQL Server 2014+ syntax it does not know (`WITH (MEMORY_OPTIMIZED = ON)`, `CONTAINS MEMORY_OPTIMIZED_DATA`).
- **Size cap:** 17 of 409 files (8.3 of 10.2 MB, 82% of the bytes) are above 200 KB; they are data-seeding scripts (one is 2.9 MB). Parsing them with sqlfluff takes minutes per file. Decision: files above a size cap (default 200 KB, configurable) go to the token scanner only, flagged in the coverage report.
- sqlfluff and the scanner agree exactly on the referenced-object set for 320 of 392 files (mean Jaccard 0.90, after fixing scanner bugs that the real corpus exposed; 23 of the 72 disagreeing files are files sqlfluff could not fully parse). Where they differ, both are wrong in different ways: the scanner misses temporal-table history references and calls to user-defined functions it cannot see; sqlfluff misses `NEXT VALUE FOR` sequence references and, for files it cannot fully parse, whole statements; both needed alias handling (`UPDATE c ... FROM t AS c` must not report `c` as a table). They are complementary.
- **Decision (refines the layered approach below):** the scanner runs on every file, not only as a fallback. Its results are merged with sqlfluff's, each edge keeps its own `evidence_class` (`parser` or `regex`) and confidence, and edges found by only one source are marked so. This also lets the coverage report show the disagreement rate.
- Real-file accuracy (recall and precision) is still unmeasured; it needs an oracle (see Phase 0 status in section 11).

Decided approach (layered, matching `evidence_class`):

1. In-house preprocessing: `GO` splitting, SQLCMD (`:setvar`, `:r`, `$(var)`), dynamic-SQL detection.
2. sqlfluff for structure: DDL (columns, keys, FKs), statement boundaries, alias-aware extraction. Evidence `parser`, confidence 1.0.
3. Token scanner on every file (and the only analyser for files above the size cap): fills gaps in unparsable regions and covers things the parser misses (sequences). Evidence `regex`, lower confidence; disagreements are reported in the coverage report.
4. Optional, untested: feed individual statements from sqlfluff into sqlglot for column-level lineage.

Platform notes. Roslyn syntax parsing, DacFx and ScriptDOM do run on macOS and Linux via .NET, but legacy projects do not build there. Roslyn's `MSBuildWorkspace` often cannot load .NET Framework projects on .NET Core. Legacy (non-SDK) `.sqlproj` files build off Windows only through workarounds, or after conversion to SDK-style `Microsoft.Build.Sql`, which would require modifying the source projects. The default pipeline therefore avoids .NET entirely.

---

## 4. Architecture

```
config.json (repositories[] + output.dir)
   │
   ▼
Stage 0  classify  ── first-party / vendor / generated / demo tags
   │
   ▼
Stage 1  project-build adapter ─────────────┐
Stage 2  language adapters (parallel)       │
   ├─ tsql (sqlfluff + token scanner)       │
   ├─ dotnet-codegraph (Roslyn optional)    ├─►  JSONL: nodes + edges
   ├─ vb6-asp                               │    (evidence_class, confidence)
   ├─ xml-ibatis                            │
   └─ web-js                                │
Stage 3  deterministic linkers ─────────────┤
Stage 4  LLM linkers (candidates → verdict) ┘
   │
   ▼
Stage 5  canonicalize · validate · dedupe   (code, not prompts)
   │
   ▼
Stage 6  SQLite build: bulk insert (sorted) → FK check → indexes → FTS → VACUUM
   │
   ▼
Stage 7  verification gates + coverage report
   │
   ▼
<output.dir>/db/codegraph.sqlite
   │
   ▼
Query library (SQL for bounded queries, in-memory graph for deep traversals)
   ├─► Stage 8a  MCP server (task-shaped tools, read-only)
   └─► Stage 8b  Viewer server + static viewer bundle
```

Principles:

1. **Adapters know nothing about the store; the loader knows nothing about parsers.** The JSONL contract and schema are the only interfaces. This also keeps an optional Neo4j (or other) loader cheap to add later.
2. **Adapters are subprocesses** in whatever runtime suits them (.NET, Node, Python).
3. **Deterministic first, LLM last, and only over bounded candidates.**
4. **Every edge carries provenance.**
5. **Dangling edges are rejected**, never auto-created. The database enforces it with foreign keys on `edges`, verified by `PRAGMA foreign_key_check` after load.
6. **The tool writes only inside `output.dir`.** It never modifies source repositories.

### 4.1 Repository structure

```
source-code-graph/                  # this repository
├─ pyproject.toml                   # package `legacy-graph`, Python 3.10+, runtime dependency: PyYAML
├─ src/legacy_graph/
│   ├─ schema/                      # node-types.yaml, edge-types.yaml (labels, ID prefixes, endpoint rules): packaged data
│   ├─ rules/classify.yaml          # default vendor / generated / demo rules
│   ├─ schema_def.py ids.py jsonl.py records.py     # schema, canonical IDs, JSONL contract, record validation
│   ├─ config.py output.py cache.py classifier.py   # configuration, output layout, hash caches, first-pass classification
│   ├─ assemble.py loader.py verify.py report.py    # merge + validate, SQLite build, verification gates, reports
│   ├─ orchestrator.py cli.py                       # stage runner and `legacy-graph` command
│   ├─ adapters/                    # (Phases 2+) project-build, tsql, dotnet-codegraph, vb6-asp, xml-ibatis, web-js, generators
│   ├─ linkers/                     # (Phases 5+) deterministic and LLM cross-solution linkers
│   ├─ query/                       # (Phase 6, built) shared query library: SQL path, numpy CSR graph, trust filters, redaction, guarded read_sql
│   ├─ mcp/                         # (Phase 6, built) stdio JSON-RPC server and tool catalogue, a thin layer over query/
│   └─ viewer/                      # (Phase 6b, built) `serve`: local read-only HTTP API (api.py, server.py), theme, bundle copy, mcp.json; web/ = ES modules + vendored Cytoscape.js
├─ tests/
│   ├─ unit/ e2e/                   # unit tests; end-to-end two-repository fixture with a real adapter subprocess
│   ├─ corpora/                     # pinned open-source corpora, license gate, fetcher
│   ├─ tsql-eval/ spikes/           # Phase 0 evaluation and storage spike (with their own tests)
├─ designs/                         # this document and phase results
└─ .github/workflows/ci.yml         # Linux and Windows x Python 3.10, 3.12 on push and PR; macOS by manual run (workflow_dispatch)
```

Run output never goes in this repository: all results go to `output.dir` (section 4.2).

The whole tool is one Python package with console scripts: `legacy-graph build --config <file>`, `legacy-graph serve --out <dir>`, `legacy-graph mcp --out <dir>`. It is installable with `pipx`/`uvx`, so the MCP can be pinned by version.

### 4.2 Configuration and output

The input is one JSON file. It lists the source repositories and states where results go.

```json
{
  "version": 1,
  "output": {
    "dir": "/abs/path/to/output",
    "include_snippets": true,
    "keep_intermediate": false
  },
  "repositories": [
    { "name": "aqs", "path": "/abs/path/aqs", "ref": "main", "scopes": ["all"] }
  ]
}
```

Rules:

- `output.dir` is an absolute path (`~` and `${ENV}` expanded; relative paths resolve against the config file). It can be a fresh directory or a directory inside another repository. Committing is outside this project.
- Repository `name` values match `[a-z0-9_-]+` and are unique. They prefix every path-based ID (section 5.2).
- The tool writes a `.codegraph-output` marker file. It refuses to write into a non-empty directory that lacks the marker.
- The classifier always excludes `output.dir`, so output placed inside a source repo is never indexed.
- `include_snippets: false` stores only file and line as edge evidence. Use it when the output goes to a repo whose readers cannot see the source repos.
- `keep_intermediate: false` deletes `work/` after a successful run.

Output layout:

```
<output.dir>/
├─ .codegraph-output
├─ manifest.json        # schema version, run id, tool versions, repo commit SHAs, counts, db content hash,
│                       # compatible viewer/MCP versions
├─ db/
│   └─ codegraph.sqlite # the graph; single file, journal_mode=DELETE, VACUUMed
├─ viewer/              # static bundle, version-stamped (copied from the package)
├─ mcp/
│   └─ mcp.json         # ready-to-paste client config; pins the legacy-graph version
├─ reports/             # coverage, verification, LLM review queue
└─ work/                # intermediate JSONL, errors.jsonl, hash cache; safe to delete or gitignore
```

Placement of components:

| Component | Where it lives | Why |
|---|---|---|
| Call graph | `db/codegraph.sqlite` in the output | Data; the thing people transfer. |
| Viewer | Static bundle copied into `viewer/` | Small, static, version-stamped; works on a fresh checkout. |
| MCP server | Versioned package (not copied); `mcp/mcp.json` holds the pinned launch config | Code copied into committed folders goes stale. |

Compatibility: the database sets `PRAGMA application_id` and `PRAGMA user_version` (= schema version). The viewer and MCP refuse to open a database whose schema version they do not support. `manifest.json` records the matching versions.

Committing guidance (for whoever owns the target repo): `db/`, `reports/` and `work/` are separate so they can be committed selectively. A binary db committed on every run bloats git history; prefer Git LFS, a compressed `codegraph.sqlite.zst`, or release artifacts. Determinism is defined logically (a content hash over sorted rows recorded in the manifest), not as byte-identical files.

Rebuilds (Phase 10): a build writes the database and reports under `work/stage/` and replaces `db/codegraph.sqlite`, `reports/` and `manifest.json` only when everything succeeded and verified, so the previous build stays intact and served until the swap, and a failed build leaves it untouched. `legacy-graph status` reads the manifest and checks it against the database; `db.content_hash` in the manifest is the signal that a rebuild changed nothing (it excludes the build time). The tool does not lock `output.dir`.

### 4.3 Storage and graph access

SQLite is the only store. Two access paths share one query library (`query/`):

1. **SQL path** for bounded work: search, node details, one-hop neighbours, listing, provenance, and one- or two-hop expansions. Uses composite indexes on `edges(src, rel)` and `edges(dst, rel)`, and FTS5 for names.
2. **In-memory graph path** for deep or global work: transitive `callers_of`/`callees_of`/`impact_of`, `trace_path`, and any traversal beyond a small depth. At process start (lazily), the library loads `(src, dst)` plus filter columns (`rel`, `confidence`, `evidence_class`) from SQLite into **numpy/scipy CSR adjacency matrices, one per direction** (decided by the Phase 0 storage spike; see `designs/phase-0-results.md`). Depth-limited traversals are vectorised BFS over the CSR arrays; shortest path uses `scipy.sparse.csgraph`. Trust filters are applied during traversal. The structure is rebuilt when the db content hash changes. Node and edge details are still read from SQLite. Rejected: `igraph` (GPL-2.0-or-later: a copyleft dependency; the fastest for shortest paths) and `rustworkx` (Apache-2.0, but 5 to 15 times slower on the measured traversals and needs a second reversed graph for upstream queries). NetworkX is for small extracted subgraphs only.

The in-memory graph is an accelerator, not a requirement: at 1M nodes and 5M edges the SQL path alone answered even a hub impact query to depth 3 (190,000 nodes) in 0.34 s, so the SQL path remains the correct fallback if the structure is not loaded.

SQLite is opened read-only (`mode=ro`, plus `immutable=1` when the file is on a read-only share) by the MCP and viewer. Only the loader writes.

What we give up compared with Neo4j, and how it is handled: no Cypher (replaced by guarded `read_sql` plus readable views); no native graph algorithms (handled by the in-memory CSR graph); no Neo4j Browser/Bloom (replaced by the viewer). Measured at 1M nodes and 5M edges (synthetic, integer keys): database 296 MB, full build about 11 s, CSR graph built from SQLite in about 1.4 s using about 100 MB. Real data will differ (real graphs cluster and carry evidence payloads); re-measure when real counts exist.

---

## 5. Data contract

### 5.1 JSONL records

Each adapter writes `nodes.jsonl` and `edges.jsonl`.

```json
{"type":"node","id":"sqlproc:aqs.dbo.usp_getorder","label":"StoredProcedure",
 "props":{"name":"usp_GetOrder","schema":"dbo","database":"AQS"},
 "file":"aqs/db/Orders/usp_GetOrder.sql","line":1,
 "origin":"first-party","producer":"tsql-sqlfluff@1.0"}

{"type":"edge","rel":"READS","from":"sqlproc:aqs.dbo.usp_getorder",
 "to":"sqltable:aqs.dbo.orders",
 "evidence":{"file":"aqs/db/Orders/usp_GetOrder.sql","line":14,"snippet":"FROM dbo.Orders o"},
 "evidence_class":"parser","confidence":1.0,
 "producer":"tsql-sqlfluff@1.0"}
```

Rules enforced by `records.py` and `assemble.py` (Phase 1):

- Required on every node: `id` (with the label's prefix, see `schema/node-types.yaml`), `label`, `props.name`, `producer` (`name@version`); `origin` defaults to `first-party`. Required on every edge: `rel`, `from`, `to`, `evidence_class`, `confidence` in `[0,1]`, `producer`.
- `evidence_class` is one of `parser`, `codegraph`, `regex`, `llm`, `config`, `structural` (`structural` = containment facts such as Repository CONTAINS File, confidence 1.0). `llm` is allowed only on `LIKELY_*` types, which in turn require `llm`, `model` and `prompt_version`.
- `file` values are repository-qualified (`<repo>/<path>`, forward slashes, the first segment must be a configured repository name), matching the path part of file IDs.
- Unknown keys are rejected. Invalid records are rejected and listed in `reports/rejected.jsonl`; they are never repaired.
- An edge whose endpoint is not an assembled node (dangling) is rejected, never auto-created; so is an edge whose endpoint labels are not allowed for its relationship type.
- Adapters may also write `errors.jsonl` (per-file parse failures: `producer`, `file`, `line`, `message`) and `unresolved.jsonl` (`from`, `text`, `kind`, `file`, `line`, `producer`); both go into database tables.

### 5.2 ID canonicalization (in code, never in prompts)

| Entity | Canonical ID form | Normalization |
|---|---|---|
| SQL object | `sql{kind}:<db>.<schema>.<name>` | Strip brackets/quotes, case-fold, resolve SQLCMD variables, default schema `dbo`. |
| File | `file:<repo>/<repo-relative-path>` | Forward slashes, case as on disk. `<repo>` is the config `name`. |
| Project | `project:<repo>/<repo-relative-path>` | Path to `.csproj`/`.vbproj`/`.sqlproj`/`.vbp`. |
| Solution | `solution:<repo>/<repo-relative-path>` | Path to `.sln` or `.vbg`. |
| Assembly or framework | `assembly:<name>` | Case-folded (assembly names are case-insensitive); the first spelling seen is kept as `name`. Frameworks use their moniker (`net48`, `net6.0`) and `kind: framework`. |
| COM type library | `com:typelib:<guid>` | Lower-case GUID without braces; the name is a property. Shared by VB6 `Reference=`/`Object=` and MSBuild `COMReference`. |
| .NET type/method | `dotnet:<assembly>:<fqn>` | Assembly case-folded as above; include signature for overloads. |
| VB6 class | `vb6:<repo>/<project-path>:<ClassName>` | Plus `ProgID` alias node (`Lib.Class`). |
| COM ProgID | `com:<ProgID>` | Case-insensitive. |
| iBATIS statement | `ibatis:<namespace>.<id>` | |
| ASP page | `asp:<repo>/<repo-relative-path>` | |
| Service operation | `svc:<contract>:<operation>` | |

Path-based IDs carry the repository prefix so several source repositories can coexist without collisions. Logical identities that are meant to be shared across repositories (SQL objects by database/schema/name, assemblies, ProgIDs, service contracts, iBATIS namespaces) have no repo prefix; this is how cross-repo links resolve to the same node.

Unresolved targets become `Unresolved` placeholder entries in a side file (not graph nodes) so linkers can pick them up.

---

## 6. Graph schema (proposed v1)

### 6.1 Node labels

`Repository`, `Solution`, `Project`, `Assembly`, `File` (with `origin`: first-party/vendor/generated/demo), `Database`, `Table`, `Column`, `View`, `StoredProcedure`, `Function`, `Trigger`, `DotnetType`, `DotnetMethod`, `Vb6Class`, `Vb6Module`, `AspPage`, `AspInclude`, `ComComponent`, `IbatisStatement`, `Service`, `ServiceOperation`, `XmlSchema`, `XsltTransform`, `ConfigSetting`, `ScriptFile` (JS/PS/bat), `Template` (CodeSmith/T4), `Pipeline` (YAML).

All nodes also carry shared properties: `id`, `name`, `repo`, `file`, `line`, `origin`, `producer`, `solution`.

### 6.2 Relationship types

| Group | Relationships |
|---|---|
| Structure | `CONTAINS`, `MEMBER_OF_PROJECT`, `PART_OF_SOLUTION`, `HAS_COLUMN` |
| Build | `REFERENCES_PROJECT`, `REFERENCES_ASSEMBLY`, `TARGETS_FRAMEWORK`, `BUILDS`, `GENERATES` |
| Code | `CALLS`, `INHERITS`, `IMPLEMENTS`, `IMPORTS`, `INCLUDES`, `INSTANTIATES` |
| Data | `READS`, `WRITES`, `EXECUTES`, `DEPENDS_ON`, `FOREIGN_KEY_TO` |
| Mapping | `MAPS_TO`, `CONFIGURED_BY`, `EXPOSES`, `CONSUMES` |
| Cross-solution | `LIKELY_CALLS`, `LIKELY_DEPENDS_ON` (LLM-derived or low-confidence only) |

Edge properties: `evidence_class`, `confidence`, `file`, `line`, `snippet`, `producer`, optional `model`, `prompt_version`.

Rule: deterministic and parser edges use the exact types above; LLM-only cross-solution inferences use the `LIKELY_*` types so wrong inferences never pollute the exact graph.

### 6.3 SQLite physical schema (sketch)

| Table | Key columns |
|---|---|
| `nodes` | `id INTEGER PRIMARY KEY` (surrogate), `key TEXT NOT NULL UNIQUE` (the canonical ID of section 5.2), `label_id`, `name`, `repo_id`, `solution_id`, `file_id`, `line`, `origin_id`, `producer_id`, `props JSON` |
| `edges` | `src INTEGER` → `nodes.id`, `dst INTEGER` → `nodes.id`, `rel_id`, `evidence_class_id`, `confidence`, `file_id`, `line`, `snippet` (nullable per `include_snippets`), `producer_id`, `model_id`, `prompt_version` |
| lookup tables | `labels`, `rel_types`, `evidence_classes`, `origins`, `producers`, `repos`, `solutions` (small integer ids with names) |
| `unresolved` | Unresolved references from the side file: `src`, `ref_text`, `kind`, `file`, `line`, `producer` |
| `files` | Path, repo, `origin`, size, hash, parse status |
| `errors` | Per-file parse failures from `errors.jsonl` |
| `meta` / `runs` | Schema version, run id, tool and model versions, repo commit SHAs, content hash |
| `nodes_fts` | FTS5 over `name` and canonical `id` for `search_nodes` and `resolve_name` |

Indexes: `edges(src, rel_id)`, `edges(dst, rel_id)`, `nodes(label_id)`, `nodes(repo_id, solution_id)`. Readable views (for example `v_edges_named`, `v_nodes`) join the lookup tables and expose the canonical `key`, so agents and `read_sql` see names, not integers. The final schema is fixed after the Phase 1 fixture.

**Why integer surrogate keys (measured, Phase 0 spike, 1M nodes and 5M edges):** with text canonical IDs as the keys of `edges` the database was 2,006 MB, against 296 MB with integer keys (6.8 times larger); loading edges into memory took 16 s instead of 1.1 s; hub impact queries were 4 to 6 times slower. The canonical ID stays in `nodes.key` (unique, indexed) and in the JSONL contract; the loader maps keys to integers while loading. The spike used about 70-character IDs and no evidence snippets, so real databases will be somewhat larger.

---

## 7. Adapters

| Adapter | Inputs | Emits | Main risks |
|---|---|---|---|
| **classifier** | all paths | `origin` tag per file | Misclassifying vendor code; needs path rules plus header/hash heuristics. |
| **project-build** | `.sln`, `.csproj`, `.vbproj`, `.sqlproj`, `.vbp`, `.vbg` | Solutions, projects, assemblies, references, target frameworks, SQLCMD vars | Old-style csproj quirks; conditional items; hint paths. |
| **tsql** | `.sql` | Tables, columns, views, procs, functions, triggers, FKs, `READS/WRITES/EXECUTES/DEPENDS_ON` | Dynamic SQL, SQLCMD variables, cross-DB names, parser gaps (for example XML methods); throughput about 20 KB/s per core (9.5 on synthetic samples), so needs multiprocessing, caching and a size cap for data-seeding scripts. Unparsable regions fall back to the token scanner at lower confidence. |
| **dotnet-codegraph** | `.cs`, `.vb`, `.js` | Types, methods, `CALLS`, `INHERITS`, `IMPORTS` mapped from the codegraph DB | Name-based call resolution across 190 projects; an optional syntax-only Roslyn adapter if too coarse. |
| **vb6-asp** | `.cls`, `.bas`, `.vbp`, `.asp`, `.vbs` | Classes, modules, `INCLUDES`, `INSTANTIATES` (COM), page-to-handler links | ASP splitting, VBScript vs VB6 differences, late-bound COM. |
| **xml-ibatis** | `.xml`, `.config`, `.xsd`, `.xsl`, `.wsdl`, `.resx` | iBATIS statements and `MAPS_TO` SQL, config settings, service contracts, XSD types | iBATIS ID to caller matching needs the .NET adapter's output. |
| **web-js** | `.aspx`, `.cshtml`, `.htm/.html`, `.js`, `.css/.less/.scss`, `.htc` | Page-to-code-behind, page-to-script/style references | Web Forms conventions; vendor JS volume. |
| **generators** | `.cst`, `.tt` | `GENERATES` from template to output files | Template parameters and output paths. |
| **pipeline-config** | `.ps1`, `.bat`, `.cmd`, `.yml` | Build/deploy dependencies and file inputs | Shell script variability. |

Runtime rule: the default pipeline must run on Windows, macOS and Linux with only Python (3.10 or newer) and Node (for codegraph). Everything this project owns (orchestrator, adapters' glue, linkers, loader, query library, MCP, viewer server) is Python. Third-party tools stay subprocesses behind the adapter contract (codegraph is Node). No .NET is required: the T-SQL adapter is sqlfluff plus an in-house token scanner (section 3.4). A .NET-based adapter (syntax-only Roslyn) may be added as an optional extra, never a default dependency.

Adapter contract: `adapter run --repo <path> --scope <solution|all> --out <dir>`; exit non-zero only on infrastructure failure; per-file parse failures are written to `errors.jsonl` and counted in the coverage report.

---

## 8. Linkers

### 8.1 Deterministic linkers (same-solution and obvious cross-solution)

- Project references to projects and assemblies.
- .NET/VB.NET `CALLS` to SQL objects via string literals and iBATIS statement IDs.
- iBATIS statement to SQL object (`MAPS_TO`).
- ASP include resolution; ASP to ProgID to VB6 class.
- WSDL/ASMX/SVC operation to implementing type.
- Template to generated output.

### 8.2 LLM cross-solution linker

*Status: stage 1 (everything that needs no model) is built, and Phase 9b added the provider-agnostic layer (two wire protocols, four providers, model selection, per-model calibration, the live gate); see [llm-linker.md](llm-linker.md). The first real call (stage 2) waits for the project owner's decisions listed there.*

Purpose: propose links between the 26 solutions that deterministic matching cannot settle.

1. **Interface summary per solution (code):** output assemblies, public procs and tables, WSDL operations, COM ProgIDs, iBATIS IDs, ASP pages, config keys.
2. **Unresolved outbound references per solution (code):** things the parsers saw but could not resolve locally (assembly not in any project, `CreateObject` strings, service URLs, proc names not defined in the solution).
3. **Candidate generation (code):** exact, normalized and fuzzy name matching against other solutions' interface summaries, plus keyword/embedding search for leftovers. The model sees a bounded list.
4. **Adjudication (LLM, batched):** pick a candidate, "none", or "ambiguous", returning evidence snippet, confidence and reason in a fixed JSON schema.

Guardrails:

- Both endpoints must exist in the node inventory or the edge is dropped (enforced by the orchestrator).
- `evidence_class=llm`, plus `model`, `prompt_version`, `confidence` on every edge; relationship type `LIKELY_*`.
- Confidence below the threshold, or "ambiguous", goes to `<output.dir>/reports/review/`; approved decisions are cached and replayed.
- Temperature 0, pinned model, cache keyed by input hashes; re-run only for changed solutions.
- Low-specificity names (e.g. `Utils`, `GetUser`) require corroboration (shared database, namespace or deployment unit).
- Log all "none" verdicts to measure candidate-generation recall.
- Calibrate on a hand-labelled set (50-100 links across 1-2 solution pairs) before running at scale; set the auto-load threshold from measured precision.

### 8.3 LLM extraction for irregular intra-solution cases (narrow scope)

Only for: dynamic SQL and SQL in string literals, late-bound `CreateObject("X.Y")`, ASP includes built from variables, and one-line object summaries for retrieval. Same guardrails as 8.2. *Stage 1 makes `late_bound_createobject`, `unexpanded_include`, `missing_include` and the `*_ambiguous` kinds available as references with candidates (no model); one-line object summaries are not built.*

---

## 9. Query layer, MCP server and viewer

### 9.1 Review of multi-repo-graph's MCP servers

What is known (from its README; the tool list itself could not be inspected):

- **MFLens**: "60+4 tools", over the portfolio graph, retaining the original java-graph contract; includes a `fileHashMatch` drift check.
- **codegraph-portfolio**: 5 fan-out tools over per-repo codegraph SQLite DBs.

Assessment for our needs:

| Question | Answer |
|---|---|
| Good enough for traversing/analysing *this* code? | **No**, for two reasons. (1) The contract is tied to the java-graph model (Types/Methods/Fields); it has no vocabulary for tables, columns, procs, ASP pages, COM components, iBATIS statements or projects. (2) 60+ tools is a large surface for an agent to choose from (my judgement; worth testing). |
| Good as a design reference? | Yes: repo-scoped queries, drift detection, and a thin fan-out layer over local indexes are useful ideas. |
| Reuse directly? | Not recommended; the tool names and result shapes are bound to its schema. |

### 9.2 Is there a standard tool notation?

- **Protocol:** MCP is the standard. It defines how tools are declared (name, description, JSON-Schema input) and, in recent spec revisions, optional output schemas and tool annotations such as read-only hints. It does **not** define a standard vocabulary of code-intelligence tools. (From my knowledge of the spec; verify against the current revision when implementing.)
- **Data-level standards:** SCIP/LSIF and the Language Server Protocol define symbol, definition, reference and call-hierarchy concepts, and LSP-backed MCP servers exist. These are useful for *naming and semantics* of core operations (definition, references, callers/callees) but do not cover SQL objects, ASP, COM or iBATIS, so they cannot be the schema for this graph.
- **Database-generic MCP servers** (for example Neo4j's official `neo4j/mcp` and Labs `mcp-neo4j-cypher`, and generic SQLite MCP servers) expose schema inspection and raw queries. Good as a developer/debug tool; weak as the agent interface, because the agent must write correct queries against our schema every time. Published patterns worth borrowing: serve the schema as a **resource and as a tool** (for tools-only clients), validate/explain queries before executing, and keep execution read-only.
- **Convention to adopt:** Many existing code-graph MCPs converge on the same core verbs (find/locate, callers, callees, impact, node details, file listing). We follow those verbs and extend them with domain-specific tools.

### 9.3 Proposed tool set (about 18 tools, read-only)

Naming: `snake_case`, verb-first, no repo/graph prefixes beyond the server name.

**Orientation**

| Tool | Purpose |
|---|---|
| `get_schema` | Labels, relationship types, property keys, ID rules (also exposed as resource `graph://schema`). |
| `graph_stats` | Counts by label/origin/producer; coverage and parse-failure summary. |
| `list_scopes` | Solutions, projects, databases, with sizes. |

**Discovery**

| Tool | Purpose |
|---|---|
| `search_nodes` | Name/keyword search with label, solution and origin filters. |
| `get_node` | Full node details, with immediate neighbour summary. |
| `resolve_name` | Fuzzy/alias resolution (`dbo.Foo`, `[Foo]`, ProgID, iBATIS ID) to canonical IDs. |

**Traversal**

| Tool | Purpose |
|---|---|
| `callers_of` / `callees_of` | Direct and transitive (depth-limited) call relationships. |
| `dependencies_of` / `dependents_of` | Project, assembly, DB and service dependencies. |
| `neighbors` | Generic one-hop expansion with relationship filters. |
| `trace_path` | Shortest/all paths between two nodes (e.g. page to table). |

**Domain analysis**

| Tool | Purpose |
|---|---|
| `impact_of` | Blast radius of changing a node (table, column, proc, type, setting), grouped by solution and kind. |
| `table_usage` | Readers/writers of a table or column, with call chains to application entry points. |
| `where_used_ibatis` | iBATIS statement to SQL object and to application callers. |
| `trace_request` | ASP page or service operation down to procs and tables. |

**Provenance and escape hatch**

| Tool | Purpose |
|---|---|
| `explain_edge` | Evidence, producer, confidence, and model/prompt version for an edge. |
| `read_sql` | Guarded escape hatch: SELECT-only, read-only connection, SQLite authorizer, row limit and time limit (progress handler). Prefer the readable views documented in the schema resource. |

### 9.4 Cross-cutting conventions

- **Common result envelope:** `{ nodes, edges, truncated, next_cursor, query_notes }`; compact node summaries by default, detail on request.
- **Trust controls on every traversal tool:** `min_confidence` (default 0.8), `evidence_classes` (default excludes `llm`), `include_vendor` (default false), `include_likely` (default false). Results state which filters were applied.
- **Bounded output:** hard row/depth caps, pagination cursors, explicit "truncated" flags.
- **Annotations:** every tool is marked read-only.
- **Resources and prompts:** `graph://schema`, `graph://id-rules`; prompt workflows for "impact analysis" and "trace a request". Provide `get_schema` as a tool too, for clients that only support tools.
- **Stable IDs:** tools accept canonical IDs or names (resolved via `resolve_name`; ambiguity returns candidates, never a silent guess).
- **Transport:** stdio for local use; streamable HTTP for shared deployment. The database is always opened read-only, so a shared deployment is the same file on a read-only mount.

### 9.5 Shared query library

`query/` is the only code that touches the database for reading. The MCP tools and the viewer API both call it, so traversal logic, trust filters (`min_confidence`, `evidence_classes`, `include_vendor`, `include_likely`) and result envelopes are implemented once. It follows the SQL/in-memory split in section 4.3: bounded queries use SQL; transitive impact, `trace_path` and other deep traversals use the in-memory graph. Hard depth and row caps apply to both paths. Recursive CTEs are used only for small, capped expansions, never for open-ended transitive closure.

### 9.6 Viewer

**Library: Cytoscape.js**, vendored, with its layout extensions (a layered layout, dagre, for lineage; ELK is EPL-2.0 and is not used; fcose for neighbourhoods; expand-collapse for compound nodes such as project → files). Plain ES modules, no build step, split by view (not a single monolithic HTML file). Node and edge styles are generated from `schema/` (a `theme.json`), not hard-coded to one label set.

Views:

1. **Explorer:** hierarchy tree panel (repository → solution → project → file → symbol) synced with a canvas; search; click for details; double-click to expand the neighbourhood with row caps and a "truncated" indicator.
2. **Lineage:** pick a node (table, column, proc, iBATIS statement, page, type) and show upstream or downstream as a left-to-right layered graph (for example table → proc → iBATIS → .NET → ASP page), with depth control.
3. **Coverage:** counts by technology, origin and producer; parse failures; unresolved references.
4. **Edge inspector:** evidence, producer, confidence, and model/prompt version for any selected edge (the UI counterpart of `explain_edge`).

Filters mirror the MCP trust controls (confidence threshold, evidence classes, vendor, `LIKELY_*`) and default to the same safe values. Diagram export: DOT and Mermaid for pasting into documents.

Serving: `legacy-graph serve --out <dir>` starts a local HTTP API over `query/` and serves `<output.dir>/viewer/`. A zero-install static mode (the browser opens the SQLite file through sql.js) is a later option; it holds the whole file in memory, so it suits small databases only. Not validated at our scale.

Not copied from multi-repo-graph: its force-directed "constellation" layout (poor for directed lineage), its Neo4j coupling, and its hard-coded default credentials.

---

## 10. Quality and verification

- **Golden fixtures:** small, hand-verified samples per adapter (a proc with dynamic SQL, an ASP page with includes and `CreateObject`, an iBATIS map, an old-style csproj) with expected nodes/edges.
- **Run gates:** exact node/edge counts per producer; dangling-edge count must be 0; sampled edge checks against source files.
- **Coverage report:** files seen vs. parsed vs. failed, per technology and origin; unresolved-reference counts.
- **LLM calibration:** labelled link set; report precision/recall per confidence band.
- **Agent evaluation:** 30-50 real questions (impact of changing X, trace page Y to tables) with known answers; track pass rate per release. This is the measure that matters for the MCP.
- **Determinism:** same inputs plus pinned versions yield identical JSONL (sorted output, stable IDs) and an identical database content hash (hash over sorted rows; byte-identical db files are not required).
- **Database checks (Stage 7):** `PRAGMA foreign_key_check` returns nothing; `PRAGMA integrity_check` is ok; row counts match the JSONL counts per producer; `user_version` matches the package schema version.
- **Query performance gates:** timed benchmarks on a realistic-size database for 1-hop, 3-hop and 5-hop `impact_of`, `trace_path`, and `search_nodes`, plus in-memory graph load time and RSS. Targets (set at roughly 3 to 10 times the Phase 0 measurements on 1M nodes and 5M edges, so they catch regressions without being brittle; the measured values are in `designs/phase-0-results.md`): `search_nodes` and 1-hop on an ordinary node p95 under 20 ms; `impact_of` depth 3 p95 under 100 ms and depth 5 p95 under 500 ms; hub impact depth 3 (about 190,000 nodes) under 1 s; `trace_path` p95 under 500 ms; CSR graph load under 10 s and total process memory under 1 GB; SQLite build stage under 2 minutes. Re-measure when the first real database exists.
- **Viewer smoke tests:** the viewer opens a fixture database and renders the Explorer and Lineage views; a schema-version mismatch is refused with a clear message.

---

## 11. Implementation plan

Estimates are rough, for one to two engineers, and depend heavily on how deep the ASP/VB6 work goes.

### Phase 0: Spike and decisions (1 week) - done (tags `phase-0`, `phase-0b`)

Status (2026-11-24; details and numbers in `designs/phase-0-results.md`):

- [done] **Open-source corpora with license gate and fetcher** (`tests/corpora/`): one pinned corpus per technology, license-checked before use.
- [done] **Storage spike** (`tests/spikes/storage_spike.py`): SQLite plus an in-memory graph at 1M nodes and 5M edges. Decisions: SQLite confirmed; integer surrogate keys; numpy/scipy CSR graph (igraph rejected for its GPL license, rustworkx for speed). Section 4.3 and 6.3.
- [done, partly] **T-SQL parser bake-off** on 409 real `.sql` files (WideWorldImporters SSDT): robustness, throughput and cross-agreement measured; layered approach confirmed and refined (scanner on every file, size cap). **Not done:** accuracy against an oracle (needs SQL Server or ScriptDOM on a dev machine) and the ANTLR T-SQL grammar.
- [done in Phase 4] **Run codegraph on representative solutions** (C#/VB.NET resolution quality): measured on Dnn.Platform, `designs/codegraph-accuracy.md`.
- [not done] **VB6 grammar runtime check** (ANTLR VB6 grammar, Python runtime). Needs downloading and running the ANTLR tool, not approved in this environment.
- [not done] **Skim multi-repo-graph's ingest and snapshot code for reuse** (fork-vs-new). Default stays "new orchestrator".
- [done in Phase 2] **Read an old-style `.sqlproj` and its DACPAC references as XML** (own reader; DacFx not used): `adapters/msbuild.py`, verified on the WideWorldImporters SSDT projects.
- [not done] **Total SQL size of the real repository**, to size run time (needs the real checkout).
- **Exit:** decisions recorded for storage, graph library and T-SQL stack. The codegraph-vs-Roslyn decision is deferred to Phase 4, where the codegraph adapter is built (default: codegraph, Roslyn optional). If real data later misses the performance targets in section 10, evaluate an embedded graph database (for example the Kuzu forks); do not adopt one in advance.

### Phase 1: Foundations (1-2 weeks) - done (tags `phase-1`, `phase-1.1`)

- [done] Schema v1 (`schema/*.yaml`), JSONL contract, canonical ID rules, record validation.
- [done] Orchestrator: stage runner (prepare, classify, adapters, assemble, load, verify, report), adapter subprocess contract, validation (schema + dangling edges), content-hash caches.
- [done] Classifier (first-party / vendor / generated / demo) with default rules, config overrides, per-file reasons and a classification report.
- [done] Config: validation of `repositories[]`, `output`, `adapters`, `classification`; output marker and layout; `manifest.json`; the output directory is excluded from indexing.
- [done] Loader: JSONL to SQLite with integer keys, lookup tables, foreign keys, indexes, FTS5, readable views, `application_id`/`user_version`, content hash, atomic replacement, verification gates.
- [done] CI on Linux, macOS and Windows with Python 3.10 and 3.12; dependency-license guard.
- **Exit:** a synthetic two-repository fixture loads end to end through a real adapter subprocess into the output layout (`tests/e2e`); the classification report shows files by origin. Team review of the classification rules on the real repository is still to do: every build writes `reports/classification-review-<repo>.md` (origin counts, rules that fired and that never fired, where the first-party code is, largest files, first-party files that look vendored, committed build output, samples per origin, and the questions for the team); fixes go in the configuration (`classification.rules`, `classification.ignore_globs`), not in code.

### Phase 2: Project/build graph (1-2 weeks) - done

- [done] `project-build` adapter (built in, run as `{"builtin": "project-build"}`, Python only, nothing built or executed). Pure readers behind it: `adapters/msbuild.py` (old-style and SDK-style `.csproj`/`.vbproj`/`.sqlproj`), `sln.py`, `vb6.py` (`.vbp`, `.vbg`), `pathindex.py` (case-insensitive paths and MSBuild globs, because Windows-authored projects rarely match the on-disk case on Linux and macOS).
- [done] Emits `Project`, `Solution`, `Assembly` (also target frameworks, `kind: framework`), `ComComponent` (type libraries by GUID), `Database` (SSDT) nodes and `MEMBER_OF_PROJECT`, `PART_OF_SOLUTION`, `REFERENCES_PROJECT`, `REFERENCES_ASSEMBLY`, `TARGETS_FRAMEWORK`, `BUILDS`, `IMPORTS`, `DEPENDS_ON` (DACPAC references) and `CONTAINS` edges. Project nodes carry `solution` when they belong to exactly one, and the origin of their file.
- [done] Evidence and confidence: read directly = `parser`, 1.0. 0.9 for the default item globs of SDK-style projects, for `PackageReference` taken as an assembly and for solution-level build dependencies. 0.8 for items under an MSBuild `Condition`, for the database name taken from an SSDT project name, and for a VB6 type-library reference matched to a project by DLL name. 0.7 for an assumed output name.
- [done] What it will not guess goes to `unresolved`: `missing_file`, `missing_project_file`, `missing_project_reference`, `missing_import`, `outside_repository` (including references into another repository), `unexpanded_variable`, `unexpanded_property`, `unsupported_project_type`, `com_reference_without_guid`. Unreadable XML (and any DTD or entity declaration) is a per-file error; the project still gets a node with `parsed: false`.
- Known limits: MSBuild is not evaluated (no imports followed, `Directory.Build.props` and shared `.targets` are not merged; a repository-local import becomes an `IMPORTS` edge); `Condition` values are not evaluated, so conditional items are included at 0.8; `.slnx` is not read; a `PackageReference` id is assumed to be an assembly name; VB6 `Class=` entries give file membership only (the VB6 adapter creates the class nodes); cross-repository project references stay unresolved until a cross-repository linker.
- **Exit evidence:** all project and solution files of the pinned open-source corpora are read with no errors (Dnn.Platform: 84 projects in 5 solutions, 365 `ProjectReference` edges plus 18 solution-level build dependencies, none unresolved; VBCorLib: 20 VB6 projects in 3 groups; WideWorldImporters: both SSDT projects own every `.sql` file); 200 projects with 10,200 files run in 0.3 s. The real repository's 26 solutions and about 200 projects are still to be run by the team (`legacy-graph build` with `{"builtin": "project-build"}`; the coverage report and the `unresolved` table list what did not resolve).

### Phase 3: T-SQL (2-3 weeks) - done

- [done] `tsql` adapter (built in, `{"builtin": "tsql"}`, Python only). Layers: own lexer (comments, strings, brackets, nested block comments as single tokens) -> batches at `GO` and SQLCMD (`:setvar`, `:r`, `$(Var)`) -> token scanner (always runs) -> optional sqlfluff confirmation -> resolution against the objects the repository defines -> JSONL. Multiprocessing, a compressed content-hash cache (2.3% of the source size; a warm run of 10 MB takes 0.08 s), a size cap (200 KB) above which only the scanner runs.
- [done] Emits `Table`, `View`, `StoredProcedure`, `Function`, `Trigger`, `Column`, `Database` nodes and `HAS_COLUMN`, `FOREIGN_KEY_TO` (table and column level, also `ALTER TABLE ... ADD CONSTRAINT`), `CONTAINS`, `READS`, `WRITES`, `EXECUTES` (a table-valued or scalar function call is `EXECUTES`), `DEPENDS_ON` (trigger to table, system-versioning history table, functions used by a table definition) and `INCLUDES` (SQLCMD `:r`). Views and functions read tables with `READS` (schema: `READS` and `EXECUTES` now also allow a `View` as source).
- [done] Databases: the SSDT project that lists a file decides its database (project name); an unlisted file inside a project directory inherits it; otherwise a `USE`; otherwise the unknown database `_`. Names without a database part are looked up in the file's own database; a script with `USE` also sees objects of scripts that name no database. SQLCMD variables resolve from project defaults and `:setvar`; an unset variable is reported, not guessed. Files an SSDT project lists win over unlisted duplicates.
- [done] What it will not guess goes to `unresolved`: `sql_object_not_found`, `cross_database_not_in_repository`, `linked_server`, `unexpanded_variable`, `missing_include`. System objects (`sys.*`, `INFORMATION_SCHEMA`, `sp_*`/`xp_*`/`fn_*`, master/msdb/model/tempdb) are counted, not listed. Temp tables, table variables, CTEs and aliases are not references; `UPDATE alias ... FROM schema.table alias` writes `schema.table`.
- [done] Evidence: structure (definitions, columns, keys, trigger and history links) is `parser`, 1.0 (0.7 when the file ends inside an unterminated comment or string). References: found by both scanner and sqlfluff `parser` 1.0; sqlfluff only `parser` 0.9; scanner only `regex` 0.8 (no second opinion) or 0.6 (sqlfluff parsed the batch cleanly and did not see it); inside dynamic-SQL text `regex` 0.6 at most. These values are initial; the gold set did not contradict them.
- [done] Dynamic SQL: `EXEC(...)`, `EXEC @proc`, `sp_executesql` are counted per file and per object (`dynamic_sql` property); a literal-only argument is scanned (one level) and its references are flagged. Statements built by concatenation cannot be resolved statically.
- [done] Statistics in `stats.json` and the coverage report: parse status of every batch (`ok`, `degraded`, `skipped_size`, `unavailable`), fallback rate, dynamic-SQL sites and objects, reference resolution counts, edges by evidence class, cache hits, seconds.
- Deviation from the plan, on purpose (reversed on 2026-11-25, see the decision log): **sqlfluff was optional**. It is MIT-licensed but depends on two MPL-2.0 packages (`pathspec`, `tqdm`), and the product was held to permissive licenses, so it was the extra `legacy-graph[tsql-parser]`. The project owner then accepted the MPL-2.0 packages as unmodified library dependencies and sqlfluff is now a core dependency, with a license test that names exactly those two. Definitions, columns and foreign keys therefore come from the scanner's own structural DDL parse (checked: it finds exactly the 134 `FOREIGN KEY` clauses an independent regex counts in WideWorldImporters, file by file), and sqlfluff only confirms or adds references. The promotion to core was the one-line change this sentence predicted.
- **Accuracy without an oracle** (decided with the project owner: no SQL Server): (A) closed-world resolution, (B) an adjudicated gold set with confidence intervals (`tests/tsql-eval/gold`), (C) invariance tests that re-render SQL with other formatting, comments, case and batch order, (D) held-out corpora the scanner was not tuned on. Results are in `designs/tsql-accuracy.md`.
- **Exit evidence:** on WideWorldImporters (409 files, 10 MB) 84 tables, 26 views, 157 procedures, 12 functions; 1,002 columns; 105 table-level foreign keys; 828 of 829 reference sites (one per statement batch, system objects, aliases, CTEs and sequences excluded) resolve, and the one that does not is called but never defined upstream; 278 of 279 objects have the kind their SSDT folder says (the exception is a procedure upstream put in `Functions/`). Gold set: precision 157/157 (95% interval 0.976 to 1.0), recall 68/68 (0.947 to 1.0). With sqlfluff: 366 of 409 files parse cleanly, 26 degrade, 17 data-seeding scripts exceed the cap (the Phase 0 bake-off measured 365 clean of 392). Five held-out projects resolve completely. **Not measured:** accuracy on the real repository, and the proposed thresholds (precision lower bound 0.95, recall lower bound 0.90) still need the project owner's agreement.

### Phase 4: .NET and JavaScript (1-2 weeks, plus an optional Roslyn adapter) - done

- [done] `codegraph` adapter (built in, `{"builtin": "codegraph"}`, run after `project-build`). Stages the first-party, generated and demo `.cs`, `.vb` and `.js` files (vendor and minified JavaScript left out, Windows line endings converted to `\n` because codegraph's results depend on them) in a copy under `work/`, because codegraph writes its index inside the directory it indexes and this project writes only to its output directory. Runs the pinned codegraph 1.6.2 with telemetry, daemon, watcher and update check off and a throw-away `HOME`, reads its SQLite database read-only, maps it, deletes the copy.
- [done] Emits `DotnetType` and `DotnetMethod` (id `dotnet:<assembly>:<fqn>(<parameter types>)`: the assembly from the Phase 2 project data, the parameter types read from the source because codegraph reports none), `JsClass` and `JsFunction` (id `js:<repo>/<path>:<name>`) and `CONTAINS`, `MEMBER_OF_PROJECT`, `CALLS`, `INSTANTIATES`, `INHERITS`, `IMPLEMENTS`, `USES_TYPE` (new), `IMPORTS` (JavaScript files) edges with evidence class `codegraph` and codegraph's own confidence. Property accesses are `CALLS` capped at 0.7.
- [done] **Call-resolution checks against the Phase 2 project data**: codegraph resolves by name across the whole code base. A CALLS or INSTANTIATES between two assemblies that no project reference connects was wrong in 21 of 21 reviewed cases and is dropped and listed in `unresolved`; other relationships between unconnected assemblies are halved; interface-dispatch edges are checked in the implementer-to-interface direction. Three more rules came from the same review (universal object members such as `ToString` capped at 0.3; JavaScript calls between files resolved by name only capped at 0.5; minified JavaScript not indexed).
- [done] Statistics in `stats.json` and the coverage report: files staged, indexed and not indexed, vendor and minified files left out, nodes and edges by kind, signatures read, cross-assembly edges supported, dropped and unknown, failed references by language and what could be followed up, seconds.
- [decided] **Roslyn adapter: not built.** codegraph's precision after the policies is high (94 of 94 claimed reviewed edges, interval 0.961 to 1.0) and its recall on the sample is 0.78 (interval 0.58 to 0.90), all misses being missing type inference. Build the optional syntax-only Roslyn adapter only if the team needs those chained `var`/lambda/generic calls (`designs/codegraph-accuracy.md`).
- Known limits: no type inference; fields, constants, enum members, namespace imports and Web API `route` nodes are not mapped (counted; routes belong to Phase 5); a file compiled into several projects takes the first project's assembly; SQL object names inside strings are a Phase 5 linker; peak memory 2.6 to 3.2 GB (codegraph's own) at 5,000 files.
- **Exit evidence:** Dnn.Platform, 4,937 files: 50,457 nodes and 123,825 edges (with the project graph), 0 rejected records, whole pipeline about 36 to 47 s, 39 MB database; 4,145 types, 35,016 methods, 5,448 JavaScript functions; 28,551 cross-assembly edges supported by project references. Reviewed sample: precision 94/94 (lower bound 0.961), recall 18/23 (0.783; 0.581 to 0.903). Not measured: the real repository, JavaScript recall. The proposed thresholds (precision lower bound 0.90, recall lower bound 0.50 as a tripwire) need the project owner's agreement.

### Phase 5: XML, iBATIS and services (2-3 weeks) - done

- [done] **Link stage** (`linkers/`, between assemble and load): adapters that can only name the other end write `unresolved` records of agreed kinds (`ibatis_call`, `sql_read`, `sql_write`, `sql_exec`, `ibatis_type_ref`, `service_implementation`); a linker resolves them against the whole node set and returns edges, which go through the assembler's own validation (`add_edges`). A consumed record leaves the `unresolved` table; what stays carries a reason (`ibatis_statement_not_found`, `ibatis_call_ambiguous`, `sql_object_not_found`, `sql_object_ambiguous`, `type_not_found`, `type_ambiguous`). A name with several possible targets is never picked.
- [done] `xml` adapter (built in, `{"builtin": "xml"}`, Python only, expat, no entity declarations accepted). Files are classified by their root element, not by name. **iBATIS.NET / iBATIS 2 / MyBatis maps** (`sqlMap`, `mapper`; statements directly under the root or in `<statements>`): one `IbatisStatement` per `namespace.id` (provider variants of the same statement collapse into one node, the first file defines it, every variant's SQL names are reported); statement SQL is flattened (dynamic tags, `<include refid>`) and its `#param#`/`$x$`/`#{p}` markers replaced, then scanned with the T-SQL scanner; names built from a placeholder are counted, never reported; SQL Server catalog names are skipped; a `<procedure>` element names its procedure (declared, 0.95). **iBATIS configuration** (`sqlMapConfig`, MyBatis `configuration`): `IMPORTS` File to File for the maps it lists (resource paths resolved relative, then by suffix; `${variable}` paths listed as `unexpanded_variable`), type aliases, and a database hint from the connection string (`${var}` filled from the `<properties resource>` file, in memory only). **Application config** (`*.config`): `ConfigSetting` nodes for connection strings (only server, database, provider, integrated-security flag are kept) and appSettings (value `[redacted]` for secret-like keys and values). **XSD** (`XmlSchema`, `IMPORTS` for relative `schemaLocation`), **XSLT** (`XsltTransform`, `IMPORTS` for `import`/`include`), **WSDL** (`Service`, `ServiceOperation` `svc:<portType>:<op>`, `EXPOSES` through the port-to-binding-to-portType chain), **ASMX/SVC** (`Service` plus a `service_implementation` record naming the class).
- [done] **C#/VB source facts** (in the `codegraph` adapter; codegraph reports no attributes and no string literals): `ibatis_call` records for calls such as `sqlMap.QueryForObject("Account.GetAccount", ...)` with a complete string literal, only in files that mention an iBATIS type (comments blanked first), attributed to the enclosing method; `[WebMethod]` and `[OperationContract]` methods become `ServiceOperation` nodes `svc:<type fqn>:<method>` with `EXPOSES` from the method.
- [done] `ibatis` linker: caller `CALLS` statement (0.9 when the literal is namespace-qualified, 0.8 for a bare id that exactly one statement has), statement `READS`/`WRITES`/`EXECUTES` the SQL object (0.95 declared procedure, 0.8 scanned; strict label match, database hint narrows several candidates), statement `USES_TYPE` entity class (aliases expanded; a bare class name only when one type has it, 0.7), `MAPS_TO` (procedure statements, and statements that touch exactly one object, at most 0.7). `services` linker: `EXPOSES` from the implementing class to the service and from the service to the operations of that class.
- Fixed on the way, found by the real corpus: the T-SQL scanner skipped the rest of a batch after `USE db` (a `CREATE TABLE` right after `USE` was lost); SQL Server 2000 catalog views (`sysobjects`...) were reported as missing; two workers storing the same cache key collided on one temp file.
- **Accuracy without an oracle** (`designs/ibatis-accuracy.md`, `tests/ibatis-eval`): on SqlBatis every one of the 538 caller-to-statement edges is audited mechanically against the C# line it cites (0 wrong); a seeded sample of 58 statement-to-object edges plus the 45 caller edges (103 reviewed, all correct, Wilson lower bound 0.964); all 19 caller-to-statement-to-procedure chains read end to end; call-site recall 351 of 354 (file, statement) pairs, the other 3 name a statement id that exists in two namespaces and are left ambiguous on purpose; 13 of the 15 `<procedure>` statements link, the other 2 name Oracle package procedures that the repository does not define.
- Known limits: provider variants collapse into one statement, so a statement's SQL objects are the union over its variants (an Oracle test reaches the MSSQL procedure of the same statement id); a statement id built at run time (constant, concatenation, variable) is not followed; interface-typed or wrapped mapper calls are found only when the call has a literal first argument; when no connection string names a database, a table defined in several databases stays ambiguous (the SqlBatis Access, Oracle and several MSSQL maps: about 700 references); `<sqlMap embedded=...>` and `.asax`, `.ashx` are not read; WCF `system.serviceModel` configuration is not mapped; ASMX/WCF operations come from attributes on the implementing type only.
- **Exit evidence:** see `designs/ibatis-accuracy.md`. SqlBatis through all four adapters: 269 statements, 538 caller edges, 13 EXECUTES, 196 READS, 41 WRITES, 206 USES_TYPE, 0 rejected records.

### Phase 6: MCP v1 (2 weeks, can overlap with Phase 5) - done (tag `phase-6`)

- Implement the shared `query/` library first (SQL path, in-memory graph, trust filters), then orientation, discovery, traversal and `impact_of`/`table_usage`/`where_used_ibatis` on top of it.
- Agent evaluation set created; baseline run.
- **Exit:** agents answer the baseline questions for SQL, .NET and iBATIS with cited evidence.

**Built (branch `dev/phase-6`; merged and tagged only after Phase 5).**

- `query/` (`QueryEngine`): the only code that reads the database. *SQL path* (`db.py`): per-call read-only connections (`mode=ro`, optional `immutable=1`), FTS5 search with a substring fallback, name resolution in tiers (canonical id; id ignoring case and brackets; id suffix at a boundary or exact name) that returns candidates when several nodes tie, one-hop expansion, scopes (solution and project derived through project membership), cursors bound to the database content hash. *In-memory path* (`graph.py`): numpy CSR adjacency in both directions loaded lazily and rebuilt when the content hash changes; vectorised level-synchronous BFS with the trust filters applied during traversal, and shortest paths by two such searches (all shortest paths enumerated, capped). Depth 1 uses the SQL path, anything deeper the CSR graph; a test asserts the two agree. `trust.py`, `redact.py`, `sqlguard.py` (`read_sql`), `relsets.py` (which relationships each tool follows by default).
- `mcp/`: a minimal stdio JSON-RPC server (initialize, ping, tools, resources, prompts) and the catalogue of 17 read-only tools: `get_schema`, `graph_stats`, `list_scopes`, `search_nodes`, `get_node`, `resolve_name`, `callers_of`, `callees_of`, `dependencies_of`, `dependents_of`, `neighbors`, `trace_path`, `impact_of`, `table_usage`, `where_used_ibatis`, `explain_edge`, `read_sql`; resources `graph://schema` and `graph://id-rules`; prompts `impact_analysis` and `trace_request`. Started with `legacy-graph mcp (--config FILE | --out DIR) [--immutable]`.
- Agent baseline (`designs/agent-baseline.md`, `tests/baseline/`): 32 questions over a fixture graph built by the real adapters (project-build, tsql, xml, codegraph) and the link stage, scored without a language model. Result: 32 of 32 with cited evidence (SQL 11, .NET 9, iBATIS 5, cross-technology 4, trust 3). The first version used a hand-written iBATIS layer because Phase 5 was not merged yet; it was replaced by the real adapter's output when Phase 5 landed, with the same questions.

**Known limits.**

- `where_used_ibatis` and the iBATIS chains are tested on hand-built graphs (`tests/qgraph.py`) and on the real adapter's output (the baseline). iBATIS statements have no solution of their own (a solution is derived from the project that holds the node's file, and a map file is not a project item), so they group under "(no solution)" in `impact_of`. Measured on the baseline fixture: a statement written as `select * from dbo.X` is linked with a `MAPS_TO` of confidence 0.7 (regex), below the default threshold of 0.8, while its `READS` edge (0.8) shows; the answer then names the view through `READS` only unless `min_confidence` is lowered.
- `trace_request` (ASP page or service operation down to tables) is not built: the ASP inputs arrive with Phase 7 (service operations exist since Phase 5). `trace_path` and `table_usage` cover the same questions for the node kinds that exist.
- The T-SQL adapter records reads and writes at table level, so `impact_of` on a column finds only what names the column; the tool says so and names the parent table.
- Streamable HTTP transport (section 9.4) is not built; stdio is the default for local use. `mcp/mcp.json` generation was done in Phase 6b.
- Performance gates (section 10) were checked on a synthetic graph, not on real data (see the risk table); there are no timing assertions in CI.
- A name that matches several nodes is reported as ambiguous with up to 20 candidates; resolution reads at most 2,000 full-text hits for a name, so an extremely common short name can hide the exact match behind that cut (the answer would still be "ambiguous", never a wrong pick).

### Phase 6b: Viewer v1 (2 weeks, can overlap with Phase 7) - done (tag `phase-6b`)

- `serve` command over `query/`; Cytoscape.js Explorer, Lineage, Coverage and edge-inspector views (section 9.6); copy the bundle into `output.dir/viewer/`; generate `mcp/mcp.json`.
- **Exit:** a user opens the output directory, starts the viewer, and traces a table to its callers on the SQL/.NET/iBATIS data from earlier phases; schema-version mismatch is refused.

**Built (merged to main; tag `phase-6b`).**

- `legacy-graph serve (--config FILE | --out DIR) [--host] [--port] [--immutable] [--open] [-v]`: a standard-library HTTP server over the query library, bound to 127.0.0.1, GET and HEAD only, serving a JSON API and `<output.dir>/viewer/`. Endpoints, views, security and limits: `designs/viewer.md`. The build copies the frontend into `output.dir/viewer/` (theme generated from `schema/`) and writes `mcp/mcp.json`; the manifest lists both.
- `query/viewer.py`: `hierarchy` (repository, solution, project, file, symbol; database, object, column), `lineage` (transitive upstream or downstream with depth, side and the edges between the nodes shown), `viewer_meta`, `coverage_details`; trust filters, caps, cursors and redaction as for every other tool.
- Frontend: ES modules without a build step, one module per view (Explorer, Lineage, Coverage, Edge inspector), Cytoscape.js 3.34.4 with dagre (lineage), fcose (neighbourhoods) and expand-collapse (groups), all vendored with version, SPDX license, upstream, npm integrity and SHA-256 in `vendor/MANIFEST.json`; DOT and Mermaid export; the MCP trust filters as a filter bar.
- Security: text only (no `innerHTML`; a helper that accepts no `href`, `src`, `style` or `on*`), CSP without inline script or style, `nosniff`, `no-referrer`, Host and Origin checks, static files confined to `output.dir/viewer/`, request limits.

**Exit evidence.** On the baseline fixture graph built by the real adapters (project-build, tsql, xml, codegraph and the link stage), `tests/e2e/test_viewer_lineage.py` starts the server on an ephemeral port and calls the API as the Lineage view does (`meta`, `search_nodes`, `lineage`, `explain_edge`, `get_node`, `hierarchy`): `dbo.Orders` <- `usp_SaveOrder` (WRITES, tsql, parser) <- iBATIS `Orders.SaveOrder` (MAPS_TO) <- `OrderRepository.Save` (CALLS) <- `OrderService.Place` <- `OrderController.Post`, depths 1 to 5, every edge with a file and line that exist in the fixture repository and a snippet found on that line, and the same chain downstream from the controller. The SQL and iBATIS hops also run without codegraph. `tests/unit/test_viewer_server.py` proves the refusal of an incompatible `user_version` and of a foreign `application_id` (at start: message and non-zero exit, also from the real command; while serving: 503 with the reason, the page still served) and that a rebuilt database is picked up without a restart.

**Tests.** Python: `tests/unit/test_viewer_server.py` (API parity with the MCP tools for 14 tool calls, trust defaults and flags, caps and `truncated`, evidence on every edge, hierarchy, lineage, coverage, refusals; hostile node name and snippet; the traversal attempts, Host, Origin, methods, limits, idle timeout, busy server), `test_viewer_vendor.py` (manifest, hashes, licenses, allow-list, ELK, age, each with a mutation that must fail), `test_viewer_assets.py` (theme covers the schema, copy is idempotent and confined, `mcp.json`, `--require-version`, package data), `test_viewer_js.py` (runs `node --test tests/js/*.test.mjs`), `tests/e2e/test_viewer_lineage.py`.

**What was and was not seen.** Headless Chrome (installed on the development machine, not part of CI) rendered the Lineage view for `dbo.Orders` (table at the left, then procedure, iBATIS statement, .NET method and controller to the right, labels and arrows readable, though small at the default fit), the Explorer after expanding an iBATIS statement, the Coverage page and the edge inspector, and a hostile node name was loaded in the Explorer, Lineage and inspector views (dumped DOM: no element created from it, title unchanged). The first renders found three defects that no test had caught (a regular expression containing raw U+2028 characters that stopped the whole page, an attribute the helper refused, Cytoscape's inline style blocked by the policy) and one cosmetic one (a single node zoomed to fill the canvas); all were fixed and re-rendered. Not done: no click, double-click, drag, collapse or export was performed in a browser; no Firefox or Safari; no large graph was rendered, so layout time and legibility at thousands of nodes are unmeasured (the caps keep a view at 1,500 nodes at most).

**Known limits.**

- No browser test in CI (see the risk table). A zero-install static mode (sql.js) is still only an option.
- Local, single-user, no authentication or TLS; there is no per-query time limit on the SQL path (bounded by its caps).
- Lineage follows the default flow relationships (code and data flow); containment and project references are reachable only through `rels` in the API. Column lineage depends on the adapters' column edges.
- The hierarchy shows files that no project contains directly under their repository, and databases that no solution owns at the top level. An iBATIS statement has no solution (Phase 6 limit), so it is not grouped by one.
- The page polls `health` every 15 s to notice a rebuilt database; it does not refresh itself, it offers a reload.
- The 0.7-confidence `MAPS_TO` of a `select * from dbo.X` statement (Phase 6 limit) is hidden by the default threshold in the viewer too; lowering the threshold in the filter bar shows it.

### Phase 7: Classic ASP and VB6/COM (3-5 weeks) - done

- [done] `vb6-asp` adapter (built in, `{"builtin": "vb6-asp"}`, Python only, lexical, nothing executed; run after `project-build`, whose Project nodes it uses for `MEMBER_OF_PROJECT`). Layers: ASP splitter (`<% %>`, `<%= %>`, `<%@ %>`, `<script runat="server">`, `<object runat="server" progid>`, `#include file|virtual` found everywhere IIS finds it, HTML view with line numbers kept) -> VBScript/VB6 lexer (comments, `""` strings, ` _` continuations, `:` separators, labels) -> token-level reader (procedures, classes, locals, assignments, creation, receivers, ADO sinks, page references) -> scopes and resolution -> JSONL. The code blocks of a page are one program (a Sub may span blocks).
- [done] Emits `AspPage`, `AspInclude` (a file some page includes is an include, unless a redirect, transfer or form action also names it: then it is a page), `ScriptFile` (`.vbs`), `VbsClass` and `VbProcedure` (new labels), `Vb6Class`, `Vb6Module`, `ComComponent` (`com:<progid>`, system components flagged) and `CONTAINS`, `INCLUDES`, `INSTANTIATES`, `CALLS`, `IMPORTS` (`<script src>`), `IMPLEMENTS`, `EXPOSES`, `MEMBER_OF_PROJECT` edges. A `virtual` include is found by path suffix: one match is taken, several are narrowed to those whose root prefix is an ancestor of the including file, still several is `include_ambiguous`.
- [done] **ProgID mapping**: a VB6 class has a ProgID only if `VB_Creatable` and `VB_Exposed` are true and its project is an ActiveX DLL or EXE: `<project Name>.<class name>` (the VB6 rule, checked on VBCorLib: `designs/asp-vb6-accuracy.md`); the class `EXPOSES` the `com:` node. Public classes that are not creatable keep a `typename` (`Lib.Class`) for early-bound references.
- [done] **Linkers** (`linkers/com.py`, `linkers/adosql.py`, and `linkers/sqlobjects.py`, the SQL name resolution now shared with the iBATIS linker, which behaves as before): `com_instantiate` records resolve to `INSTANTIATES` page or procedure to the VB6 class by ProgID, case-insensitively (0.9; 0.8 for a versioned `A.B.1`), `progid_ambiguous` when several classes have it (two builds of one library), `progid_not_found` for unknown non-system ProgIDs; system ProgIDs (`ADODB`, `Scripting`, `MSXML`, Office, CDO, ...) are recognised and counted, not listed. `com_member_call` records (a method called on a variable typed by `Set x = CreateObject("A.B")`) resolve to `CALLS` to the public procedure of that class (0.8), or to the class when it has none (0.7). `adosql` turns the `sql_read`/`sql_write`/`sql_exec` records of VBScript and VB6 strings into `READS`/`WRITES`/`EXECUTES` (0.8 literal or CommandText, 0.7 text held in a variable; evidence `regex`).
- [done] **Page to handler**: calls between procedures of a page, its include chain, a VB6 project and its modules (name-based, per scope; a name that two scopes resolve differently is `call_ambiguous`); typed receivers (`Set db = New cls_database`, `Dim x As Foo`, `Set o = Server.CreateObject("A.B")`, declared function return types, predeclared and GlobalNameSpace VB6 classes) to the method, else the class; `New X` to the class; literal `Response.Redirect`/`Server.Transfer`/`<form action>` to the page they name; `<script src>` to the repository script.
- [done] **SQL in strings**: ADO `Execute`, `Open`, `CommandText`, with `adCmdStoredProc`/4, `&` concatenation of literals, `vbCrLf`, `Chr(n)`, variables assigned such text; the T-SQL scanner reads the text. Names built from variables are counted, not reported.
- [done] Statistics in `stats.json` and the coverage report: files by role, code blocks, include directives and what they resolved to, CreateObject literal and late-bound counts, procedures, classes, ProgIDs exposed, receivers typed and not, SQL sites and dynamic names, page references resolved and not, scopes.
- Schema, additive only (stays v1): labels `VbsClass`, `VbProcedure`; `CONTAINS` also from `AspPage`, `AspInclude`, `Vb6Module`, `VbsClass`, `ScriptFile`; `IMPORTS` also from `AspPage`, `AspInclude`; `INSTANTIATES` also to `VbsClass`; both new labels are code units.
- Known limits (details in `designs/asp-vb6-accuracy.md`): late-bound `CreateObject(x)` and `GetObject` are listed or counted, never followed (the narrow LLM pass of section 8.3 is not built); resolution is by name, flow-insensitive, and a variable assigned several different objects has no type (2,274 uses in QuickerSite, 10,728 in VBCorLib); no types through properties (`a.b.c`), no `Error.X`-style idioms beyond GlobalNameSpace members; one edge per pair of nodes, so two redirects to one page share the first evidence line; a class listed by two VB6 projects is two nodes (and its ProgID is ambiguous); VB6 forms and user controls, JScript pages and `Declare`d API functions are not read; `Implements` of interfaces from a type library the repository lacks cannot resolve.
- **Accuracy without an oracle** (`designs/asp-vb6-accuracy.md`, `tests/asp-vb6-eval`): whole-population audits clean (1,258 `INCLUDES`, 254 ProgID instantiations, 197 page references, 284 `EXPOSES`, procedure attribution of 38,437 claims); independent counts equal (1,266 include directives, 274 `CreateObject` literals, 102 classes, 1,272 and 13,199 procedure headers, 284 ProgIDs); seeded sample of 210 claims read in source, 210 correct (Wilson lower bound 0.982); 22 chains read end to end, 22 correct; synthetic chain lab 20 of 20 resolvable chains resolved, 22 of 22 non-resolvable refused. Recall lower bounds for typed-receiver calls 0.55 (QuickerSite) and 0.38 (VBCorLib).
- **Exit evidence:** QuickerSite (394 `.asp`, 4,255 code blocks): 1,797 nodes, 9,486 edges, 0 rejected records, about 2 s (4 s through the whole pipeline); VBCorLib: 23,542 nodes, 57,387 edges, 284 ProgIDs, 0 rejected, about 5 s. A page to COM to VB6 class to procedure to SQL chain resolves on the synthetic repository and on 20 of 20 resolvable generated chains. **Neither corpus holds such a chain**: the chain evidence is synthetic, and the real repository (2,940 `.asp`, 400 `.vbp`) has not been run. The proposed thresholds need the project owner's agreement.

### Phase 8: Web markup, generators, pipelines (2 weeks) - done

- [done] `web` adapter (`{"builtin": "web"}`, Python only, standard-library HTML tokenizer, nothing evaluated): `.aspx`/`.ascx`/`.master` (`<%@ Page|Control|Master %>` with `Inherits`, `CodeBehind`/`CodeFile`, `MasterPageFile`; `<%@ Register Src %>` user controls and `Register Namespace` custom controls; server-control event attributes; `<script runat="server">` blocks; attribute names matched case-insensitively), Razor `.cshtml` (`@model`, `@inherits`, `@using`, `Layout`, `Html.Partial`/`RenderPartial` by the MVC search order, `Html.Action`/`RenderAction`, the `Views/<Controller>` convention), `.htm`/`.html`/`.xhtml`/`.htc` (`<script src>`, `<link href>`, `<a href>`/`<form action>`/frames only when the target is a repository file, server-side includes) and `.css`/`.less`/`.scss` (`@import`, `@use`, `url()`, Sass partial and Less extension completion). Edges `IMPORTS` (script, style sheet, code-behind file, code-behind type), `INCLUDES` (master page, user control, partial view, layout, include), `CALLS` (link). A referenced `.js` file becomes a `ScriptFile` node. External URLs are counted by host, missing files, expressions and ambiguous names are listed in `unresolved` (`missing_file`, `unexpanded_variable`, `reference_ambiguous`). Root-relative paths (`~/x`, `/x`) start at the project directory of the page (project-build membership), else at a unique ancestor, else at a unique path suffix, with a confidence that says which (0.95, 0.85, 0.8, 0.6). Vendor files are not read.
- [done] `web` **linker** (`linkers/web.py`): `page_inherits` (page to `DotnetType` by full name; narrowed by the code-behind file, then by project; else `type_ambiguous`/`type_not_found`), `page_control` (a tag prefix may be registered for several namespaces), `page_handler` (`OnClick="Save_Click"` on the page's type and its base types), `view_model` (`@model` with the view's `@using` namespaces), `mvc_controller` (`Views/<Folder>` to `<Folder>Controller` in the same project, 0.7; never across projects), `mvc_action` (`Html.Action("A", "C")` to the method, or to the controller when the action is overloaded).
- [done] `generators` adapter (`{"builtin": "generators"}`): T4 (`.tt`, `.ttinclude`) and CodeSmith (`.cst`) as `Template` nodes with their directives (`include`, `Register Template`, `Assembly Src`, `Map`, `Property`, `output extension`); `INCLUDES` between templates; `GENERATES` from project metadata (`LastGenOutput` 0.95, `DependentUpon` 0.9, `config`), from CodeSmith project files (`.csp`, 0.95), from a literal output path in the template code (0.8) and by convention (same name and output extension, 0.6 or 0.7; CodeSmith only when the classifier calls the file generated); `Project GENERATES File` for custom tools (`ResXFileCodeGenerator`, `EntityModelCodeGenerator`). Templates are never run; paths built from variables are counted.
- [done] `pipeline` adapter (`{"builtin": "pipeline"}`): `.ps1`/`.psm1`/`.bat`/`.cmd` as `ScriptFile` nodes and CI YAML (GitHub Actions and actions, Azure Pipelines and templates, GitLab CI, AppVeyor, Travis, CircleCI, Bitbucket, Azure Developer CLI) as `Pipeline` nodes, read with PyYAML's `compose` (a safe loader that builds no object). Command lines are split and read by the tool they follow (`call`, `&`, `.`, `Import-Module`, `msbuild`, `dotnet`, `nuget`, `sqlcmd -i`, `Invoke-Sqlcmd -InputFile`, `xcopy`, `Copy-Item`, `Get-Content`, `Invoke-Pester`); edges `CALLS`, `IMPORTS`, `DEPENDS_ON` (solutions and projects as `Solution`/`Project` nodes when project-build made them), `CONFIGURED_BY`. `$PSScriptRoot`, `%~dp0`, `$(Build.SourcesDirectory)`, `$GITHUB_WORKSPACE` and `working-directory` are honoured; any other variable is `unexpanded_variable`. Values of `env`, `variables`, `secrets` and `with` and every word that looks like a secret are never stored (a planted password in a yml, ps1 and bat is tested to be absent from the output).
- [done] Classifier rule gaps found by measuring vendor noise on Orchard and Dnn.Platform (library directories, `jquery.*` directories, `*-min.js`, library banners at the top of a file, Gulp-generated files, the demo pages of vendored libraries); schema, additive: `INCLUDES` from and to `Template`, `DEPENDS_ON` from `Pipeline` and `ScriptFile`; ids for `ScriptFile`, `Template` and `Pipeline`.
- Known limits: expressions and variable-built paths are never followed (counted); `~/` resolution by unique suffix (0.6) is the weakest step; one `IMPORTS File to DotnetType` edge means "backed by", "uses as model" or "served by" (the snippet says which, edges carry no properties); Razor bundles and Orchard's resource manifest are counted, not followed; namespaces from `Views/Web.config` and `_ViewImports` are not read; a controller of the same name in another project is not linked; template output paths built from variables are not followed; pipelines follow literal paths only and do not follow a `cd`; UTF-16 files are skipped by the classifier as binary; classic ASP pages are the Phase 7 adapter's (a link from HTML to an `.asp` page is a `File` edge); the real repository was not run.
- **Exit evidence:** `designs/web-generators-pipelines-accuracy.md`. Web: 0 wrong of 391 audited edges, 89 of 89 sampled correct (Wilson lower bound 0.959), independent recall 100% on every count; web linker over the real codegraph: 0 wrong of 829 audited edges, 76 of 77 sampled correct (one wrong, its rule removed), Dnn.Platform 166 of 166 `Inherits`, 110 of 110 custom controls and 26 of 26 handlers linked. Generators: 0 wrong of 899, 72 of 72 sampled correct, 13 of 13 and 529 of 529 templates, 17 of 17 `LastGenOutput`. Pipelines: 0 wrong of 53, 53 of 53 correct after fixing 13 wrong in the first draw. **Vendor noise:** 66% of Dnn.Platform's web edges and 68% of Orchard's came from vendor files or vendored libraries' demo pages; with the new classifier rules and vendor files skipped, 0 edges are cited in vendor files (Dnn.Platform 1,105 to 375 edges, Orchard 50 to 16), the other eight corpora are unchanged but for 2 files.

### Phase 9: Cross-solution LLM linker (2-3 weeks) - stage 1 done (tag `phase-9`); Phase 9b (provider layer) built on `dev/phase-9b`; stage 2 not started, gated on owner decisions

- Interface summaries, unresolved-reference extraction, candidate generation, adjudicator, review queue.
- Hand-label a calibration set first; choose the threshold from measured precision.
- **Exit:** `LIKELY_*` edges loaded with provenance; precision/recall report; reviewers able to approve in bulk.
- **Stage 1 (done, no model):** everything that needs no model, in `src/legacy_graph/llmlink/` and the `legacy-graph llm` command group, documented in [designs/llm-linker.md](llm-linker.md): extraction of per-solution interface summaries and unresolved outbound references (also the narrow section 8.3 kinds: late-bound `CreateObject`, missing or variable includes, ambiguous names); candidate generation (exact, normalised, fuzzy, keyword; bounded; low-specificity names need corroboration; every reference without a candidate is logged); the adjudication interface with a fixed request and response schema, strict validation, a cache keyed by (prompt version, model, request), a deterministic mock, a record/replay cassette and an inert provider stub that refuses to run; the guardrails and loading of `LIKELY_*` edges through `add_edges` (no schema change); the review queue (`reports/review/`), bulk approve and reject, decisions stored in `llm/decisions.jsonl` and replayed on every build; calibration tooling (labelled-set format, precision and recall by threshold with Wilson intervals, candidate recall, a proposed threshold). Tested end to end on a two-repository fixture built by the real adapters, with a test that fails if any module imports a network library and one that makes every socket fail.
- **Phase 9b (built, draft PR; no real call made):** the LLM layer is provider-agnostic. One adjudicator over two wire protocols (Anthropic Messages, OpenAI-style chat completions) behind the unchanged `get_adjudicator`, with presets `claude`, `openai-compatible` and `anthropic-compatible` (the last two reached by `llm.base_url`; no vendor is named), standard-library `urllib` only, no SDK, no provider-specific feature (the prompt asks for JSON and `validate_response` is the only trust boundary). Model selection `auto` (default: a selector model chooses once from the provider's catalog, the choice is validated, recorded in `llm/model-choice.json` and replayed, never re-chosen by a build; `llm choose-model --refresh` chooses again) or `pinned` (a models file). Per-model calibration (`llm.threshold_model`, bucket `uncalibrated`). Safety: the live gate (`llm.live`, both caps, the key in the environment), a request allow-list, budget caps that stop a run cleanly and resume from the cache, retries with `Retry-After`, TLS on, `http://` only for loopback, the key never written anywhere, `llm/calls.jsonl` without bodies. About 175 new tests, all against a fake server on 127.0.0.1 (never a real endpoint), with mutation checks of the gate and the key guard. **Verified against official documentation:** the Anthropic model-list route. **No `copilot` provider (owner decision 2026-11-25):** GitHub's documentation states GitHub Models was fully retired on 2026-07-30, so the preset written first was removed with everything only it needed; GitHub Copilot is supported only as an MCP client of `legacy-graph mcp` (manual runs, `designs/agent-baseline.md`); a Copilot SDK adapter was considered and deliberately not built (the SDK is an agent runtime billed per premium request and needs a subscription; revisit only if scripted Copilot runs are needed).
- **Stage 2 (gated, not started):** the first real run and a calibration set labelled by a human. **No real call may be made before the project owner decides** the provider and model (selection mode, models file), whether source snippets may leave the machine and which fields, the redaction rules, the spending limit and call count, who labels the calibration set (per model), and how outputs are stored (the decision gate in `designs/llm-linker.md`, each with an explicit configuration key and a fail-closed default).
- **Evidence so far:** the 27 labels of the synthetic fixture were made by an AI assistant, the adjudicator is a mock, and the references were written to exercise the rules; the calibration report on it (30 references, 20 with candidates, candidate recall 17 of 18, 9 edges loaded at the placeholder threshold 0.9) demonstrates the tooling and is not evidence of model accuracy. The exit criterion on real data waits for stage 2.

### Phase 10: Hardening (ongoing) - stage 1 done (tag `phase-10`); MCP tool tuning and incremental indexing remain open

- Incremental indexing, scheduled rebuilds, coverage dashboards, MCP tool tuning from agent-evaluation results, documentation.
- **Stage 1 (done, nothing needed the real repository or a model):**
  - **Documentation** in `docs/` (README for the index): install (pip, codegraph through `tools/node`), the configuration file (every key, annotated example), `build` and the output folder, `serve`, `mcp` (registration, the 17 tools, the trust filters), the `llm` group (stage 1, clearly not calling a model), reading the coverage and unresolved reports, troubleshooting (every message the command line can print, with the fix), limits and known gaps (the honest residue of section 12), architecture. `tests/unit/test_docs.py` fails when a documented subcommand, flag, configuration key, MCP tool or message no longer exists, when something that exists is not documented, when the example files stop loading, and when a relative link in the README or `docs/` breaks.
  - **Scheduled rebuilds.** A build now builds the database and the reports in `work/stage/` and publishes them (database first, manifest last) only when complete and verified. This **reverses the Phase 1 decision** that a failed build removes the previous database (see the decision log): a failed build leaves the previous database, reports and manifest byte for byte untouched, and a running `serve` or `mcp` keeps answering from the previous database during a build and switches at the swap (tests: a viewer and an MCP engine across a real rebuild, a viewer polled continuously through one, four failure modes). `legacy-graph status` (new, read-only; exit code 2 when the output is missing or inconsistent) and the content hash in `manifest.json` tell a script whether a rebuild changed anything. Recipes under `docs/examples/`: cron (a shell script that is tested), Windows Task Scheduler and a GitHub Actions workflow (neither run), kept out of `.github/workflows` on purpose.
  - **Coverage.** The coverage report (`coverage.json` and `.md`) and the viewer's Coverage view now carry per-adapter and per-technology counts of nodes, edges and unresolved references by reason, and parse errors per adapter (an error has no node, so no technology), from one function (`query/breakdown.py`) so the two cannot disagree. Nothing else was added.
  - **Rebuild cost** measured on the open-source corpora on disk and the decision on open question 5 written up in [rebuild-performance.md](rebuild-performance.md): nightly full rebuilds for v1; two repeated pieces of work in the Python stages were removed (assemble 3 to 4 times faster, link 3 times; database content hash unchanged).
- **Open:**
  - **MCP tool tuning** needs a model in the loop and real questions (section 10: 30 to 50 from the real repository); the 32-question baseline scores the tools, not an agent choosing among them.
  - **Incremental indexing** is not justified by the measurements: codegraph is 75 to 79% of a build and is not incremental, the T-SQL cache already makes the byte-proportional part cheap, and an updater would have to reproduce a full rebuild exactly. Revisit when the first build on the real repository does not fit its window or its memory, or when someone needs the graph fresher than a day.
  - **The real repository has still never been run**; the numbers are a floor. No build lock exists (two builds on one output directory share `work/`; the recipes guard against it), and the Windows and GitHub Actions recipes have never been run.

### Indicative total

A usable SQL + .NET + iBATIS graph with MCP v1: roughly 8-12 weeks (dropping Neo4j/Docker simplifies the loader; the viewer, Phase 6b, adds about 2 weeks but overlaps with Phase 7). Full coverage including ASP/VB6, generators and cross-solution linking: roughly 4-6 months. Treat as order-of-magnitude figures to refine after Phase 0.

---

## 12. Risks and mitigations

Reviewed after Phase 4, and again after Phase 8 (2026-11-25); the rows Phase 10 touched are marked *(Phase 10)*. **Status:** *Resolved* = the risk has been addressed and tested; *Mitigated* = reduced and monitored, residue named; *Open* = not yet addressed or not yet measurable;
*Not started* = belongs to a later phase. "Evidence" cites tests, measurements or reports in this repository. Nothing below has been measured on the real repository.

| Risk | Planned mitigation | Status | Resolution and evidence |
|---|---|---|---|
| Schema is wrong and every adapter needs rework | Freeze v1 only after the Phase 1 fixture and a hand-built Phase 2/3 sample; version the schema. | Mitigated | Schema is still v1 after eight phases. Changes were additive only (a View may `READS`/`EXECUTES`, Phase 3; `JsFunction`, `JsClass`, `USES_TYPE`, Phase 4; iBATIS and service endpoints, Phase 5; two labels `VbsClass` and `VbProcedure` and a few endpoint rules, Phase 7; `INCLUDES` from and to `Template` and `DEPENDS_ON` from `Pipeline` and `ScriptFile`, Phase 8), each validated by the record validator with no adapter rework; schema is packaged YAML; `PRAGMA user_version` and `application_id` are checked on open. Residue: three phases were built in parallel and each extended the same endpoint lists, so the schema files are a merge hot spot (see the parallel-work risk below). |
| Identity resolution produces fragmented or merged nodes | Canonicalization in one shared library; golden tests; "unresolved" reports. | Mitigated | All ids are built in `ids.py` with tests. Defects found and fixed on real data: assembly names case-folded (Phase 2), database names with dots (Phase 2), method overloads (Phase 4: codegraph gives no signatures, so parameter types are read from the source, 99.3% readable). Partial classes merge into one node. Two adapters emitting the same `Database` node produce no property conflicts (asserted end to end). Residue: 376 of 35,016 methods needed a line-number suffix; cross-repository identity untested (one repository so far). |
| ASP/VBScript/VB6 quality limited by grammar | Treat as best-effort; mark confidence; route residual cases to the narrow LLM pass. | Mitigated, residue measured | Phase 7: no grammar was needed. A lexical reader (comments, strings, continuations, blocks) plus name-based resolution is audited on QuickerSite and VBCorLib (`designs/asp-vb6-accuracy.md`): 210 of 210 sampled claims correct (lower bound 0.982), every audited population clean, independent counts equal; every claim carries evidence class and confidence. Residue: late-bound `CreateObject`/`GetObject` (listed or counted, the LLM pass is not built), calls through untyped receivers (recall lower bound 0.55 and 0.38), the real repository unmeasured. The ANTLR VB6 grammar check was not run and is not needed for what the reader does. |
| codegraph call resolution is too coarse for .NET Framework projects | Phase 0 measurement; optional syntax-only Roslyn adapter. | Resolved for the default | Measured in Phase 4 on Dnn.Platform (`designs/codegraph-accuracy.md`): codegraph resolves by name with no type inference and no project awareness. After four evidence-based policies, 94 of 94 claimed reviewed edges are correct (lower bound 0.961) and recall on a read-through sample is 0.78 (0.58 to 0.90); every miss is missing type inference. The project-reference check removed 430 wrong cross-project edges (0 of 21 reviewed were right). Roslyn is not built; the report says when it would be worth building. The `MSBuildWorkspace` concern never arose: the project files are read by our own XML reader. Open: the real repository (190 .NET Framework projects). |
| LLM edges pollute the graph | `LIKELY_*` types, default-off in MCP, review queue, calibration. | Mitigated (guarded, default-off in the MCP; stage 1 built, no real model) | The schema enforces it: `llm` evidence is only valid on `LIKELY_*` relationships, which in turn require `llm`, a model and a prompt version; the validator rejects anything else (tests in Phase 1). Phase 6: every traversal tool ignores `LIKELY_*` edges and `llm` evidence unless `include_likely` is set, and an LLM edge is also below the default confidence (`tests/unit/test_query_library.py`); `explain_edge` shows model and prompt version. Phase 9 stage 1: loaded `LIKELY_*` edges stay hidden by default (a test loads edges into a real database and checks four traversal tools and an MCP call), only verdicts at or above a threshold become edges, both endpoints must exist, everything else goes to a review queue, and approvals and rejections are stored and replayed (`designs/llm-linker.md`). Its own risk, sending code to a model, is the last row. |
| Tool-surface bloat hurts agent accuracy | Keep tools ~18; evaluate with real questions; prune tools that are never chosen. | Mitigated (baseline run; no model-in-the-loop evaluation yet) | 17 tools (`trace_request` not built). The 32-question baseline passes with the right tool called for each question (`designs/agent-baseline.md`), but it scores the tools, not an agent choosing among them: tool-choice accuracy needs a model run, and the 30-50 real questions of section 10 need the real repository. |
| Vendor/generated code distorts retrieval | Classifier in the first pass; `include_vendor=false` default. | Mitigated | Classifier with per-file reasons (Phase 1); tested on a vendor-heavy code base (Dnn.Platform: 540 vendor files, rule gaps found and closed); every build writes a team review page (`classification-review-<repo>.md`). The codegraph adapter leaves vendor and minified JavaScript out (360 and 100 files on the corpus) and still found a vendored PDF library the rules missed. Phase 8 measured it on the web adapter: 66% of Dnn.Platform's web edges and 68% of Orchard's were cited in vendored files (library trees the rules did not know, and the demo pages of those libraries); after the new rules and with vendor files skipped none are (`designs/web-generators-pipelines-accuracy.md`); one known false positive (`dnn.combobox.js` in a `Selectize` directory). Open: the rules are unvalidated on the real repository; the team must review the page. |
| Scope creep across a long technology list | Strict phase order (section 11); lower-priority formats stay vendor/demo-labelled. | Mitigated | Every phase from 0 to 8 was tagged or is waiting only after tests, a pushed branch and six green CI jobs. From Phase 5 on, the project owner allowed work on branches ahead of the previous tag, and Phases 6, 7 and 8 were built in parallel; each had to pass its own gate, and merging and tagging stay in order. Deferred on purpose: the Roslyn adapter, column-level T-SQL lineage, cross-repository linking, the streamable-HTTP transport, the LLM linker (Phase 9: stage 1 built, no model call yet). The viewer and `mcp.json` (Phase 6b) are built. |
| Deep traversals too slow or memory-hungry on SQLite | Measured in Phase 0 on synthetic data: met with a large margin. Re-measure on real data; depth and row caps. | Open | Phase 0 (1M nodes, 5M edges, hub impact depth 3 in 0.34 s). The first realistic graphs are small: Dnn.Platform 50,457 nodes and 123,825 edges (39 MB), WideWorldImporters 1,699 nodes. The real repository's size is still unknown (open question 9); re-measure when it exists. Phase 6 measured the MCP query layer on a synthetic graph (see the Phase 6 results in the decision log): the in-memory path met the section 10 targets with margin at the sizes tried. |
| Copyleft dependency slips in (for example igraph is GPL) | Dependency license check in CI (Phase 1); the graph layer uses numpy (BSD). | Resolved (MPL-2.0 accepted 2026-11-25) | A test checks the whole runtime closure on every CI run. sqlfluff (MIT) pulls in two MPL-2.0 packages (file-level copyleft, installed unmodified from PyPI, never copied into the repository). On 2026-11-25 the project owner accepted them and sqlfluff became a core dependency; the license test names exactly those two packages and still fails on any other non-permissive one, `chardet>=7` is required because older chardet is LGPL, and `THIRD_PARTY_NOTICES.md` lists every dependency (a test fails when a new one has not been reviewed). sqlfluff also brings pytest (MIT) into a default install. Test corpora are license-gated and fail closed (the First Responder Kit was dropped: license not machine-readable). Phase 6: the query library adds numpy (BSD-3-Clause) only; scipy was not added (decision log). **Finding for the project owner:** numpy is BSD, but its binary wheels vendor the GCC runtime libraries: libgfortran (GPL-3.0 with the GCC Runtime Library Exception, which allows use under any terms) and libquadmath (LGPL-2.1-or-later, a shared library inside the wheel); numpy 2.2.x, which pip installs on Python 3.10, embeds those notices in its metadata, so the license test carries a named, bounded exception for numpy (`test_numpy_bundled_licenses_are_the_known_ones` fails on any other bundled license). scipy wheels do the same. This is the case for any Python numeric stack; the alternative is a pure-Python CSR graph (slower, no vectorised BFS). **Decision (project owner, 2026-11-25): numpy is accepted with the named exception.** Advice kept on record: have whoever owns licensing confirm that bundled runtime-library notices inside a wheel do not change the license of this project's own code. The MCP SDK was not added (decision log). A test fails if scipy, igraph, rustworkx, networkx or mcp enter the runtime closure. Pending: whether MPL-2.0 as an unmodified library may become core. |
| Database size and speed with text keys | Integer surrogate keys (measured 6.8 times smaller, section 6.3). | Resolved | Phase 0 measurement; implemented in Phase 1 (`nodes.key` holds the text id). Real sizes: 39 MB for 50,457 nodes and 123,825 edges, about 1 MB for WideWorldImporters. |
| Source snippets leak to readers of a different output repo | `include_snippets: false`; documented. | Mitigated | The option exists and the assembler drops snippets when it is off (tested). The codegraph adapter's snippets are the reference text and the evidence note, not source excerpts; the T-SQL adapter's are source lines (160 characters), so the option matters there. Open: the policy decision (open question 7). |
| Committed binary db bloats the target repo's history | Separate `db/`, `reports/`, `work/`; recommend LFS, `.zst` or release artifacts. | Mitigated | Output layout implemented and tested; the tool never commits anything; `work/` is deleted after a successful build; databases are small (above). The target repository's policy is open question 8. |
| Pure-Python T-SQL parsing is less complete than ScriptDOM | Layered approach; accuracy measured against an oracle. | Resolved on open source, open on the real repository | No oracle exists by decision, so accuracy is measured without one (`designs/tsql-accuracy.md`): closed-world resolution (828 of 829 sites on WideWorldImporters), an adjudicated gold set (precision 157/157, lower bound 0.976; recall 68/68, lower bound 0.947), invariance tests, held-out corpora that found four defects (fixed). Residue: about 1 false edge in 700; dynamic SQL built by concatenation is counted, not resolved; the real repository is unmeasured; gold labels were made by an AI and are unreviewed. |
| sqlfluff throughput (about 20 KB/s per core) makes full runs slow | Multiprocessing, content-hash cache, size cap; measure the real total SQL size. | Resolved on corpora, open on the real repository | The token scanner handles about 7 MB/s per core and runs on every file; sqlfluff is optional and capped at 200 KB per file; 10 MB of SQL takes 1.5 s without it and 18 s with it on 8 workers; a warm run takes 0.08 s (cache is 2.3% of the source). The real total SQL size (about 20,000 files) is still unknown. *(Phase 10)* Re-measured on the corpora with sqlfluff installed: 17.7 to 23.4 s cold (116 CPU s on 472 files) against 0.6 to 0.8 s warm; with the token scanner only (a default install) 1.8 s cold against 0.5 s warm. |
| Viewer and MCP drift from the db schema | `application_id`/`user_version` check on open; versions recorded in `manifest.json`; pinned package in `mcp.json`. | Resolved *(Phase 10: also across a real rebuild)* | The read-only open refuses an incompatible `user_version` and checks `application_id` (tested, also by the MCP: `tests/unit/test_query_library.py`); the manifest records schema and tool versions. `legacy-graph serve` refuses such a database at start (message, non-zero exit; `tests/unit/test_viewer_server.py`) and, if the file is replaced while it runs, answers 503 with the reason and the page shows it. The MCP and the viewer share one query library and the viewer's endpoints are the MCP tools themselves (a test compares the answers), so result shapes cannot drift. Phase 10 tested the same through a real `run_build` (not only a hand-built database): the viewer and an MCP engine keep answering from the previous database while a build runs and switch at the swap, a viewer polled continuously through a rebuild never saw an error or a mix, and `legacy-graph status` reads the manifest against the database. `mcp/mcp.json` pins the version through `--require-version` (the package is not published, so a requirement string in a package-manager command would resolve to nothing); the server refuses to start under another version (tested). |
| **New (Phase 2 to 4).** Reading untrusted repositories: a hostile repo shadowing Python modules, an XML bomb, a project file that tries to run code | Never evaluate or execute anything read. | Resolved (re-checked through Phase 8) | Adapters run as `python -I -m ...` (the repository cannot shadow a module, tested for the in-process and the multiprocessing paths); project and other XML is parsed with entity declarations refused and no external DTD ever fetched; MSBuild is never evaluated; codegraph and sqlfluff are given no repository configuration (`.sqlfluff` is not loaded, raw templater); the working directory of a spawned worker is the output directory. Phases 5 to 8 kept the rules: YAML is read with `compose` (no object is built), shell and PowerShell are read as text and never run, pipeline commands are never stored, and a quadratic regular expression on unclosed `<%@` (14 s for 3,000 of them) was found by a hostile-input test and made linear. The MCP `read_sql` tool accepts a single SELECT or WITH on a read-only connection with an authorizer, row and time limits (see the next-to-last row). |
| **New.** A third-party tool reaches the network or writes into the repository (codegraph: anonymous telemetry, update check, background daemon, `.codegraph/` inside the indexed directory) | Output only inside `output.dir`; nothing about the code leaves the machine. | Resolved | codegraph runs on a staging copy; telemetry, daemon, watcher and update check are switched off and `HOME` is a throw-away directory; a caller's `CODEGRAPH_DIR` is removed. Tested with a fake codegraph (environment, working directory) and with the real one (the repository and the corpus tree are byte-identical afterwards). Residue: the native binary itself is trusted (pinned version, lockfile integrity hashes, install scripts disabled, SHA-256 checks for downloads). |
| **New.** codegraph silently misses or mis-resolves code | Measure; report what it did not do. | Mitigated | Directories it skips by default (`Build/`, `dist/`, ...) lost 55 first-party files without a message: now re-included, and any file it still does not index is reported in `errors`. Name-based resolution across projects produced wrong edges: dropped by the project-reference check. Its JavaScript call attribution depended on the files' line endings (a Windows-only CI difference, reduced to a fixture): the staging copy is normalised. The version is pinned and recorded in `stats.json`; an incompatible database schema fails the adapter loudly instead of mapping nothing. |
| **New.** codegraph memory and time at the real repository's size | Measure. | Open *(Phase 10)* | 2.6 to 3.2 GB peak and 22 to 33 s at 5,000 files. Phase 10 re-measured the whole build on three .NET corpora (`designs/rebuild-performance.md`): peak 1.96 to 2.90 GB on 3,215 to 6,653 files, codegraph 19.7 to 23.6 s, 75 to 79% of a 26 to 30 s build, all of the memory (the build without it peaked at 109 MB), and **no faster warm than cold** (no cache). The real repository has a similar number of C# and VB files plus JavaScript, so the same order is expected, but a 2-core 6 GB machine will struggle: still unmeasured. |
| **New.** Platform-specific failures (the tool must run identically on Windows, macOS and Linux) | CI on Linux and Windows on every push and PR; macOS only by manual run, never automatic and not a condition for a phase tag (decided 2026-11-25). | Resolved so far | Caught by the six-job CI matrix and fixed with tests: git's lazy partial fetch fails silently on Windows (Phase 1); an open SQLite file cannot be deleted on Windows (Phase 2: now a clear message). Found by review and closed with tests: spawned worker processes inherit the working directory, so adapters change into their own output directory first (Phase 3). Installers are CI-tested on all three systems. Phases 5 to 8: two writers replacing the same cache file at once raise `PermissionError` on Windows only (found by a new regression test in CI; the store now treats an existing content-hash entry as success); the FTS5 index of the query library could not be opened under the read-only guard on the SQLite bundled with the macOS and Windows Python 3.10 builds only (the index is now connected before the guard is installed and search falls back to a substring scan with a note in the result); one Windows run saw the native codegraph binary crash with a libuv assertion in an unchanged Phase 4 test and pass on rerun (watch for it: a flaky native crash on the real repository would show as an adapter failure). *(Phase 10)* A build now replaces the database with `os.replace`, which Windows refuses while another process has the file open: it retries for a few seconds (the viewer and the MCP server hold it only for a request) and then fails with a message, leaving the old database in place; this is tested with a simulated `PermissionError` on Linux and macOS, **not on Windows**, and the PowerShell and GitHub Actions recipes have never been run. |
| **New.** Accuracy claims rest on one adjudicator and on corpora the tools were tuned on | Independent labels; held-out corpora; intervals, not point values. | Open | Five gold sets now exist (T-SQL, .NET, iBATIS, ASP/VB6, web/generators/pipelines); every label was made by an AI assistant and no human has reviewed any of them. Each corpus was used while the adapter was developed, so the figures are optimistic: held-out T-SQL corpora found four defects the tuning corpus never showed, and in Phases 5, 7 and 8 the first sample drawn found real defects in every adapter (for example 6 of 15 wrong in one ASP stratum, 13 of 59 wrong pipeline edges, 45 CodeSmith edges citing the wrong line). Some chain evidence is synthetic (12 of 22 ASP chains; the page-to-COM-to-class chain exists only in a fixture because neither corpus contains one). Pass thresholds are proposals. Needs: a human spot-check of the labels and a run on a sample of the real repository. |
| **New.** The real repository has not been run | First real run; classification review; adapter statistics. | Open *(Phase 10: a measurement script and the user guide are ready for it)* | Nothing in Phases 1 to 10 has touched it. `tests/corpora/measure_rebuild.py` times a cold and a warm build with peak memory: run it once on the real configuration and add the numbers to `designs/rebuild-performance.md`, which decides open question 5 for good. The build produces what the team needs to judge it: the classification review page, the coverage report with per-adapter statistics (parse and fallback rates, resolution, unresolved by kind), and the `unresolved` table. Suggested first run order: classification review, `project-build`, `tsql`, `xml`, `codegraph`, `vb6-asp`, `web`, `generators`, `pipeline`, then the MCP baseline questions. Counts the corpora cannot give: how many ProgIDs collide, how many iBATIS ids are built at run time, how many SQL names need a database hint. |
| **New.** Links the adapters cannot make alone (a .NET string naming an iBATIS statement, an iBATIS statement naming a procedure, a service operation, a ProgID naming a VB6 class, a page naming its code-behind; cross-repository references) | Deterministic linkers (section 8) and, later, an LLM linker. | Resolved for the single-repository cases, open for the rest | The link stage and five linkers exist: `ibatis` and `services` (Phase 5), `com` and `adosql` (Phase 7), `web` (Phase 8); accuracy in `designs/ibatis-accuracy.md`, `designs/asp-vb6-accuracy.md` and `designs/web-generators-pipelines-accuracy.md`. Ambiguity is listed, never picked. Still open: calls through constants or concatenated ids, late-bound `CreateObject`, cross-repository references (no linker), and the LLM linker (Phase 9: stage 1 builds the candidates, the review queue and the loading without a model; real calls are stage 2). |
| **New (Phase 5).** Secrets in configuration files reach the graph, the reports or a committed database | Redact at the source; test that nothing leaks. | Resolved | The xml adapter never stores a raw connection string (only server, database, provider, integrated-security flag) and replaces secret-like appSettings values by `[redacted]`; values from properties files are used in memory only to find a database name. Tests assert that no password from the SqlBatis corpus (connection strings with `Password=`, a properties file holding it) appears in any adapter output file (`tests/unit/test_xml_adapter.py`, `tests/corpora/test_xml_corpora.py`). Residue: a secret stored under a harmless key with a harmless-looking value is not detected. |
| **New (Phase 7).** A ProgID names more than one VB6 class, or none | Match case-insensitively by the VB6 rule `<project Name>.<class>`; unique or listed. | Open, documented | VBCorLib has two projects with the same Name and classes (two builds), so each of its 284 ProgIDs is `progid_ambiguous` and nothing is picked (tested). Third-party components (`Persits.*`, `aspZip.*`) are `progid_not_found`; system ones are recognised and counted. The real repository's 400 `.vbp` will show how many collide. |
| **New (Phase 7).** Name-based resolution of VBScript/VB6 calls and receivers is flow-insensitive and cannot see through properties or untyped variables | Per-scope resolution that must agree across scopes; ambiguity listed; receivers typed only when every assignment agrees. | Mitigated | 210 of 210 sampled claims correct, including a stratum aimed at the weak spot (names also declared as variables elsewhere): 25 of 25. Two guesses found by the audit were removed (a redirect taken from a variable's last assignment; a variable's last SQL text). Recall for typed-receiver calls is only bounded from below (0.55 QuickerSite, 0.38 VBCorLib). |
| **New (Phase 5).** iBATIS provider variants (one map per database) collapse into one statement, so a statement shows the union of the objects its variants touch | Report it; keep the edges honest. | Open, documented | Measured on SqlBatis: 4 of 19 caller-to-procedure chains run through a test for another provider (Oracle test reaches the MSSQL procedure of the same statement id). The edges are right for "may use" questions and wrong for "does use in provider X"; a per-variant statement node is a schema change that waits for the real repository to show whether it matters. |
| **New (Phase 8).** Pipeline and script files hold tokens, passwords and connection strings that must not reach the graph, the reports or a committed database | Store file names only; test it. | Resolved | YAML is read with `compose` (no object is built), command lines are never stored (the snippet is `<tool> <file name>`), words that look like secrets are dropped, error messages carry the error type and line only. Tests plant a password in a yml, a ps1 and a bat (unit and end to end) and read every output file and the database; the dbatools workflows (full of `${{ secrets.X }}`) leave no `secrets.` or `token:` in any output. |
| **New (Phase 8).** Web, template and script references are built at run time (`<%= x %>`, `@Model.Path`, `Join-Path $root $name`, `$(Var)`) and cannot be resolved without running the code | Count and list them, never guess. | Mitigated, documented | Each one is an `unresolved` row (`unexpanded_variable`) and a statistic; a lone string literal handed to a path helper is read as the literal. Measured on Dnn.Platform: 226 expressions in attributes, listed. Razor bundles and Orchard resource manifests (391) are counted, not followed. The real repository's share is unknown. |
| **New (Phase 8).** One edge type carries several meanings (`IMPORTS File to DotnetType`: backed by, model, served by) because edges have no properties | Say it in the snippet; keep the confidence honest. | Open, documented | Controller convention 0.7 (never across projects), `@model` 0.85 to 0.9, `Inherits` 0.9 to 0.95. A per-meaning relationship or an edge property is a schema change that waits for the real repository and the MCP tools (Phase 6) to show whether consumers need it. |
| **New (Phase 6 to 8).** The GitHub Actions allowance runs out and CI stops starting (private repository, macOS minutes count ten times, Windows twice) | Budget; fewer redundant runs. | Mitigated | On 2026-11-25 about 21 runs of the six-job matrix used roughly 2,000 billed minutes (macOS alone about 1,160), the Free-plan allowance; every job then failed in 3 seconds with a billing message, which looked like a test failure until the annotation was read. The project owner set a budget and CI resumed. Decided 2026-11-25: macOS is no longer run automatically; it is a manual run only (`gh workflow run CI -f platforms=macos`), so every push and PR costs four jobs and none of them macOS; superseded runs on the same branch are cancelled (`concurrency`). Three parallel phases triple the number of runs. Estimated cost is under one dollar per full run. |
| **New (Phase 6 to 8).** Phases built in parallel on separate branches merge into a combined state nobody has tested, and the conflicts sit in shared registration points | Each phase owns its package; shared files are edited minimally; test the combined tree before merging. | Mitigated | Phases 7 and 8 conflicted in seven files when combined (the adapter table, the linker list, the schema endpoint lists, the shared XML builder, the README, the design doc, the test path list) and defined the same id builder twice. A first check that counted conflicts from the merge output was wrong and reported none; the combined tree was then built and tested by hand. Rule since: merge in order, rebase each branch on main, run the whole suite on the combined tree before the next merge, and keep a CI run on main after every merge. |
| **New (Phase 8).** The classifier treated a file with a NUL byte in its first 4 KB as binary, so UTF-16 text files got no node | Detect UTF-16 and UTF-32 before the binary test; count what is skipped. | Resolved | Found by the Phase 8 review: UTF-16 `.asp`, `.aspx`, `.bat`, `.ps1`, `.cls` and `.sql` files were counted in `binary_skipped` and invisible to every adapter. Fixed after Phase 8: a byte-order mark decides; without one, a file whose NULs all sit at one parity and that decodes to printable text is UTF-16 (`adapters/textfile.py`, shared by the classifier and the adapters' `decode`); the header markers of such files are searched in their UTF-8 form. Real binaries (NULs at both parities, control characters) are still skipped (tests, unit and end to end through the tsql and vb6-asp adapters; they fail without the fix). Residue: UTF-32 is read, not tuned; the codegraph adapter hands files to codegraph as they are, so UTF-16 `.cs`, `.vb` and `.js` files are indexed only if codegraph reads them (not measured); check `binary_skipped` on the real repository anyway. |
| **New (Phase 6).** The MCP server gives an agent read access to the whole graph, including a raw SQL tool, and could leak a secret or be made to run for ever | Read-only access, single statement, limits, redaction. | Mitigated | `read_sql` takes one SELECT or WITH on a read-only connection with a SQLite authorizer, a row limit and a time limit; every string in every result is scrubbed for credentials and connection strings as a second lock after the adapters' own redaction; the server never writes and never serves outside the output directory; a test keeps the MCP SDK out of the runtime dependencies. Residue: the guard rests on the authorizer of the SQLite build in use (one build behaved differently, see the platform row); results include source file names and lines, which may matter to whoever receives a database (open question 7). |
| **New (Phase 6b).** The viewer shows text from an untrusted repository (names, paths, snippets) in a browser: script injection through a node named `<img onerror=...>` | Render as text only; strict CSP. | Mitigated | Every string is placed with `textContent` or a text node by a helper that refuses `href`, `src`, `style` and `on*` attributes; a test scans the frontend source for `innerHTML` and the other sinks and the page for inline script or style; API JSON escapes `<`, `>` and `&`; the CSP allows scripts, styles and fetches from the page's own origin only. Rendered by hand in headless Chrome with a hostile node name: no element was created and the page title did not change. Residue: the guard is a source scan plus a helper, not a proof; a later change that used a forbidden sink would fail the scan, one that used a new unsafe sink would not. |
| **New (Phase 6b).** A local server that reads source structure can be reached by other web pages (DNS rebinding, cross-site requests) or by the network | Bind to loopback, check Host and Origin, GET only. | Mitigated | `127.0.0.1` by default (a warning for any other `--host`); a foreign `Host` is 403, so is a foreign `Origin` or `Sec-Fetch-Site: cross-site`; no CORS headers; GET and HEAD only; static files only from `output.dir/viewer/` with traversal, dot files, symlinks out and unknown types refused (all tested); request, parameter and concurrency limits. Residue: no authentication and no TLS (a single-user local tool; do not bind it to a shared network); no per-query time limit on the SQL path (bounded by its caps). |
| **New (Phase 6b).** Vendored third-party JavaScript: a restrictive license slips in (ELK is EPL-2.0), a file is swapped, or a release is brand new | Manifest with hash and SPDX license, allow-list, minimum age, tests. | Resolved | `viewer/web/vendor/MANIFEST.json` records version, license, upstream, npm tarball and integrity and SHA-256 for every file; a test fails when a vendored file is unlisted, missing or changed, when a license is outside MIT, BSD-2/3, Apache-2.0 and ISC (or a license text names GPL, LGPL, AGPL, EPL or MPL), when ELK is present, or when a release is under two weeks old. `.gitattributes` keeps the files byte for byte on Windows. dagre's bundle contains lodash and graphlib (MIT; their licenses are shipped). Residue: a supply-chain compromise of an npm release before it was vendored would not be seen (the npm integrity is recorded, not compared with a second source). |
| **New (Phase 6b).** The interactive behaviour of the page is not covered by CI (no browser) | Pure logic in modules tested with `node --test`; a manual browser pass. | Open, documented | Graph shaping, filters, DOT and Mermaid export and escaping, the API client and the sink scan have tests (Python and `node --test`); the layouts, clicks, double-click expansion and collapse are not tested automatically. The pages were rendered in headless Chrome by hand and the Lineage, Coverage, Explorer and inspector screenshots were looked at (see the Phase 6b section); nothing was clicked interactively. |
| **New (Phase 9, updated 9b).** The LLM linker sends source snippets to an external model | Decide provider, data policy and budget before any real call; develop against a mock; redact; log what is sent; a live gate. | Stage 1 and 9b delivered the locks; the decisions remain | **Delivered:** no real model, key or SDK exists in the repository; the default is inert (`provider` `none`); a real call needs a real provider, `llm.live` true, both spending caps and the key in the environment (`providers.check_live_gate`, run before a session exists; tests count connections on a fake server: zero; mutation checks remove each guard and the tests fail); exactly one module imports a network library (`transport.py`, standard library) and a syntax-tree test enforces it; every provider test runs against a fake server on 127.0.0.1; the request is exactly the stage-1 schema (names, paths, lines, reasons; a snippet only when both `output.include_snippets` and `llm.include_snippets` are true, bounded and redacted) and an allow-list refuses any other field before a send; the model-choice call carries counts and catalog entries only (a test searches every byte for planted identifiers); the key is read from the environment, scrubbed from error text, and a test searches the whole output directory and stderr for a planted key; TLS verification cannot be disabled; `http://` is refused except for loopback; no redirect is followed; the client sends only `User-Agent: legacy-graph`; `llm/calls.jsonl` has no bodies. **Remains (project owner):** the provider and contract, whether snippets or paths may leave the machine and which fields, redaction beyond the existing rules (host and customer names, comments), a spending limit and call count, who labels the calibration set, how responses (`llm/cache/`, cassettes) are stored and who can read `output.dir`. Edges stay `LIKELY_*` and off by default in the MCP. |
| **New (9b).** Model drift: a pinned model id changes behaviour, is deprecated or retired, or the provider itself goes away (GitHub Models was retired 2026-07-30) | The model id is pinned (models file) and recorded on every edge and in every cache key; calibration is per model; a changed model is a new cache key and an `uncalibrated` bucket; the Anthropic listing exposes `lifecycle` and `retires_at`. | Open (nothing measured on a real model) | A retired or renamed id fails with a clear error (404 stops the run, the cache keeps finished work); `llm.threshold_model` stops a threshold calibrated for one model from accepting another model's picks (`tests/unit/test_llmlink_per_model.py`); no provider preset depends on a service that has been retired (the GitHub Models preset was removed). Not done: no scheduled check of the catalog against the pinned ids, and no re-calibration trigger; a provider that silently updates a model behind a stable id cannot be detected by this layer (a periodic re-run of `llm calibrate` on the labelled set is the remedy and is a process decision). |
| **New (9b).** Auto model selection is non-deterministic, and a calibration is valid for one model only | Record and replay the choice; validate it against the catalog; pinned fallback; one calibration per model; `threshold_model`. | Mitigated (tested on a fake server) | `llm.model_selection` defaults to `auto`: a selector model (named in the models file) picks the model once from the provider's catalog; the id must be in the catalog, otherwise it is rejected and the pinned task model is used or the run fails closed; the choice, the reason, the selector, the catalog hash and the prompt version are stored in `llm/model-choice.json` and replayed on every later run (no call is made; a build never re-chooses; only `llm choose-model --refresh` does). `llm calibrate` records the model, refuses mixed models and says which model each number belongs to; `llm.threshold_model` keeps a threshold from being applied to another model's picks. Residue: the selector's preference can change after a catalog change, and the owner must review the record before calibrating; the selector's judgement of model quality is untested on a real model (it sees ids and published metadata only). |
| **New (Phase 10).** A scheduled rebuild leaves the people and agents using the graph with none, a broken or a mixed one (the old build removed the database first, so a failed night meant no graph) | Build elsewhere, verify, then swap; a failed build changes nothing; a script can tell whether anything changed. | Resolved on Linux and macOS, not run on Windows | Built under `work/stage/`, published database first and manifest last; tests in `tests/e2e/test_scheduled_rebuild.py`: a rebuild with a viewer and an MCP engine running (mid-build requests see the old graph; a poller sees only 200 and only the old or the new hash), four failure modes (adapter, load, verification, report writing) leave database, reports and manifest byte for byte unchanged, the first failed build leaves no database, the content hash is stable across rebuilds and changes with a source change, and `status` exits 2 for six kinds of damage. Residue: after a failed night the graph is yesterday's (the build's exit code and `status`'s `built_at` say so); `reports/` is missing for an instant during the swap; the Windows retry is simulated only. |
| **New (Phase 10).** Two builds (or a build and `llm apply`) run at once on one output directory and trample `work/` | Do not run them at once; guard in the scheduler. | Open, documented | The tool takes no lock. The cron script uses a lock directory, the PowerShell script a mutex, Task Scheduler "do not start a new instance" and the GitHub Actions example a `concurrency` group. Nothing has shown the need for a lock file yet; it would be the first thing to add. |

---

## 13. Open questions

1. Is there an existing list of the 26 solutions with owners, deployment units and databases (useful for cross-solution corroboration)?
2. Which LLM and hosting constraints apply (data residency, cost cap) for the linker?
3. MCP deployment: local-per-developer is the default (pinned package plus a local copy of the db). Is a shared read-only deployment also needed, and who hosts it?
4. Are there runtime artefacts (IIS configs, SQL Agent jobs, deployment manifests) that should become graph inputs?
5. Is incremental indexing needed in v1, or are nightly full rebuilds acceptable? *(Answered for v1 in Phase 10: nightly full rebuilds; [rebuild-performance.md](rebuild-performance.md) has the evidence and the conditions for revisiting it. Not measured on the real repository.)*
6. Who reviews the LLM review queue, and with what turnaround?
7. May edge snippets (source code excerpts) be stored in an output directory that lives in a different repository from the source? If not, set `include_snippets: false` by default.
8. How will the target repo own the db: committed directly, Git LFS, compressed, or release artifact?
9. What are the real node and edge counts? Needed to set the storage-spike scale and performance targets.

---

## 14. Decision log (v2)

| Decision | Choice | Notes |
|---|---|---|
| Graph store | SQLite, single file | Easy to transfer; no server. Neo4j dropped; an optional export stays possible via the JSONL contract. |
| Deep traversals | In-memory numpy CSR graph built from SQLite (an accelerator; the SQL path is the fallback) | Phase 0 spike: igraph rejected (GPL), rustworkx rejected (5 to 15 times slower, needs a reversed copy). Phase 6: scipy dropped (see Shortest paths). |
| Database keys | Integer surrogate keys; canonical text ID in `nodes.key` | Phase 0 spike: text keys made the database 6.8 times larger. |
| Large SQL files | Files above a size cap (default 200 KB) are analysed by the token scanner only | Real corpus: 17 files hold 82% of the bytes (seed data). |
| T-SQL analysis | The token scanner on every file, optionally confirmed by sqlfluff; per-edge evidence class | Phase 3: measured on a gold set instead of an oracle (see `designs/tsql-accuracy.md`). |
| Evidence classes | `parser, codegraph, regex, llm, config` plus `structural` | Phase 1: containment facts (Repository CONTAINS File) are neither parsed nor inferred. |
| `file` fields in JSONL | Repository-qualified (`<repo>/<path>`) | Phase 1: matches file IDs and lets cross-repository linkers cite evidence unambiguously. |
| Schema files | YAML packaged inside `legacy_graph/schema/` | Phase 1: ships with the package so the MCP and viewer read the same schema; the only runtime dependency is PyYAML. |
| Adapters | Subprocesses listed in the config with placeholders (`{repo_path}`, `{out_dir}`, ...); non-zero exit fails the build; per-file failures go to `errors.jsonl` | Phase 1, section 7 contract. |
| Failed build | **Superseded in Phase 10.** Phase 1: removed the previous `db/` first, so a consumer could never mistake an old graph for the current build. Now: the previous database, reports and manifest are untouched until a complete, verified build replaces them (next rows). | The reason for the change: a nightly rebuild must not leave the viewer and the agents without a graph for the length of the build (an adapter run is minutes to hours) or after a failure. The cost: after a failed night the graph is yesterday's; `manifest.json` and `legacy-graph status` say when it was built, and the build's exit code is the alert. `work/cache` is kept. |
| CI | GitHub Actions: Linux and Windows x Python 3.10 and 3.12 on push and PR; macOS x 3.10 and 3.12 by manual run | Phase 1: enforces platform independence and the "all tests pass before the next phase" rule. |
| Installers | `install.sh`, `install.ps1` (bootstrap Python, Node, Java with the system package manager after confirmation) and `install.py` (venv, dependencies, pinned optional tools from `tools.lock.json`) | codegraph via `npm ci --ignore-scripts` with a lockfile; ANTLR jar checked against a pinned SHA-256; nothing downloaded is executed during installation. Enables the Phase 0 codegraph and ANTLR checks. Phase 3: the default install is production-only (`pyproject.toml` dependencies); `--dev` adds `requirements-dev.txt`, which holds test and benchmark tools and is never part of a production install, so dependency licenses of the dev tools (for example sqlfluff's MPL-2.0 packages) do not affect production. |
| MCP implementation | A minimal stdio JSON-RPC server written in this repository (about 200 lines), not the official Python SDK | Phase 6. The SDK (`mcp`, MIT) is permissive, but it pulls about 30 packages (pydantic, starlette, uvicorn, cryptography, httpx, pywin32 on Windows) into a read-only stdio tool and its API changed across majors; the subset needed (initialize, ping, tools, resources, prompts) is small and fully tested, including a real subprocess over pipes. A test keeps `mcp` out of the runtime closure; switching later is a one-file change (`mcp/server.py`). Protocol versions 2025-06-18, 2025-03-26 and 2024-11-05 are accepted. |
| Shortest paths | numpy level-synchronous BFS (from both ends), not scipy | Phase 6. The graph is unweighted, so scipy's `csgraph` bought nothing; leaving scipy out removes a package (about 35 MB) whose wheels vendor GCC runtime libraries and whose metadata embeds their notices. Revises the Phase 0 wording "shortest path uses scipy.sparse.csgraph". |
| numpy as a runtime dependency | Accepted with a named, bounded exception in the license test | Project owner, 2026-11-25. numpy is BSD-3-Clause; its binary wheels vendor GCC runtime libraries (libgfortran under GPL-3.0 with the GCC Runtime Library Exception, libquadmath under LGPL-2.1+), and numpy 2.2.x embeds their notices in its metadata. The alternative, a pure-Python CSR graph, was offered and not chosen. Advice recorded: have whoever owns licensing confirm the reading. |
| Risk register | Reviewed after Phase 8 | Duplicate rows from merging three parallel phases removed, statuses brought up to date, six rows added (CI allowance, parallel merges, UTF-16 files, MCP read access, LLM data egress, plus the Phase 8 rows already in). |
| Trust filters | `min_confidence` 0.8; `evidence_classes` default all but `llm`; `include_vendor` false hides origin `vendor` only (generated and demo code stay, because generated data-access code is part of real call chains); `origins` lists allowed origins explicitly; `include_likely` false hides `LIKELY_*` and `llm` | Phase 6. A node the caller names is always usable as a start, with a note when its origin is excluded; the filters apply to everything reached. Every result states the filters applied. |
| Database access in the MCP | Open `mode=ro` per call and close it; the CSR graph is the only state kept, validated by the content hash on each call | Phase 6. A long-running server never blocks a rebuild (an open file cannot be replaced on Windows); a rebuilt database is picked up without restarting. |
| Name resolution | Tiers: canonical id; id ignoring case and brackets; id suffix at a `.`/`:`/`/` boundary (method signature ignored) or exact name. The best non-empty tier wins; a tie is ambiguity | Phase 6. Never a silent pick: candidates are returned (`status: ambiguous`) by every tool. `not_found` and `ambiguous` are answers (`isError` false); only bad arguments are tool errors. |
| Default relationship sets | callers/callees: `CALLS, EXECUTES, INSTANTIATES`; dependencies: project, assembly, `DEPENDS_ON`, `CONSUMES`, `IMPORTS`, framework; `impact_of` and `trace_path`: code and data flow (calls, reads, writes, maps, foreign keys, type use, inheritance), never structure; `table_usage`: `READS, WRITES` plus iBATIS `MAPS_TO`, chains upward over `CALLS, EXECUTES, MAPS_TO` and `READS` of views | Phase 6. Following containment or project membership would make everything in a solution "affected" by any change. Every tool takes `rels` to override and reports `rels_used`. `impact_of` also starts from the members of a table, view or type (columns, methods), reported as `members`. |
| Result envelope | `status`, `nodes`, `edges`, `truncated`, `next_cursor`, `query_notes`, `filters` plus tool fields; edges carry `edge_id`, file, line, snippet, producer, evidence class, confidence (model and prompt version for LLM edges) | Phase 6. `next_cursor` encodes an offset and the database content hash; a cursor from another build is refused. Hard caps: depth 12, 20,000 traversal nodes, 500 per page. An empty result carries a note saying it is not proof of absence. |
| Chains in `table_usage` | A chain runs from a root (a node with no known caller under the filters) down to the accessor; a root is reported as a root, never as an "entry point" | Phase 6. The graph cannot know whether code outside it calls the root. |
| Secrets in output | Every string in every result is redacted (connection-string runs, `password=`-style pairs, URL credentials, bearer tokens, AWS keys, PEM private keys) | Phase 6. Second lock: adapters should never store them, snippets are lines of somebody's code. The patterns do not touch ordinary code (tested). |
| `read_sql` | One SELECT or WITH; read-only connection, authorizer (SELECT, reads, functions except `load_extension`/`readfile`/`writefile`, recursive CTEs), 200 rows by default (2,000 max), 5 s time limit (30 s max) by progress handler | Phase 6, design 9.3. |
| Agent baseline | 32 questions, scored by asserting expected cited facts, over a fixture graph from the real adapters and the link stage | Phase 6. No model in the loop; every expected edge must carry a citation whose line exists in the fixture and holds the snippet. |
| Query performance (Phase 6 measurement) | Synthetic graph, 200,000 nodes and 753,714 edges (skewed targets, one hub), 68 MB database, one development laptop | CSR load plus first traversal 0.74 s. `search_nodes` 0.4 ms; one-hop callers 0.3 ms (ordinary node) and 51 ms (the hub, capped at 5,000 edges); `impact_of` depth 3 and 5 on an ordinary node under 1 ms and on the hub 107 ms; `trace_path` 8 ms. Inside the section 10 targets with a wide margin, at one fifth of the 1M-node scale; not measured on real data and not asserted in CI (the correctness of both paths is). |
| Component placement | Option C: db and static viewer in the output; MCP as a pinned package with a config snippet in the output | Section 4.2. |
| Viewer library | Cytoscape.js (vendored, ES modules, no build) | Section 9.6. |
| Viewer server | Standard-library `ThreadingHTTPServer`, GET and HEAD only, bound to 127.0.0.1; JSON API = the MCP tools (minus `read_sql`) plus `hierarchy`, `lineage`, `meta`, `health`, `coverage` | Phase 6b. No new runtime dependency; a test compares every endpoint with the MCP tool's answer. `read_sql` has no use in a page and a SQL string has no place in a URL. |
| Viewer queries in the query library | `query/viewer.py` (`hierarchy`, `lineage`, `viewer_meta`, `coverage_details`) behind `QueryEngine`, same session, trust filters and redaction | Phase 6b. The page never reads the database itself; lineage also returns the edges between the nodes shown (a method calling two statements shows both calls), capped at 400 nodes. |
| Lineage direction and layout | `in` = what reaches the node (backwards over the flow relationships of `impact_of`), `out` = what it reaches, `both`; drawn with dagre, arrows in their stored direction, start node at the left for `in` and `out` | Phase 6b. The picture reads table, procedure, iBATIS statement, .NET method, controller from left to right without reversing any edge. |
| Viewer layout library | dagre 0.8.5 with cytoscape-dagre 2.5.0, not ELK | Phase 6b. ELK is EPL-2.0 (not permissive); dagre and everything vendored is MIT. Cytoscape 3.34.4, fcose 2.2.0, expand-collapse 4.1.1. Versions at least two weeks old, from the official npm tarballs. |
| Frontend files | `.mjs` ES modules, vendored libraries as classic scripts, no build step; the pure logic has no DOM dependency | Phase 6b. `.mjs` is unambiguous for Node (`node --test`) and for the server's MIME table; no `package.json` is needed. |
| Viewer security headers | CSP `default-src 'none'; script-src 'self'; style-src 'self'; ...`, no inline script or style; Cytoscape's inline `<style>` is replaced by the same rule in `style.css` | Phase 6b. Found by rendering the page: Cytoscape adds an inline style element unless an element with its id exists, and the policy blocked it; loosening the CSP was the wrong answer. |
| Theme | `theme.json` generated from `schema/` when the bundle is installed; technology by id prefix, edge category by relationship name; a fallback style for anything unknown | Phase 6b. A test requires a technology and a category for every current label and relationship. |
| `mcp/mcp.json` | Standard `mcpServers` shape, `legacy-graph mcp --out <abs dir> --require-version <version>`; written at build | Phase 6b. The pin is enforced by the server, since the package is not published. |
| Viewer copies | Build and `serve` copy the bundle into `output.dir/viewer/` only when a file changed, only into a directory with the marker, removing files of an older bundle | Phase 6b. A running server keeps working across a rebuild (Windows cannot replace a file another process holds open). |
| LLM linker, stage 1 (Phase 9) | Everything that needs no model is built; the adjudicator is an interface with a mock, a cassette (record/replay) and an inert provider stub; no network library, SDK or key anywhere (tested) | `designs/llm-linker.md`. The real provider, snippet policy, redaction, budget and calibration labeller are the project owner's decisions (the stage 2 decision gate). |
| Provider-agnostic LLM layer (Phase 9b) | Two wire protocols (`anthropic`, `openai`) behind the existing adjudicator interface; presets `claude`, `openai-compatible`, `anthropic-compatible`; standard-library HTTP only; no provider-specific feature; the strict response validator is the only trust boundary; temperature 0 where accepted | Owner's decision, built in Phase 9b. `designs/llm-linker.md` (the provider layer). The compatible providers are a generic test of the abstraction and name no vendor. GitHub Models was found retired (2026-07-30) while verifying a `copilot` preset: the owner decided on 2026-11-25 to remove the preset; Copilot is supported only as an MCP client (manual runs, `designs/agent-baseline.md`); a Copilot SDK adapter was considered and deliberately not built (agent runtime, billed per premium request, needs a subscription; revisit only if scripted Copilot runs are needed). |
| Live gate and fail-closed defaults (Phase 9b) | A real call needs a real provider, `llm.live: true`, both spending caps and the key in an environment variable; budget caps stop a run cleanly and it resumes from the cache; a request allow-list; TLS on; `http://` only for loopback | Owner's decision, built in Phase 9b. Each data-egress, budget and labelling decision has an explicit configuration key whose default keeps it closed. |
| Model selection and per-model calibration (Phase 9b) | `llm.model_selection` `auto` (default) or `pinned`; the choice is recorded in `llm/model-choice.json` and replayed; `llm.threshold_model` binds a threshold to the model it was calibrated for | Owner's decision, built in Phase 9b. A build never re-chooses; `llm choose-model --refresh` does. |
| Decisions replayed, not recomputed | `llm/decisions.jsonl` (persistent) and `llm/verdicts.jsonl` are loaded as `LIKELY_*` edges by every build with `llm.enabled`, and by `llm apply`, through `add_edges`; a build never calls a model | Phase 9. An approval replaces the model's verdict for its reference; a rejection suppresses. `apply` reads the built database back and writes it with the real loader, so it equals a full rebuild byte for byte. No schema change. |
| Placeholder threshold | `llm.threshold` 0.9, approved edges stored at confidence 0.85 | Phase 9. The threshold is a placeholder until calibrated on a human-labelled set; the calibration tool only proposes one. 0.85 puts a reviewed edge above the default trust filter (0.8); an edge is still hidden unless `include_likely` is set. |
| Language | Python for everything this project owns | Third-party tools (codegraph, Node) remain subprocesses. |
| codegraph runs on a staging copy | First-party sources are hard-linked or copied under `work/`; the index is written there | Phase 4: codegraph writes `.codegraph/` into the indexed directory and the output-only rule forbids touching the repository. Also keeps vendor and minified code out. |
| codegraph environment | Telemetry, daemon, watcher and update check off; throw-away `HOME`; caller's `CODEGRAPH_DIR` removed | Phase 4: nothing about the code leaves the machine. Tested with a fake and checked with the real binary. |
| Project data corrects codegraph | Cross-assembly CALLS and INSTANTIATES with no project reference path are dropped and listed | Phase 4: 0 of 21 reviewed were right. |
| Method identity in .NET | Parameter types read from the source; a line suffix only when unreadable | Phase 4: codegraph gives no signatures and a quarter of methods are overloads. |
| JavaScript symbols | New labels `JsFunction`, `JsClass`; relationship `USES_TYPE` | Phase 4: additive schema change, schema stays v1. |
| Roslyn adapter | Not built; revisit if type-inferred call chains matter | Phase 4 measurement: precision high, recall 0.78. |
| Platform | Windows, macOS and Linux with Python 3.10+ and Node only; no .NET in the default pipeline | Roslyn is an optional syntax-only extra; DacFx and ScriptDOM are not used at runtime. |
| T-SQL parsing | In-house token scanner (always) plus sqlfluff (`tsql`, optional) | Section 3.4 and Phase 3. |
| SSDT projects | Own XML reader for `.sqlproj`; no DacFx | Legacy `.sqlproj` does not build off Windows without workarounds. |
| sqlfluff | Core dependency (was the optional extra `tsql-parser` until 2026-11-25) | The owner accepted the two MPL-2.0 packages (pathspec, tqdm) as unmodified library dependencies: MPL is file-level copyleft, so nothing is owed by this project's own code. The scanner still stands on its own and is the fallback if sqlfluff cannot be imported. Measured cost: the first build parses with sqlfluff (409 files in 17.8 s on 8 workers against 1.5 s for the scanner alone), and on the Phase 3 gold set the results are identical. A license test names the two exceptions and fails on any new one. |
| Project license | Apache-2.0; `LICENSE` (unmodified canonical text), `NOTICE`, `THIRD_PARTY_NOTICES.md` | Chosen 2026-11-25 for a tool that anyone may use, including on commercial code: permissive, with an explicit patent grant and a NOTICE mechanism for attributions. The copyright line is "The legacy-graph authors" (to be replaced by the legal owner's name if needed). The license covers the tool only, not the code it analyses or the graphs it writes. |
| T-SQL accuracy | Closed-world resolution, an adjudicated gold set with Wilson intervals, metamorphic invariance tests and held-out corpora | Phase 3: no SQL Server oracle is available by decision. The gold set was labelled by an AI assistant and is not yet reviewed by a human. |
| Reference resolution | Only targets the repository defines become edges; the rest is counted (system objects) or listed in `unresolved` | Phase 3: no guessed nodes; a later cross-repository linker resolves what other repositories define. |
| Evidence for T-SQL references | both engines 1.0, sqlfluff only 0.9, scanner only 0.8 (or 0.6 when the parser disagreed), dynamic 0.6 | Phase 3: initial values. |
| Output location | `output.dir` in the config; absolute path; tool writes only there | Committing results is out of scope. |
| Built-in adapters | `{"builtin": "<name>"}` in the config; still a subprocess behind the adapter contract, started as `python -I -m legacy_graph.adapters.<name>` | Phase 2: `-I` keeps the repository (the working directory) off `sys.path`, so a hostile repository cannot shadow a module. |
| Project files | Parsed with expat directly; DTDs and entity declarations refused; nothing evaluated or executed | Phase 2: line numbers for evidence, no XML bombs or external entities. |
| Unresolvable references | Listed in `unresolved`, never guessed or auto-created | Phase 2: missing files, variables, paths outside the repository, unsupported project types. |
| Assembly identity | `assembly:<case-folded name>`, shared across projects and repositories | Phase 2: a project that BUILDS an assembly and another that REFERENCES it meet on the same node. |
| Link stage | Between assemble and load; adapters write `unresolved` records of agreed kinds, linkers resolve them against the whole graph | Phase 5: the other end of a reference is another adapter's node; edges still pass the assembler's validation. |
| iBATIS statement identity | `ibatis:<namespace>.<id>`; provider variants of one statement are one node | Phase 5: callers name the statement, not the provider; the cost is documented in the risk table. |
| Call sites of iBATIS | Only a complete string literal as first argument, only in files that mention an iBATIS type | Phase 5: constants and concatenations are not followed rather than guessed; `Insert`/`Update`/`Delete` are far too common otherwise. |
| Configuration secrets | Never stored: connection strings keep only server, database, provider, integrated-security flag; secret-like appSettings values are `[redacted]` | Phase 5. |
| ASP/VB6 reader | A lexical token reader with per-scope, name-based resolution; no grammar | Phase 7: the ANTLR VB6 grammar was never needed. Everything is evidence class `regex`/`parser`/`config` with a confidence; ambiguity is listed. |
| ASP include scope | A page's scope is its include closure; a file included by several pages is resolved in each scope and the answers must agree | Phase 7: otherwise a call in a shared include would be attributed to whichever page was processed first. |
| Page or include | A file some page includes is an `AspInclude`, unless a redirect, transfer or form action also names it | Phase 7: QuickerSite's `default.asp` is both included by `index.asp` and posted to by forms; one node, one label. |
| VB6 ProgID | `<project Name>.<class>` for creatable public classes of ActiveX DLL/EXE projects; `EXPOSES` the `com:` node; a versioned `A.B.1` matches `A.B` at 0.8; ambiguity is listed | Phase 7: checked on VBCorLib (27 of 31 qualified names are classes, 4 are Enums); `VersionCompatible` keeps the CLSID, not the ProgID. |
| New schema labels | `VbsClass` (VBScript class in a page, include or `.vbs`) and `VbProcedure` (Sub, Function, Property merged by name); `.vbs` is a `ScriptFile` | Phase 7, additive: the design lists no procedure label for ASP/VB6; ids are `vbs:<repo>/<path>:<Class>` and `vbproc:<owner locator>[:<Class>].<name>`. |
| SQL in application code | The `sql_*` unresolved records of VBScript/VB6 go to `linkers/adosql.py`, the iBATIS ones stay with `linkers/ibatis.py`; both use `linkers/sqlobjects.py` | Phase 7: one resolution, two linkers, each taking only the code it knows. |
| Late-bound COM | `CreateObject(x)` is listed as `late_bound_createobject` and not followed; a member call counts only through a variable typed by one literal ProgID | Phase 7: the narrow LLM pass (section 8.3) is not built. |
| Accuracy of the chains | Population audit of caller edges, seeded sample of statement-to-object edges, full read of the procedure chains, independent-regex recall | Phase 5: `designs/ibatis-accuracy.md`; labels by an AI assistant, not yet human-reviewed. |
| Web references | Only a literal reference to a repository file becomes an edge; `~/x` starts at the project directory, else a unique ancestor, else a unique suffix, each with its own confidence; expressions (`<%= %>`, `@Model.X`, `$(Var)`) are counted and listed as `unexpanded_variable`, except a lone string literal given to `ResolveUrl`/`Url.Content`/`Join-Path` | Phase 8: nothing is evaluated; the weakest step (suffix, 0.6) is reported, not hidden. |
| Web relationships | Page to code-behind file `IMPORTS`; page to code-behind type, `@model` type, controller by convention `IMPORTS File to DotnetType`; master page, user control, partial view, layout `INCLUDES`; link `CALLS File to File`; a referenced `.js` file is a `ScriptFile` | Phase 8: no new relationship; the snippet says which meaning an `IMPORTS` carries (edges have no properties). |
| Vendor files and the web adapters | Vendor files are not read (`--include-vendor` reads them, to measure); a reference from a first-party file to a vendor file is kept and the target carries `origin: vendor` | Phase 8: a page that pulls in jQuery has a real dependency; hiding it is the query layer's `include_vendor=false`. |
| Classifier | Additive rules: library directory names, `jquery.*` directory globs, `*-min.*`, library banners that open a file, an `.html` page beside vendor scripts only | Phase 8: measured on Orchard and Dnn.Platform (66% of the web edges came from vendor trees); the other eight corpora change by 2 files. |
| Controller convention | `Views/<Folder>` to `<Folder>Controller` only in the same project (0.7), or by unique name when no project data exists (0.5); never across projects | Phase 8: the one cross-project edge in the sample was wrong. |
| Template output | `GENERATES` from project metadata and CodeSmith project files (config, 0.95 and 0.9), literal paths (0.8), convention (0.6 or 0.7; CodeSmith only for files the classifier calls generated); outputs nobody committed have no node | Phase 8: honest confidences; templates are never run. |
| Schema, Phase 8 | `INCLUDES` from and to `Template`; `DEPENDS_ON` from `Pipeline` and `ScriptFile`; ids `script:`, `template:`, `pipeline:` | Phase 8: additive only, validated by the record validator and tested; schema stays v1. |
| Pipeline YAML | `yaml.compose` with `SafeLoader` (nodes with positions, no object construction); only file names that resolve to repository files are stored; no `env`, `variables`, `secrets`, `with` value, no command line | Phase 8: a pipeline file holds tokens and connection strings; tested with planted secrets in yml, ps1 and bat and on dbatools. |
| Accuracy of Phase 8 | Population audits, seeded stratified samples, independent-regex recall, vendor-noise before and after | Phase 8: `designs/web-generators-pipelines-accuracy.md`; labels by an AI assistant, not yet human-reviewed. |
| Publish at the end of a build | The database is built and verified in `work/stage/`, then moved over the old one (`os.replace`, retried for a few seconds on Windows), then the reports directory, then `manifest.json` | Phase 10. Readers see the old database or the new one, never a mix; the manifest is last, so a manifest never describes a database that is not there. A directory cannot be replaced atomically on every system, so `reports/` is missing for an instant. If a file cannot be replaced (Windows, open elsewhere) the build fails with a message and the old graph stays. |
| `legacy-graph status` | Read-only: manifest summary, schema version, counts, build time, content hash; opens the database for a moment to check hash and counts against the manifest; exit 2 when missing or inconsistent; `--json` | Phase 10. Did not exist. A build in the middle of publishing can make it report an inconsistency for milliseconds; run it again. |
| Content hash as the "did it change" signal | `manifest.db.content_hash` (a hash over the data rows, not the build time or the tool version string); scripts compare it before and after | Phase 10. The same inputs give the same hash (tested, also across output folders). `built_at` and repository commits are not signals: a commit that touches nothing indexed leaves the hash alone. |
| No build lock | Two builds, or a build and `llm apply`, on one `output.dir` are not prevented | Phase 10. Not justified by evidence yet; the recipes guard with a lock directory, a mutex, Task Scheduler's "do not start a new instance" and a GitHub Actions `concurrency` group. A lock file would be the first thing to add if overlapping runs are ever seen. |
| Scheduled rebuild recipes | `docs/examples/`: a shell script for cron (tested), a PowerShell script and task registration, a GitHub Actions workflow | Phase 10. The workflow is an example outside `.github/workflows` so it never runs here (CI minutes are limited). The PowerShell and workflow files were not run. |
| Incremental indexing (open question 5) | Not built; nightly full rebuilds for v1 | Phase 10, `designs/rebuild-performance.md`: 26 to 30 s with codegraph at 3,200 to 6,700 files, codegraph 75 to 79% of it and 2.0 to 2.9 GB, no incremental mode; the T-SQL cache already takes cold 17.7 to 23.4 s to 0.6 to 0.8 s. Measured on open-source corpora only. |
| Cheap wins from the measurement | `assemble` works out a file's display path once per file, not per record; the link stage builds its node lookups and an `EdgeIndex` once for all linkers | Phase 10: assemble 1.9 to 0.5 s (VBCorLib), 4.3 to 1.2 s (Dnn.Platform); link 1.2 to 0.4 s. The content hash is unchanged on three corpora and in the test suite. The verification's second hash computation stays: it is the gate. |
| Coverage by adapter and technology | One function over the database (`query/breakdown.py`) feeds `reports/coverage.*` and the viewer's Coverage view: adapter = producer, technology = the viewer theme's grouping of labels; an edge and an unresolved reference count under their source node; parse errors per adapter only | Phase 10. No new metric: the existing counts grouped. A parse error belongs to a file, not a node, so it has no technology. |
| Documentation | `docs/` plus the README; `tests/unit/test_docs.py` checks it against the code | Phase 10. Documented commands, flags, configuration keys (read from the loader's own "unknown key" errors), tools, trust filters and error messages must exist, and the ones that exist must be documented; links resolve. |
