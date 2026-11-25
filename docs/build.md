# Build the graph and read the output folder

```
legacy-graph build --config config.json [--keep-intermediate] [-v]
```

| Option | Effect |
|---|---|
| `--config FILE` | The [configuration file](configuration.md) (required). |
| `--keep-intermediate` | Keep `work/` (the adapters' intermediate JSONL and logs) after a successful build, for this run. The same as `output.keep_intermediate: true`. |
| `-v`, `--verbose` | Log one line per stage and adapter with its time (to stderr). |

A successful build prints one line and exits 0:

```
built /graph/output/db/codegraph.sqlite: 10 nodes, 8 edges, 0 rejected records in 0.4s
```

If records were rejected it also prints `see <output.dir>/reports/rejected.jsonl` to stderr (see [coverage-and-unresolved.md](coverage-and-unresolved.md)). A build is always a **full rebuild**: there is no incremental mode
([designs/rebuild-performance.md](../designs/rebuild-performance.md) explains why). Run it from anywhere: relative paths in the configuration resolve against the configuration file.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Built. |
| 1 | The build failed (an adapter failed or timed out, verification failed, the output directory was refused, a file could not be replaced). The message starts with `build failed:`. **The previous database, reports and manifest are untouched.** |
| 2 | The configuration is invalid (`validate-config` and `build`), or, for `status`, the output is missing or inconsistent. |

## What a build does

1. **Prepare.** Creates `output.dir` (or accepts an empty one, or one with the `.codegraph-output` marker) and removes the intermediates of an earlier run. Nothing else in the folder is touched yet.
2. **Classify.** Walks each repository (never following symbolic links, never entering `.git`, `.svn`, `.hg`, `.vs` or the output directory) and gives every readable text file an
   origin: `first-party`, `vendor`, `generated` or `demo`, with the rule that decided. Binary files are skipped and counted; UTF-16 and UTF-32 text files are recognised.
3. **Adapters.** Each adapter in the configuration runs on each repository, one after the other, as a subprocess.
4. **Assemble.** Merges every adapter's output, validates each record against the schema, merges duplicates, and **rejects** (never repairs) what is invalid, dangling or not allowed.
5. **Link.** Deterministic linkers connect what an adapter could only name: an iBATIS statement id used in code, a SQL name found in a string, a ProgID, a page's code-behind. What they cannot settle stays in `unresolved`.
6. **Load.** Writes the SQLite database in a staging area and verifies it: `integrity_check`, `foreign_key_check`, row counts, full-text index, content hash. Any problem fails the build.
7. **Report and publish.** Writes the reports and the manifest, then replaces the previous database, reports and manifest with the new ones (database first, manifest last).

Nothing is evaluated or executed from the repositories being read, and nothing is written outside `output.dir`.
The step "publish" is what lets a running `serve` or `mcp` keep working during a rebuild, and what makes a failed build harmless: see [scheduled-rebuilds.md](scheduled-rebuilds.md#what-a-rebuild-does-to-a-running-viewer-or-agent).

## The output folder

```
<output.dir>/
  .codegraph-output     marker: the tool refuses to write into other non-empty directories
  manifest.json         what was built: versions, repository commits, counts, database content hash
  db/codegraph.sqlite   the graph: one portable file
  reports/              coverage.json, coverage.md, classification-<repo>.json, classification-review-<repo>.md, rejected.jsonl
  work/                 intermediate JSONL (removed after a successful build unless kept); work/cache survives rebuilds
  viewer/               the static web viewer for `legacy-graph serve`
  mcp/mcp.json          a ready-to-use client configuration for `legacy-graph mcp`
  llm/                  only when the `llm` commands are used: stored verdicts and reviewer decisions (never deleted by a build)
```

Only `output.dir` is ever written. It can be committed, shared or copied: `db/codegraph.sqlite` is a single file (no `-journal`, no `-wal`), opens read-only anywhere SQLite runs,
and records its schema version in `PRAGMA user_version` and an application id so the viewer and the MCP server refuse a file that is not theirs.

### `manifest.json`

```json
{
  "built_at": "2026-11-25T13:49:10Z",
  "counts": {"edges": 8, "files": 2, "nodes": 10, "parse_errors": 0, "rejected": 0, "unresolved": 2},
  "db": {"content_hash": "87f228e9...", "path": "db/codegraph.sqlite", "size_bytes": 147456},
  "manifest_version": 1,
  "mcp": "mcp/mcp.json",
  "options": {"include_snippets": true, "keep_intermediate": false},
  "reports": ["reports/coverage.json", "reports/coverage.md", "reports/rejected.jsonl", "reports/classification-review-shop.md"],
  "repositories": [{"commit": null, "name": "shop", "ref": null}],
  "schema_version": 1,
  "tool": {"name": "legacy-graph", "version": "0.1.0"},
  "viewer": "viewer/index.html"
}
```

`db.content_hash` is a SHA-256 over every data row of the database in a fixed order (it excludes the build time and the tool version string). The **same inputs give the same hash**, so it
is the way to tell whether a rebuild changed anything: [scheduled-rebuilds.md](scheduled-rebuilds.md). `legacy-graph status --out <output.dir>` prints this summary.

### The database

Open it with any SQLite client (`sqlite3 db/codegraph.sqlite`, or Python's `sqlite3` with `?mode=ro`). Two views are made for reading:

```sql
SELECT label, COUNT(*) FROM v_nodes GROUP BY label;                      -- v_nodes: key, label, name, repo, solution, file, line, origin, producer, props
SELECT src_name, rel, dst_name, evidence_class, confidence, file, line   -- v_edges_named: every edge with names, evidence and producer
FROM v_edges_named WHERE rel = 'WRITES';
SELECT u.ref_text, u.kind, f.path, u.line                                -- what could not be linked, and why (kind)
FROM unresolved u LEFT JOIN files f ON f.id = u.file_id;
```

Tables: `nodes`, `edges`, `files`, `unresolved`, `errors` (per-file parse failures), the lookup tables `labels`, `rel_types`, `evidence_classes`, `origins`, `producers`, `repos`,
`solutions`, `models`, the full-text index `nodes_fts`, and `meta`. The same facts are available to agents through [the MCP tools](mcp.md) (`get_schema` lists labels, relationship
types and the views) and to people through [the viewer](serve.md).

## Rebuilding

Run `build` again with the same configuration: the previous graph stays in place until the new one is complete. `work/cache/` makes the second run cheaper (file hashes; the T-SQL
adapter's parse results), but the cost of a rebuild is mostly the adapters, and codegraph has no cache: measured numbers are in
[../designs/rebuild-performance.md](../designs/rebuild-performance.md). To run it every night: [scheduled-rebuilds.md](scheduled-rebuilds.md).
Do not start two builds on the same `output.dir` at once: they would share `work/` (the tool does not lock it).
