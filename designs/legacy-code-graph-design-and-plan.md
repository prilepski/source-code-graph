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
- Resolution is syntactic and name-based; no project/reference awareness found.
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
│   ├─ query/                       # (Phase 6) shared query library: SQL helpers + numpy/scipy CSR graph
│   ├─ mcp/                         # (Phase 6) thin MCP layer over query/
│   └─ viewer/                      # (Phase 6b) `serve` command and static Cytoscape.js bundle
├─ tests/
│   ├─ unit/ e2e/                   # unit tests; end-to-end two-repository fixture with a real adapter subprocess
│   ├─ corpora/                     # pinned open-source corpora, license gate, fetcher
│   ├─ tsql-eval/ spikes/           # Phase 0 evaluation and storage spike (with their own tests)
├─ designs/                         # this document and phase results
└─ .github/workflows/ci.yml         # Linux, macOS, Windows x Python 3.10, 3.12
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

Only for: dynamic SQL and SQL in string literals, late-bound `CreateObject("X.Y")`, ASP includes built from variables, and one-line object summaries for retrieval. Same guardrails as 8.2.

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

**Library: Cytoscape.js**, vendored, with its layout extensions (a layered layout such as dagre or ELK for lineage, fcose for neighbourhoods, expand-collapse for compound nodes such as project → files). Plain ES modules, no build step, split by view (not a single monolithic HTML file). Node and edge styles are generated from `schema/` (a `theme.json`), not hard-coded to one label set.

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

### Phase 0: Spike and decisions (1 week)

Status (2026-11-24; details and numbers in `designs/phase-0-results.md`):

