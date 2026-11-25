# The viewer: `legacy-graph serve`

```
legacy-graph serve --out /path/to/output           # then open http://127.0.0.1:8765/
legacy-graph serve --config config.json            # the same, reading output.dir from the build configuration
```

| Option | Effect |
|---|---|
| `--out DIR` or `--config FILE` | One of the two is required: a built output directory, or the build configuration (its `output.dir` is used). |
| `--host ADDRESS` | Address to bind (default `127.0.0.1`, this machine only). Anything else exposes the graph to the network and prints a warning: **there is no authentication and no TLS**. |
| `--port N` | Port (default `8765`; `0` picks a free one, and the line `serving ... at http://127.0.0.1:<port>/` says which). |
| `--immutable` | Open the database with SQLite's `immutable=1` (for a read-only share). The file must not change while serving: do not combine it with rebuilds. |
| `--open` | Open the page in the default browser. |
| `-v`, `--verbose` | Log one line per request to stderr. |

The server prints `serving <dir> at <url>  (read-only; Ctrl+C to stop)` and runs until interrupted. It is **read-only**: GET and HEAD only, no write path, the database file itself is
never served, and nothing is written except the copy of the viewer files into `<output.dir>/viewer/` (made at start, and only when a file changed, and only into a directory that
carries the `.codegraph-output` marker).

## The views

- **Explorer.** Search (full text), a tree of repository, solution, project, file and symbol (databases: object and column) next to a canvas; click for details, double-click a node to add
  its neighbourhood (40 edges per page; a dashed outline marks a node with more).
- **Lineage.** Pick a table, column, procedure, iBATIS statement, page or type; choose what reaches it (`in`), what it reaches (`out`) or both, and a depth. The page draws a layered
  left-to-right graph, for example table, procedure, iBATIS statement, .NET method, controller. Arrows keep their stored direction.
- **Coverage.** How complete the graph is: counts by technology and label, origin and producer; **per adapter and per technology: nodes, edges, unresolved references by reason**; parse
  failures per adapter; the build report's adapter and linker statistics. How to read it: [coverage-and-unresolved.md](coverage-and-unresolved.md).
- **Edge inspector.** The evidence for one edge: file and line, snippet (when stored), producer, evidence class, confidence, model and prompt version for LLM edges, and whether the edge
  passes the current filters.

The filter bar mirrors the MCP trust controls with the same defaults (`min_confidence` 0.8, no `llm` evidence, no vendor code, no `LIKELY_*`); the canvas exports as Graphviz DOT or a Mermaid flowchart.
Deep links: `#view=lineage&node=<id>&direction=in&depth=3`, `#view=explorer&node=<id>`, `#view=inspector&edge=<id>`, `#view=coverage`.

## While a rebuild runs

The server opens the database for each request and closes it again. During a rebuild it keeps answering from the previous database, then switches to the new one without a restart: the
page notices the new content hash and offers to reload. If the database is replaced by one with another schema version, every `/api/*` answer is HTTP 503 with the reason and the page
shows it. See [scheduled-rebuilds.md](scheduled-rebuilds.md).

## Notes

- Everything shown from your repositories (names, paths, snippets) is rendered as text, and the page is served with a strict Content-Security-Policy. No library is loaded from the network.
- No browser test runs in CI: the interactive behaviour (layouts, clicks, expand and collapse) was looked at by hand in headless Chrome, not tested automatically.
- JSON API, endpoints, limits and security details: [../designs/viewer.md](../designs/viewer.md).
