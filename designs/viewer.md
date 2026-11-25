# Viewer v1 (Phase 6b): design and usage

`legacy-graph serve (--config FILE | --out DIR)` starts a local web page and JSON API over a built graph. It reads through the same query library as the MCP
server (`legacy_graph.query`), so an answer in the page and an answer to an agent are the same answer.

```
legacy-graph build --config config.json
legacy-graph serve --out /path/to/output          # http://127.0.0.1:8765/   (--port 0 picks a free port, --open opens the browser, -v logs requests)
```

A build copies the frontend to `<output.dir>/viewer/` and writes `<output.dir>/mcp/mcp.json`; both are listed in `manifest.json`. `serve` refreshes the copy
(only files whose content changed) and only inside an output directory that carries the tool's `.codegraph-output` marker. A rebuilt database is picked up
without a restart (the library opens the file per call); the page notices the new content hash and offers to reload.

## What it refuses

* A database with another `application_id` or `user_version`: `serve` prints the reason and exits non-zero. If the file is replaced by an incompatible one
  while the server runs, every `/api/*` answer is `503` with `"kind": "database"` and the reason, and the page shows it in a banner.
* A directory without the marker (nothing is copied into it) and a missing database.

## The API (GET only)

All endpoints take the trust parameters of the MCP tools, with the same defaults when absent: `min_confidence` (0.8), `evidence_classes` (all but `llm`),
`include_vendor` (false), `include_likely` (false), `origins`. Lists are repeated keys or comma separated. Every list is capped and says `truncated` (and gives
`next_cursor` where it pages); every edge carries `edge_id`, `src`, `rel`, `dst`, `evidence_class`, `confidence`, `file`, `line`, `snippet`, `producer` (and `model`,
`prompt_version` for LLM edges). Errors are `{"status": "error", "message": ...}` with 400 (bad request), 404, 503 (database) or 500.

| Endpoint | Arguments | Answer |
|---|---|---|
| `/api/meta` | none | versions, content hash, label/relationship/evidence/origin names, trust defaults, the endpoint list with argument schemas |
| `/api/health` | none | status and content hash (the page polls it) |
| `/api/coverage` | none | `graph_stats` totals, parse failures and unresolved references with examples, the per-adapter and per-technology `breakdown`, the build's `coverage.json` and `manifest.json` (and whether they match the database) |
| `/api/hierarchy` | `parent`, `limit` (500), `cursor` | one level of repository, solution, project, file, symbol (databases: object, column) |
| `/api/lineage` | `node`, `direction` (`in` what reaches it, `out`, `both`), `depth` (12), `rels`, `label`, `include_members`, `limit` (400) | nodes with `depth` and `side`, and every edge between them, with evidence |
| `/api/search_nodes`, `get_node`, `resolve_name`, `neighbors`, `callers_of`, `callees_of`, `dependencies_of`, `dependents_of`, `trace_path`, `impact_of`, `table_usage`, `where_used_ibatis`, `explain_edge`, `graph_stats`, `get_schema`, `list_scopes` | as the MCP tool of the same name | the MCP tool's answer, unchanged |

`read_sql` is not exposed. Tests compare every endpoint with the MCP tool's answer, so they cannot drift.

## The views

* **Explorer.** Search (full text, kind filter), a lazy hierarchy tree synced with a force-directed canvas (fcose), a details panel (properties, edge counts per
  relationship with how many the filters hide, unresolved references, parse errors). Double-click a node to add its neighbourhood: 40 edges per page; a dashed
  outline marks a node with more edges than shown and the next double-click loads the next page. The `group` button adds a node's children as a compound group
  that can be collapsed (expand-collapse). The canvas holds at most 1,500 nodes.