- [done] **Open-source corpora with license gate and fetcher** (`tests/corpora/`): one pinned corpus per technology, license-checked before use.
- [done] **Storage spike** (`tests/spikes/storage_spike.py`): SQLite plus an in-memory graph at 1M nodes and 5M edges. Decisions: SQLite confirmed; integer surrogate keys; numpy/scipy CSR graph (igraph rejected for its GPL license, rustworkx for speed). Section 4.3 and 6.3.
- [done, partly] **T-SQL parser bake-off** on 409 real `.sql` files (WideWorldImporters SSDT): robustness, throughput and cross-agreement measured; layered approach confirmed and refined (scanner on every file, size cap). **Not done:** accuracy against an oracle (needs SQL Server or ScriptDOM on a dev machine) and the ANTLR T-SQL grammar.
- [not done] **Run codegraph on representative solutions** (C#/VB.NET resolution quality). Needs installing and running a third-party npm package, which was not approved in this environment.
- [not done] **VB6 grammar runtime check** (ANTLR VB6 grammar, Python runtime). Needs downloading and running the ANTLR tool, not approved in this environment.
- [not done] **Skim multi-repo-graph's ingest and snapshot code for reuse** (fork-vs-new). Default stays "new orchestrator".
- [done in Phase 2] **Read an old-style `.sqlproj` and its DACPAC references as XML** (own reader; DacFx not used): `adapters/msbuild.py`, verified on the WideWorldImporters SSDT projects.
- [not done] **Total SQL size of the real repository**, to size run time (needs the real checkout).
- **Exit:** decisions recorded for storage, graph library and T-SQL stack. The codegraph-vs-Roslyn decision is deferred to Phase 4, where the codegraph adapter is built (default: codegraph, Roslyn optional). If real data later misses the performance targets in section 10, evaluate an embedded graph database (for example the Kuzu forks); do not adopt one in advance.

### Phase 1: Foundations (1-2 weeks)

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
- Deviation from the plan, on purpose: **sqlfluff is optional**. It is MIT-licensed but depends on two MPL-2.0 packages (`pathspec`, `tqdm`), and the product is held to permissive licenses, so it is the extra `legacy-graph[tsql-parser]` (`install.py --with-tsql-parser`), guarded by a license test. Definitions, columns and foreign keys therefore come from the scanner's own structural DDL parse (checked: it finds exactly the 134 `FOREIGN KEY` clauses an independent regex counts in WideWorldImporters, file by file), and sqlfluff only confirms or adds references. Accepting MPL-2.0 as a library dependency would make it a one-line change to promote it to core.
- **Accuracy without an oracle** (decided with the project owner: no SQL Server): (A) closed-world resolution, (B) an adjudicated gold set with confidence intervals (`tests/tsql-eval/gold`), (C) invariance tests that re-render SQL with other formatting, comments, case and batch order, (D) held-out corpora the scanner was not tuned on. Results are in `designs/tsql-accuracy.md`.
- **Exit evidence:** on WideWorldImporters (409 files, 10 MB) 84 tables, 26 views, 157 procedures, 12 functions; 1,002 columns; 105 table-level foreign keys; 828 of 829 reference sites (one per statement batch, system objects, aliases, CTEs and sequences excluded) resolve, and the one that does not is called but never defined upstream; 278 of 279 objects have the kind their SSDT folder says (the exception is a procedure upstream put in `Functions/`). Gold set: precision 157/157 (95% interval 0.976 to 1.0), recall 68/68 (0.947 to 1.0). With sqlfluff: 366 of 409 files parse cleanly, 26 degrade, 17 data-seeding scripts exceed the cap (the Phase 0 bake-off measured 365 clean of 392). Five held-out projects resolve completely. **Not measured:** accuracy on the real repository, and the proposed thresholds (precision lower bound 0.95, recall lower bound 0.90) still need the project owner's agreement.

### Phase 4: .NET and JavaScript (1-2 weeks, plus an optional Roslyn adapter)

- codegraph adapter mapping its DB to our schema; call-resolution checks against Phase 2 project data.
- Optional syntax-only Roslyn adapter (needs .NET, no project build) only if Phase 0/this phase shows poor resolution; it is not a default dependency.
- **Exit:** type/method/call graph for C#, VB.NET, JS; resolution accuracy measured on a sample.

### Phase 5: XML, iBATIS and services (2-3 weeks)

- iBATIS statements, config, XSD, WSDL, ASMX/SVC; iBATIS-to-SQL (`MAPS_TO`) and iBATIS-to-caller linkers.
- **Exit:** a labelled sample of iBATIS-to-proc-to-caller chains verified end to end.

### Phase 6: MCP v1 (2 weeks, can overlap with Phase 5)

- Implement the shared `query/` library first (SQL path, in-memory graph, trust filters), then orientation, discovery, traversal and `impact_of`/`table_usage`/`where_used_ibatis` on top of it.
- Agent evaluation set created; baseline run.
- **Exit:** agents answer the baseline questions for SQL, .NET and iBATIS with cited evidence.

### Phase 6b: Viewer v1 (2 weeks, can overlap with Phase 7)

- `serve` command over `query/`; Cytoscape.js Explorer, Lineage, Coverage and edge-inspector views (section 9.6); copy the bundle into `output.dir/viewer/`; generate `mcp/mcp.json`.
- **Exit:** a user opens the output directory, starts the viewer, and traces a table to its callers on the SQL/.NET/iBATIS data from earlier phases; schema-version mismatch is refused.

### Phase 7: Classic ASP and VB6/COM (3-5 weeks)

- ASP splitter and includes; VBScript and VB6 parsing; ProgID mapping; page-to-handler links.
- **Exit:** ASP page to COM to VB6 class to SQL chains resolvable for a sample; late-bound gaps documented.

### Phase 8: Web markup, generators, pipelines (2 weeks)

- ASPX/cshtml/htm/html references; CodeSmith/T4 `GENERATES`; PowerShell/batch/YAML dependencies.
- **Exit:** generated-code and build-dependency edges present; vendor noise controlled.

### Phase 9: Cross-solution LLM linker (2-3 weeks)

- Interface summaries, unresolved-reference extraction, candidate generation, adjudicator, review queue.
- Hand-label a calibration set first; choose the threshold from measured precision.
- **Exit:** `LIKELY_*` edges loaded with provenance; precision/recall report; reviewers able to approve in bulk.

### Phase 10: Hardening (ongoing)

- Incremental indexing, scheduled rebuilds, coverage dashboards, MCP tool tuning from agent-evaluation results, documentation.

### Indicative total

A usable SQL + .NET + iBATIS graph with MCP v1: roughly 8-12 weeks (dropping Neo4j/Docker simplifies the loader; the viewer, Phase 6b, adds about 2 weeks but overlaps with Phase 7). Full coverage including ASP/VB6, generators and cross-solution linking: roughly 4-6 months. Treat as order-of-magnitude figures to refine after Phase 0.

---

## 12. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Schema is wrong and every adapter needs rework | Freeze v1 only after the Phase 1 fixture and a hand-built Phase 2/3 sample; version the schema. |
| Identity resolution produces fragmented or merged nodes | Canonicalization in one shared library; golden tests; "unresolved" reports. |
| ASP/VBScript/VB6 quality limited by grammar | Treat as best-effort; mark confidence; route residual cases to the narrow LLM pass. |
| codegraph call resolution is too coarse for .NET Framework projects | Phase 0 measurement; optional syntax-only Roslyn adapter (note: `MSBuildWorkspace` is unreliable for non-SDK projects off Windows). |
| LLM edges pollute the graph | `LIKELY_*` types, default-off in MCP, review queue, calibration. |
| Vendor/generated code distorts retrieval | Classifier in the first pass; `include_vendor=false` default. |
| Tool-surface bloat hurts agent accuracy | Keep tools ~18; evaluate with real questions; prune tools that are never chosen. |
| Scope creep across a long technology list | Strict phase order (section 11); lower-priority formats stay vendor/demo-labelled. |
| Deep traversals too slow or memory-hungry on SQLite | Measured in Phase 0 on synthetic data (1M nodes, 5M edges): met with a large margin. Remaining risk is that real graphs are denser or deeper than synthetic ones: re-measure on the first real database; depth and row caps; evaluate an embedded graph DB only if real data misses the targets. |
| Copyleft dependency slips in (for example igraph is GPL) | Dependency license check in CI (Phase 1); the graph layer uses numpy/scipy (BSD). |
| Database size and speed with text keys | Integer surrogate keys (measured 6.8 times smaller, section 6.3); canonical text IDs live only in `nodes.key`. |
| Source snippets leak to readers of a different output repo | `include_snippets: false`; documented in the config reference and the output README. |
| Committed binary db bloats the target repo's history | Separate `db/`, `reports/`, `work/`; recommend LFS, `.zst` or release artifacts. |
| Pure-Python T-SQL parsing is less complete than ScriptDOM | Layered approach (section 3.4): own token scanner on every file, optional sqlfluff confirmation, per-edge evidence class and confidence; no oracle exists, so accuracy is measured on a gold set, closed-world resolution, invariance tests and held-out corpora (`designs/tsql-accuracy.md`); the coverage report shows parse and fallback rates. Accuracy on the real repository is still unmeasured. |
| sqlfluff throughput (about 20 KB/s per core) makes full runs slow | Multiprocessing, content-hash cache, size cap (scanner only above it); measure the real total SQL size. |
| Viewer and MCP drift from the db schema | `application_id`/`user_version` check on open; versions recorded in `manifest.json`; pinned package in `mcp.json`. |

---

## 13. Open questions

1. Is there an existing list of the 26 solutions with owners, deployment units and databases (useful for cross-solution corroboration)?
2. Which LLM and hosting constraints apply (data residency, cost cap) for the linker?
3. MCP deployment: local-per-developer is the default (pinned package plus a local copy of the db). Is a shared read-only deployment also needed, and who hosts it?
4. Are there runtime artefacts (IIS configs, SQL Agent jobs, deployment manifests) that should become graph inputs?
5. Is incremental indexing needed in v1, or are nightly full rebuilds acceptable?
6. Who reviews the LLM review queue, and with what turnaround?
7. May edge snippets (source code excerpts) be stored in an output directory that lives in a different repository from the source? If not, set `include_snippets: false` by default.
8. How will the target repo own the db: committed directly, Git LFS, compressed, or release artifact?
9. What are the real node and edge counts? Needed to set the storage-spike scale and performance targets.

---

## 14. Decision log (v2)

| Decision | Choice | Notes |
|---|---|---|
| Graph store | SQLite, single file | Easy to transfer; no server. Neo4j dropped; an optional export stays possible via the JSONL contract. |
| Deep traversals | In-memory numpy/scipy CSR graph built from SQLite (an accelerator; the SQL path is the fallback) | Phase 0 spike: igraph rejected (GPL), rustworkx rejected (5 to 15 times slower, needs a reversed copy). |
| Database keys | Integer surrogate keys; canonical text ID in `nodes.key` | Phase 0 spike: text keys made the database 6.8 times larger. |
| Large SQL files | Files above a size cap (default 200 KB) are analysed by the token scanner only | Real corpus: 17 files hold 82% of the bytes (seed data). |
| T-SQL analysis | The token scanner on every file, optionally confirmed by sqlfluff; per-edge evidence class | Phase 3: measured on a gold set instead of an oracle (see `designs/tsql-accuracy.md`). |
| Evidence classes | `parser, codegraph, regex, llm, config` plus `structural` | Phase 1: containment facts (Repository CONTAINS File) are neither parsed nor inferred. |
| `file` fields in JSONL | Repository-qualified (`<repo>/<path>`) | Phase 1: matches file IDs and lets cross-repository linkers cite evidence unambiguously. |
| Schema files | YAML packaged inside `legacy_graph/schema/` | Phase 1: ships with the package so the MCP and viewer read the same schema; the only runtime dependency is PyYAML. |
| Adapters | Subprocesses listed in the config with placeholders (`{repo_path}`, `{out_dir}`, ...); non-zero exit fails the build; per-file failures go to `errors.jsonl` | Phase 1, section 7 contract. |
| Failed build | Removes the previous `db/` first; leaves no database rather than a stale or partial one | Phase 1: a consumer can never mistake an old graph for the current build. `work/cache` is kept. |
| CI | GitHub Actions: Linux, macOS, Windows x Python 3.10 and 3.12 | Phase 1: enforces platform independence and the "all tests pass before the next phase" rule. |
| Installers | `install.sh`, `install.ps1` (bootstrap Python, Node, Java with the system package manager after confirmation) and `install.py` (venv, dependencies, pinned optional tools from `tools.lock.json`) | codegraph via `npm ci --ignore-scripts` with a lockfile; ANTLR jar checked against a pinned SHA-256; nothing downloaded is executed during installation. Enables the Phase 0 codegraph and ANTLR checks. Phase 3: the default install is production-only (`pyproject.toml` dependencies); `--dev` adds `requirements-dev.txt`, which holds test and benchmark tools and is never part of a production install, so dependency licenses of the dev tools (for example sqlfluff's MPL-2.0 packages) do not affect production. |
| Component placement | Option C: db and static viewer in the output; MCP as a pinned package with a config snippet in the output | Section 4.2. |
| Viewer library | Cytoscape.js (vendored, ES modules, no build) | Section 9.6. |
| Language | Python for everything this project owns | Third-party tools (codegraph, Node) remain subprocesses. |
| Platform | Windows, macOS and Linux with Python 3.10+ and Node only; no .NET in the default pipeline | Roslyn is an optional syntax-only extra; DacFx and ScriptDOM are not used at runtime. |
| T-SQL parsing | In-house token scanner (always) plus sqlfluff (`tsql`, optional) | Section 3.4 and Phase 3. |
| SSDT projects | Own XML reader for `.sqlproj`; no DacFx | Legacy `.sqlproj` does not build off Windows without workarounds. |
| sqlfluff | Optional extra `legacy-graph[tsql-parser]`, not a core dependency | Phase 3: MIT, but it requires two MPL-2.0 packages (pathspec, tqdm); the product is permissive-only. The scanner stands on its own; sqlfluff confirms. A license test names the two exceptions and fails on any new one. |
| T-SQL accuracy | Closed-world resolution, an adjudicated gold set with Wilson intervals, metamorphic invariance tests and held-out corpora | Phase 3: no SQL Server oracle is available by decision. The gold set was labelled by an AI assistant and is not yet reviewed by a human. |
| Reference resolution | Only targets the repository defines become edges; the rest is counted (system objects) or listed in `unresolved` | Phase 3: no guessed nodes; a later cross-repository linker resolves what other repositories define. |
| Evidence for T-SQL references | both engines 1.0, sqlfluff only 0.9, scanner only 0.8 (or 0.6 when the parser disagreed), dynamic 0.6 | Phase 3: initial values. |
| Output location | `output.dir` in the config; absolute path; tool writes only there | Committing results is out of scope. |
| Built-in adapters | `{"builtin": "<name>"}` in the config; still a subprocess behind the adapter contract, started as `python -I -m legacy_graph.adapters.<name>` | Phase 2: `-I` keeps the repository (the working directory) off `sys.path`, so a hostile repository cannot shadow a module. |
| Project files | Parsed with expat directly; DTDs and entity declarations refused; nothing evaluated or executed | Phase 2: line numbers for evidence, no XML bombs or external entities. |
| Unresolvable references | Listed in `unresolved`, never guessed or auto-created | Phase 2: missing files, variables, paths outside the repository, unsupported project types. |
| Assembly identity | `assembly:<case-folded name>`, shared across projects and repositories | Phase 2: a project that BUILDS an assembly and another that REFERENCES it meet on the same node. |
