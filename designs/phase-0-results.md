# Phase 0 results: spikes and decisions

Date: 2026-11-24. Environment: macOS, Apple silicon, 10 cores, 24 GB RAM, Python 3.12, SQLite 3.54. Scripts: `tests/spikes/storage_spike.py`,
`tests/tsql-eval/bakeoff.py`, `tests/tsql-eval/harness.py`. Decisions are recorded in `legacy-code-graph-design-and-plan.md` (sections 3.4, 4.3, 6.3, 10, 11, 14).

All data below is either synthetic (storage spike, 26 hand-written T-SQL samples) or from open-source corpora (WideWorldImporters SSDT). None comes from
the real repository, so treat every number as a first estimate to be re-measured on real data.

## 1. Storage spike: SQLite plus an in-memory graph

Synthetic graph: 1,000,000 nodes, 5,000,000 edges, heavy-tailed in-degree (a few hub nodes are referenced by very many others, like core tables), uniform out-degree,
8 relationship types, cycles possible. Edge payload: relationship, confidence, line (no evidence snippets; real databases will be larger). Text IDs are about 70 characters.

### Build and size

| | Integer keys | Text keys (as in the first schema sketch) |
|---|---|---|
| Insert nodes + edges | 3.2 s | 7.6 s |
| Create the two edge indexes | 5.2 s | 9.8 s |
| `PRAGMA foreign_key_check` | 2.7 s | 7.9 s |
| **Database size** | **296 MB** | **2,006 MB (6.8 times larger)** |
| Read edges into memory | 1.1 s | 16.0 s (needs a join to map text to integers) |

### SQLite query latency (recursive CTE for impact queries)

| Query | Integer keys | Text keys |
|---|---|---|
| 1-hop callers, ordinary node (p50 / p95) | 1.3 / 2.6 ms | 1.8 / 4.5 ms |
| 1-hop callers, hub node (limit 1000) | 130 ms | 202 ms |
| Impact depth 3, ordinary node (p50 / p95) | 1.6 / 7.7 ms | 1.1 / 4.3 ms |
| Impact depth 5, ordinary node (p50 / p95) | 9.1 / 80 ms | 14.9 / 58 ms |
| Impact from a hub, depth 2 (41,000 nodes) | 0.08 s | 0.48 s |
| Impact from a hub, depth 3 (190,000 nodes) | 0.34 s | 1.88 s |

No query timed out (limit 20 s, 60 s for hubs). Result sets match across all engines (same node counts).

### In-memory graph libraries (integer-key database)

| | igraph | rustworkx | numpy/scipy CSR |
|---|---|---|---|
| License | **GPL** | Apache-2.0 | BSD |
| Build from edge arrays | 1.1 s | 1.8 s (one direction only) | **0.2 s (both directions)** |
| Extra memory | about 60 to 250 MB (noisy measure) | about 40 MB per direction | about 100 MB |
| Impact depth 3 / 5, ordinary node (p50) | 0.06 / 0.07 ms | 0.03 / 0.25 ms | 0.03 / 0.08 ms |
| Impact from hub, depth 2 / 3 | 1.3 / 7.5 ms | 11.7 / 62.9 ms | 3.5 / 12.4 ms |
| Shortest path, random pair (p50 / p95) | **34 / 92 ms** | 517 / 689 ms | 142 / 169 ms (distance only) |

Peak process memory for the whole run, including numpy copies of 5M edges: 385 to 600 MB.

### Conclusions

1. **SQLite is sufficient.** Even the hub worst case (190,000 nodes at depth 3) takes 0.34 s on SQLite alone. The in-memory graph is an accelerator and the home of
   shortest-path queries, not a necessity.
2. **Integer surrogate keys are required**: text keys made the database 6.8 times larger and slowed loading and hub queries 4 to 16 times. The canonical ID stays in `nodes.key`.
3. **numpy/scipy CSR is the in-memory graph.** igraph is the fastest at shortest paths but GPL (copyleft in a product held to permissive licenses). rustworkx is permissive but
   5 to 15 times slower on traversals and needs a second reversed graph. CSR is permissive, builds in 0.2 s, and is within a few milliseconds of igraph on traversals.
   Not measured: path reconstruction for shortest path (needs predecessor arrays; cost expected to be similar to the distance computation).
4. Targets for regression tests are in section 10 of the design doc.

### Limits of this spike