* **Lineage.** Pick a node (table, column, procedure, iBATIS statement, page, type), a direction, a depth, and the page draws a layered left-to-right graph (dagre).
  Arrows keep their stored direction (a caller points at what it calls), so for "what reaches this table" the table is at the left and its readers, writers
  and callers lie to the right: table, procedure, iBATIS statement, .NET method, controller. A text list of layers sits beside the canvas. Members of the start node
  (a table's columns) are start points too; members with no edges of their own are not drawn.
* **Coverage.** Counts by technology and label, origin and producer, files by origin, edges by relationship, evidence class and confidence band, parse failures,
  unresolved references by kind with examples, and the build report's adapter and linker statistics. Phase 10 added tables **by adapter** (nodes, edges, unresolved with their reasons, parse errors) and **by technology** (nodes, edges, unresolved with their reasons): `details.breakdown` of `/api/coverage`, computed by `query/breakdown.py`, the same numbers as `reports/coverage.md`.
* **Edge inspector.** The evidence of one edge: file and line, snippet, producer, evidence class, confidence, model and prompt version for LLM edges, whether the
  edge passes the current filters and why not. Reached by clicking an edge or by edge id, or by the two ends.

The filter bar mirrors the MCP trust controls. Export buttons write the graph on the canvas as Graphviz DOT or a Mermaid flowchart into a text box (copy or download).
Deep links: `#view=lineage&node=<id>&direction=in&depth=3`, `#view=explorer&node=<id>[&expand=1]`, `#view=inspector&edge=<id>`, `#view=coverage`.

## Frontend

Plain ES modules (`.mjs`, no build step) under `src/legacy_graph/viewer/web/`: `app.mjs` (entry, routing, filter bar), `js/` (`api`, `dom`, `filters`, `shape`, `export`,
`theme`, `canvas`, `picker`, `components`) and `js/views/` (one module per view). The pure logic (graph shaping, filters, DOT/Mermaid export and escaping, the API client)
has no DOM dependency and is tested with `node --test` (`tests/js/`). `theme.json` is generated from `schema/` when the bundle is installed (a label or relationship
type added to the schema gets a fallback style until it is given a technology or category in `viewer/theme.py`; a test names the ones missing).

Vendored in `viewer/web/vendor/` (all MIT; see `MANIFEST.json` for version, SPDX license, upstream, npm tarball, integrity and SHA-256, and `licenses/`):
Cytoscape.js 3.34.4, dagre 0.8.5 with cytoscape-dagre 2.5.0 (layered layout), cytoscape-fcose 2.2.0 with cose-base 2.2.0 and layout-base 2.0.1 (neighbourhoods),
cytoscape-expand-collapse 4.1.1 (compound nodes). ELK is not used: it is EPL-2.0. dagre's bundle contains lodash and graphlib (MIT), whose license texts are shipped
too. A test fails when a vendored file is missing from the manifest, its hash differs, its license is outside MIT, BSD-2/3, Apache-2.0 and ISC, or a release is
younger than two weeks. No CDN is used at run time. `.gitattributes` keeps the vendored files byte for byte on every platform.

## Security (the repository that was read is untrusted)

* Every string from the graph (names, paths, snippets, messages) is placed with `textContent` or a text node. The `h()` helper accepts a short list of plain attributes
  and throws on anything else (no `href`, `src`, `style`, `on*`); a test scans the source for `innerHTML` and the other sinks. API JSON escapes `<`, `>` and `&`.
* `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; base-uri 'none';
  form-action 'none'; frame-ancestors 'none'`, plus `nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, `Cross-Origin-Resource-Policy: same-origin`,
  `Cache-Control: no-store` on API answers. Cytoscape wants an inline `<style>`; the page provides its rule in `style.css` instead of loosening the policy.
* Binds to `127.0.0.1`; `--host` anything else prints a warning (there is no authentication). Requests whose `Host` is not the bound address (or `localhost` for a
  loopback bind) are refused with 403 (DNS rebinding), as are a foreign `Origin` and `Sec-Fetch-Site: cross-site`. No CORS headers are sent.
* GET and HEAD only (405 otherwise); no write path; no database file served. Static files come only from `<output.dir>/viewer/`: the path is decoded, `..`, backslash, NUL,
  dot files and directories are refused, the resolved file must lie inside the root, and only known file types are served.
* Limits: request target 4,096 bytes, 32 parameters of at most 2,000 characters, 16 concurrent requests (503 beyond), 15 s idle time per connection, API answers of at
  most 32 MB, depth and row caps from the query library. There is no per-query time limit (the SQL path is bounded by its caps; `read_sql`, which has one, is not exposed).
* Secrets: the query library redacts credential-looking strings in every result; the page and the API add nothing.

## `mcp/mcp.json`

```json
{"mcpServers": {"legacy-graph": {"command": "legacy-graph", "args": ["mcp", "--out", "<output.dir>", "--require-version", "0.1.0"]}}}
```

The standard shape that Claude Code, Claude Desktop and similar clients read. The output directory is absolute; no environment and no secret. `--require-version` makes
the server refuse to start under another version of the tool than the one the graph was built with (the "pinned package" of the risk table; the package is not published,
so a version pin in a package-manager command would have nothing to resolve).

## Verification

* Python (`tests/unit/test_viewer_*.py`, `tests/e2e/test_viewer_lineage.py`): the server on an ephemeral port, API parity with the MCP tools, trust defaults, caps,
  evidence, hostile text, traversal attempts, Host, Origin, CSP, methods, limits, schema refusal (at start and while serving), rebuild pickup, vendor manifest.
* Exit evidence (`tests/e2e/test_viewer_lineage.py`): on the baseline fixture graph built by the real adapters, the API is called the way the Lineage view calls it and a
  table is traced to its callers with cited evidence: `dbo.Orders` <- `usp_SaveOrder` (WRITES) <- iBATIS `Orders.SaveOrder` (MAPS_TO) <- `OrderRepository.Save` (CALLS)
  <- `OrderService.Place` <- `OrderController.Post`; every edge cites a real line of the fixture repository.
* JavaScript (`tests/js/`, run by `node --test`, also from pytest when Node is present).
* Not part of CI: a real browser. The page was rendered by hand in headless Chrome (see the Phase 6b section of the design document for what was and was not looked at).

## Limits

* No browser test runs in CI; layout quality and interaction (clicks, double-clicks, collapse and expand) are not covered by automated tests.
* The viewer is a local tool: one user, no authentication, no TLS. Do not bind it to a shared network.
* The Explorer's hierarchy lists files that no project contains under their repository; databases appear at the top level when no solution owns them.
* Lineage follows the default flow relationships of `impact_of`/`trace_path` (code and data flow, not containment or project references) unless `rels` is given through the API.
* Column-level lineage is as good as the adapters' column edges (the T-SQL adapter records reads and writes at table level); the page says so for a column with no edges.
* The canvas caps (1,500 nodes in the Explorer, 600 in Lineage; 400 from the API) mean a large neighbourhood is shown partly and marked, never silently cut.
* A zero-install static mode (sql.js) is still a later option (section 9.6 of the design document).
