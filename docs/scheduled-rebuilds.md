# Scheduled rebuilds

The supported way to keep the graph current is a **full rebuild on a schedule**, usually nightly. There is no incremental update: a build always reads everything. The decision and the measurements
behind it are in [../designs/rebuild-performance.md](../designs/rebuild-performance.md); the cost on the real repository is unknown until it is run once.

This page shows how to run a rebuild unattended without harming whoever is using the graph, and how a script can tell whether the rebuild changed anything.

## What a rebuild does to a running viewer or agent

A build writes the new database in a staging area under `work/stage/` and verifies it there (`integrity_check`, `foreign_key_check`, row counts, full-text index, content hash). Only then does it
publish: the database is moved over the old one in a single step, then the reports directory, then `manifest.json`.

- **While the build runs**, `legacy-graph serve` and `legacy-graph mcp` keep answering from the **previous** database. Nothing they read has been touched.
- **At the swap**, the next request sees the new database. Both servers open the file for each request and close it again, so they need no restart: the viewer notices the new content hash and offers to
  reload, the MCP server rebuilds its in-memory structure when the hash changes, and a pagination cursor from before the swap is refused with a message asking to repeat the query.
  A request is answered entirely from the old database or entirely from the new one, never a mix (a test polls the viewer's health endpoint continuously through a rebuild: every answer is HTTP 200 and carries the old or the new content hash, and a mid-build request still sees the old one).
- **If the build fails** (an adapter fails or times out, verification fails, anything raises), the previous `db/codegraph.sqlite`, `reports/` and `manifest.json` are **byte for byte untouched**, the command
  exits 1 and prints `build failed: ...`. Only `work/` differs (the failed run's intermediates and adapter logs, useful for diagnosis). The first build into an empty output directory that fails
  leaves no database at all.
- **On Windows** a file that another program has open cannot be replaced. The servers hold the database open only for the length of a request, so the swap retries for a few seconds; if a program (a database
  browser, a long query) still has it open, the build fails with `cannot replace database ...: ... The previous database was left in place and the new one was not published; close the program and build again.`
  and the old database keeps being served.
- **Not covered:** the tool does not lock the output directory. Never run two builds (or a build and `llm apply`) on the same `output.dir` at the same time: they share `work/`. The recipes below guard against it.
  Between the database swap and the manifest write (milliseconds) `legacy-graph status` can report that the two do not belong together; run it again.
- `serve --immutable` and `mcp --immutable` promise SQLite that the file never changes: do not use them on a directory that is rebuilt.

## `legacy-graph status`

```
legacy-graph status --out /path/to/output          # or --config config.json
legacy-graph status --out /path/to/output --json
```

Read-only: it reads `manifest.json`, opens the database read-only for a moment, and writes nothing. Exit code **0**: the output holds a complete build whose database and manifest belong together. Exit code
**2**: there is no output directory, no manifest, the manifest is not one this tool wrote, the database is missing, unreadable, from another schema version, or does not match the manifest (content hash,
node and edge counts); the reason is printed to stderr (with `--json`, also as `{"status": "error", "reason": ...}` on stdout).

```
output: /graph/output
status: ok
built_at: 2026-11-25T13:49:10Z
tool_version: 0.1.0
schema_version: 1
nodes: 10
edges: 8
files: 2
unresolved: 2
parse_errors: 0
rejected: 0
database: db/codegraph.sqlite (147456 bytes)
content_hash: 87f228e9769ebc3c32a697013a2c4382a64bcc3f7d70e587199f31f664d6db2d
repository shop: ref -, commit -
```

`--json` prints the same as one object (`status`, `output_dir`, `built_at`, `tool_version`, `schema_version`, `content_hash`, `db_path`, `db_size_bytes`, `counts`, `repositories`, `llm`).

## Did the rebuild change anything?

`manifest.json` holds `db.content_hash`: a SHA-256 over every data row of the database (files with their content hashes, nodes, edges, unresolved references, parse errors, in a fixed order). It does **not** include
the build time or the tool version string. So:

- the same sources, the same configuration and the same tool give the **same hash**, byte for byte, on any machine (tests build twice and compare; the same hash was seen when the same sample was built into two folders);
- any change to the content of an indexed file, or to what an adapter extracts from it, gives a different one;
- `built_at` changes on every build, and a repository `commit` can change without the hash changing (a commit that touches nothing indexed). **Compare `content_hash`, not `built_at` and not the commit.**

A job compares the hash before and after the build and skips the downstream work (publishing, notifying, copying the database) when it is unchanged. The scripts below do exactly that; by hand:

```
before=$(legacy-graph status --out output | sed -n 's/^content_hash: //p')
legacy-graph build --config config.json
after=$(legacy-graph status --out output | sed -n 's/^content_hash: //p')
[ "$before" = "$after" ] && echo unchanged
```

(On the very first run `status` exits 2 and `before` is empty, which counts as changed.) Upgrading the tool to a version whose adapters extract more or differently changes the hash although the sources did not:
that is correct, the graph did change.

## Recipes

All of them run the same three steps: a lock against overlapping runs, `legacy-graph build`, a content-hash comparison. A failed build makes the job fail (exit code 1) and leaves yesterday's graph in place. They live in
[examples/](examples/); the shell script is exercised by the test suite, the PowerShell and the GitHub Actions files are **not** (they have never been run: try them by hand once).

### cron (Linux, macOS)

[examples/nightly-rebuild.sh](examples/nightly-rebuild.sh) takes the configuration file and, optionally, a command to run only when the graph changed. [examples/crontab.example](examples/crontab.example):

```
LEGACY_GRAPH=/opt/graph/.venv/bin/legacy-graph
15 2 * * *  /opt/graph/nightly-rebuild.sh /opt/graph/config.json >> /var/log/legacy-graph-nightly.log 2>&1
```

cron starts jobs with a minimal `PATH`, hence the absolute path in `LEGACY_GRAPH`. The script takes a lock directory (`$LOCKDIR`, default `${TMPDIR:-/tmp}/legacy-graph-nightly.lock`) and skips the run if it exists;
a run killed with `kill -9` leaves it behind: remove it. Exit code 0 means unchanged or rebuilt and the downstream command succeeded; 1 means the build failed.

### Windows Task Scheduler

[examples/nightly-rebuild.ps1](examples/nightly-rebuild.ps1) does the same with a named mutex; [examples/register-nightly-task.ps1](examples/register-nightly-task.ps1) registers it at 02:15 with
"do not start a new instance" (`-MultipleInstances IgnoreNew`), "run when the machine was off" and a four-hour limit. Use absolute paths (a task does not get your `PATH` or your virtual environment), for example
`C:\graph\.venv\Scripts\legacy-graph.exe`. Check the result with `Get-ScheduledTaskInfo -TaskName "legacy-graph nightly rebuild"` (`LastTaskResult` 0 is success).

### GitHub Actions

[examples/github-actions-nightly.yml](examples/github-actions-nightly.yml) is an **example kept outside `.github/workflows`** on purpose: it is not active in this repository. It checks out the tool and the source repositories,
restores the previous output from the cache (for `work/cache` and for the before-hash), rebuilds, compares the hashes, saves the output for the next night and uploads the database as an artifact only when the graph
changed. A `concurrency` group prevents overlapping runs. Weigh the cost first: a private repository's minutes are limited, GitHub-hosted runners have 2 to 4 cores and 7 to 16 GB, codegraph needs 2 to 3 GB at 5,000
files, and the real repository has never been built. A self-hosted runner next to the repositories may be the better home.

## Operating notes

- **Time window.** Measure one cold build on the real repository before choosing the hour. On the open-source corpora (6,700 files) a cold build with codegraph took about 26 to 31 seconds and a warm one about the same
  ([../designs/rebuild-performance.md](../designs/rebuild-performance.md)); the real repository is bigger by an unknown factor. Set `adapters[].timeout_seconds` so that a hung adapter fails the job instead of blocking the next night.
- **Disk.** The output holds the database (39 MB for 48,000 nodes and 120,000 edges), `work/cache` and, during a build, a staged copy of the database and the intermediates. Keep a few times the database size free.
- **Memory.** Peak memory is that of the largest process: codegraph (2 to 3 GB at 5,000 files); everything else stayed under 220 MB on the corpora.
- **Output directory placement.** Keep `output.dir` on a local disk; a network share works but slows the hash cache and the replacement.
- **Review decisions survive.** `llm/` is never deleted by a build; with `llm.enabled` a rebuild replays stored verdicts and approvals ([llm.md](llm.md)).
- **Alerting.** The exit code is the signal: 0 built, 1 build failed, 2 configuration invalid. `legacy-graph status` (exit 2 when the output is incomplete) is a cheap health check to run after the build or from a monitor.
- **A graph nobody rebuilt.** `built_at` in `status` tells how old the graph is. A failed night leaves yesterday's graph, so a monitor should alert on the build's exit code, not only on staleness.