- Synthetic random graph. Real call graphs have clustering, deeper chains, mutual recursion and a different degree distribution; hubs may be larger.
- The real node and edge counts are unknown (open question 9 in the design doc).
- Single machine, warm cache after the build. A cold read from a network share will be slower.
- No concurrent readers, no FTS5 index and no `props JSON` payload in the spike.

## 2. T-SQL parser bake-off on a real corpus

Corpus: WideWorldImporters SSDT projects (`microsoft/sql-server-samples`, MIT), 409 `.sql` files, 10.2 MB, pinned to commit `26dc1258b431470f515775b8c98ae77e1d66e39a`. There is no
independent oracle in this environment, so the results show robustness, throughput and cross-agreement, not accuracy.

| Library | Files parsed (under 200 KB) | Clean | Degraded or failed | Throughput per core |
|---|---|---|---|---|
| sqlfluff 4.1 (`tsql`) | 392 | 365 (93%) | 27 | 19 to 24 KB/s |
| sqlglot 30.34 | 392 | 176 (45%) | 216 | about 800 to 1,100 KB/s |
| sqloxide 0.61 | 392 | 86 (22%) | 306 | about 5,000 KB/s (but fails on most files) |
| token scanner | 409 | 409 | 0 | about 5,000 to 6,000 KB/s |

- 17 files above 200 KB hold 8.3 of the 10.2 MB (82% of the bytes) and are data-seeding scripts (one is 2.9 MB). Parsing them with sqlfluff takes minutes per file.
- sqlfluff's degraded files use SQL Server 2014+ syntax (`MEMORY_OPTIMIZED`).
- sqlfluff and the scanner list the same referenced objects in 320 of 392 files (mean Jaccard 0.90). Before the fixes the agreement was much lower: the real corpus exposed scanner bugs
  (it read `WITH EXECUTE AS OWNER` as a call to a procedure named `AS`, treated `openjson` as a table, and could not tell aliases from tables) that the synthetic samples never exercised.
  These were fixed, and one fix briefly made the scanner about 2,000 times slower (a quadratic rescan), which a throughput check caught.
- A bug in the bake-off script itself was also found and fixed: it keyed results by bare file name, but 35 names repeat across 72 files in different folders, so some comparisons paired the wrong
  files. Results are now keyed by full path; all figures here are from the corrected run.
- The remaining 72 disagreeing files (23 of them files sqlfluff could not fully parse) are complementary: the scanner finds `NEXT VALUE FOR` sequence references and covers files sqlfluff cannot parse; sqlfluff finds
  system-versioned (temporal) history tables and calls to user-defined functions; sqlfluff also reports bare aliases as tables.

Decisions: sqlfluff stays the primary parser; the scanner runs on every file and its edges keep a `regex` evidence class; files above the size cap go to the scanner only.

Synthetic corpus (26 samples) after the fixes, for regression: sqlfluff finds 49 of 53 references, the scanner 52 of 53 (it was tuned on this corpus, so that score is optimistic).

## 3. Open-source corpora, license gate and fetcher

One pinned, license-checked corpus per technology is defined in `tests/corpora/corpora.json`; 15 of 16 technologies have one (`com_xpcom` is fixtures-only). The license gate drops copyleft, unlicensed,
unrecognised, mismatching or unverifiable licenses, and the fetcher refuses anything the gate did not allow. A sparse fetch of Dnn.Platform (926 MB repository) used 32 MB.

## 4. Not done in Phase 0

| Item | Why | Where it goes |
|---|---|---|
| Run codegraph on representative solutions | Needs installing and running a third-party npm package; not approved in this environment | Phase 4 (codegraph adapter) |
| ANTLR T-SQL and VB6 grammar checks | Needs downloading and running the ANTLR tool; not approved in this environment | Phase 7 (VB6), optional for T-SQL |
| T-SQL accuracy against an oracle | No SQL Server or ScriptDOM here; decided not to install one | Replaced in Phase 3 by a gold set, closed-world resolution, invariance tests and held-out corpora (`designs/tsql-accuracy.md`) |
| multi-repo-graph reuse review | Not needed before Phase 1 | Revisit at Phase 6 |
| `.sqlproj` XML reader | Written in Phase 2 | Done in Phase 2 (`adapters/msbuild.py`); verified on the WideWorldImporters SSDT projects |
| Total SQL size and real node and edge counts | Needs the real checkout | First real run |
