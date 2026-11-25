# Troubleshooting

Every message the command line can print, with what it means and what to do. In the first column `...` stands for text that varies (a path, a number, a name); the rest is verbatim, and a test checks
that each message still exists in the code. Exit codes: **0** success, **1** the work failed, **2** the configuration is invalid (or `status` found nothing usable, or `mcp --require-version` did not match).

Two general rules. A failed `build` leaves the previous database, reports and manifest untouched ([scheduled-rebuilds.md](scheduled-rebuilds.md)). A Python traceback (instead of one of the lines below)
is an unexpected failure: a full disk, a permission error inside `output.dir`, or a bug. Fix the environment, or report the traceback.

## Configuration errors (exit code 2)

`validate-config` and every command that takes `--config` print all problems at once under `invalid configuration:`, one per line, each prefixed by its JSON path (`$.output.dir`, `$.repositories[0].path`).
The keys and their rules are in [configuration.md](configuration.md).

| Message | Meaning and fix |
|---|---|
| `$: configuration file not found: ...` | The `--config` path does not exist. Check the path and the working directory. |
| `$: ... is not valid JSON: ...` | Plain JSON only: no comments, no trailing commas, double quotes. The line and column are given. `examples/config.annotated.jsonc` has comments and must not be used as is. |
| `$: the configuration must be a JSON object` | The file holds a list or a value instead of `{ ... }`. |
| `$: unknown key '...' (allowed: ...)` | A misspelt or unsupported key (also `$.output`, `$.repositories[0]`, `$.adapters[0]`, `$.classification`, `$.llm`). The allowed keys are listed in the message. |
| `$.version: must be ..., got ...` | Set `"version": 1`; it is the only value accepted. |
| `$.output: required object with a 'dir'` | Add `"output": {"dir": "..."}`. |
| `$.output.dir: required, a path (absolute, or relative to the config file)` | `output.dir` is missing or empty. |
| `...: must be true or false` | A flag (`output.include_snippets`, `output.keep_intermediate`, `llm.enabled`, `llm.record`, `llm.include_snippets`, `llm.include_vendor`) holds something else; use `true` or `false` without quotes. |
| `$.classification: must be an object` | `classification` is a `{ ... }` (or left out). An entry of `repositories` or `adapters` that is not a `{ ... }` gets a message of the same form with its own path. |
| `$.llm: must be an object` | `llm` is a `{ ... }` (or left out). |
| `$.llm: unknown key '...' (allowed: ...)` | A misspelt `llm` key; the allowed ones are listed in the message and in [configuration.md](configuration.md#llm). |
| `$.repositories: required, a non-empty list` | List at least one repository. |
| `.name: required; lowercase letters, digits, '_' and '-' (start with a letter or digit)` | A repository name must match `[a-z0-9][a-z0-9_-]*`. Rename it (it prefixes every node id). |
| `.name: duplicate repository name '...'` | Names are unique. |
| `.path: required` | Every repository needs a `path`. |
| `.ref: must be a string` | `ref` is a label such as `"main"`. |
| `.scopes: must be a non-empty list of strings` | Give `["all"]` or a list of names, or leave `scopes` out. |
| `.path: not a directory: ...` | The repository folder does not exist (relative paths resolve against the configuration file's folder, not the working directory). |
| `.path: same directory as repository '...'` | Two entries point at one folder. |
| `$.output.dir: repository '...' is inside the output directory (...)` | The full text continues `(path); the output directory may be inside a repository, not the other way round`. Choose an output folder that does not contain a repository. |
| `$.adapters: must be a list` | `adapters` is a list of `{ ... }` entries (or left out). |
| `...: give either 'builtin' or 'command', not both` | An adapter entry has both. |
| `.builtin: unknown adapter ... (available: ...)` | Use one of the listed names. |
| `.name: required; lowercase letters, digits, '_' and '-'` | An adapter with `command` needs a `name`. |
| `.name: duplicate adapter name '...'` | Give the second one another `name`. |
| `.command: required, a non-empty list of strings (no shell)` | `command` is a JSON list, not a shell string. |
| `.command: unknown placeholder(s) ...` | Only `{repo_name}`, `{repo_path}`, `{out_dir}`, `{work_dir}`, `{scope}` are allowed; double a literal brace (`{{`). |
| `.command: bad placeholder syntax in ...` | An unbalanced `{` or `}` in a command part; double a literal brace. |
| `.repos: must be a list of repository names` | `adapters[].repos` is a list of names from `repositories`. |
| `.timeout_seconds: must be a positive integer` | Seconds, at least 1. |
| `.repos: unknown repository '...'` | The adapter's `repos` names a repository that is not in `repositories`. |
| `$.classification.rules[...]: needs 'origin' (one of ...) and 'path_glob' (string)` | A rule needs both. |
| `$.classification.ignore_globs: must be a list of strings` | A list of glob strings. |
| `$.llm.provider: must be one of ...` | Use `none`, `mock` or `replay`: there is no real provider (the message continues `(a real provider is not built; see designs/llm-linker.md), got ...`). |
| `$.llm.model: must be a non-empty string (the pinned model name)` | Give a name, or leave `llm.model` out. |
| `$.llm.cassette: must be a path string` | A path, or leave it out. |
| `$.llm.low_specificity_names: must be a list of strings` | A list of names. |
| `...: must be ... between ... and ...` | A numeric `llm` key (`$.llm.threshold: must be a number between 0.0 and 1.0`, or an integer) is out of range; the ranges are in [configuration.md](configuration.md#llm). |

## `build` (exit code 1, message starts with `build failed:`)

| Message | Meaning and fix |
|---|---|
| `refusing to write into non-empty directory ...: it has no ... marker, so it was not created by this tool. Use an empty or new directory, or create the marker file yourself if you are sure.` | `output.dir` holds files this tool did not create. Use an empty or new folder, or create an empty file named `.codegraph-output` in it if you are sure. Nothing in it was touched. |
| `output path exists and is not a directory: ...` | `output.dir` is a file. |
| `cannot remove ...: ... If a file in it is open in another program` | On Windows a file in `work/` (or the old viewer files) is open elsewhere. Close the program and build again. |
| `adapter '...' failed on repository '...' (exit code ...):` | An adapter exited with an error; the last lines of its output follow, and the whole log is `work/adapters/<adapter>/<repo>/adapter.log` (kept: `--keep-intermediate` keeps the rest). Fix what it says, or remove the adapter from the configuration. |
| `adapter '...' timed out after ...s on repository '...'` | Raise `adapters[].timeout_seconds` (default 3600), or find out why it hangs. |
| `adapter '...' could not be started (...)` | The executable in `command` does not exist or is not executable; use an absolute path. |
| `codegraph is not installed. Run python install.py --with-codegraph (needs Node.js 18+), or pass --codegraph PATH.` | Shown in an `adapter 'codegraph' failed` message. Install codegraph ([install.md](install.md)), set `LEGACY_GRAPH_CODEGRAPH` to its path, or remove the `codegraph` adapter. |
| `codegraph adapter: ...` | The prefix of the message a failing built-in adapter prints (`project-build: ...`, `tsql: ...`, `xml: ...`, `vb6-asp: ...`, `web: ...`, `generators: ...`, `pipeline: ...` likewise); it appears inside `adapter '...' failed`. |
| `codegraph failed (exit ...):` | codegraph itself failed; its last lines follow. A rare native crash was seen once on a Windows CI run and passed on rerun; retry, and check memory (it needs 2 to 3 GB at 5,000 files). |
| `codegraph did not finish within ... s` | Raise `adapters[].timeout_seconds`, or give the machine more memory and CPU. |
| `this Python's SQLite (...) was built without FTS5, which legacy-graph needs:` | Use a Python whose SQLite has FTS5 (the python.org, Homebrew and distribution builds do); `python install.py --check` tells. |
| `verification failed; the new database was discarded and the previous one (if any) was left untouched:` | A gate failed (integrity, foreign keys, row counts, full-text index, content hash); the problems are listed below it. This is a bug: keep the output of the run and report it. |
| `cannot replace ... ...: ... A program has it open (a database browser, a long query). The previous ... was left in place and the new one was not published; close the program and build again.` | Windows: another program has `db/codegraph.sqlite` open. Close it (a database browser, a long query) and run the build again; the old graph is still served. |
| `cannot replace ... ...: ... The previous ... was left in place.` | The same for the reports directory, for another reason (permissions, a locked file). |

After a build, `see .../reports/rejected.jsonl` on stderr is not an error: some records were rejected ([coverage-and-unresolved.md](coverage-and-unresolved.md)).

## `mcp`, `serve` and `status`

| Message | Meaning and fix |
|---|---|
| `cannot serve: this is legacy-graph ..., but version ... was required (mcp/mcp.json pins the version the graph was built with)` | Exit 2. The installed tool is not the version in `--require-version` (from `mcp/mcp.json`). Rebuild with the installed version, install the required one, or drop the pin. |
| `cannot serve: ... no database at ...; run legacy-graph build first` | `--out` is not a built output directory (or the build never succeeded). |
| `... is not a legacy-graph database (application_id ...)` | The file is some other SQLite database. |
| `... has schema version ...; this tool supports version ...` | The graph was built by an incompatible tool version. Rebuild. |
| `... is not a readable legacy-graph database: ...` | The file is damaged or not SQLite. Rebuild; keep the damaged file if you want it investigated. |
| `... has no ... marker: it is not an output directory of this tool, so the viewer is not copied into it` | `serve --out` points at a folder this tool did not create. |
| `cannot serve: ... (host '...', port ...)` | The address is in use or not allowed (`Address already in use`: choose another `--port`, or `--port 0`). |
| `WARNING: bound to ...: anyone who can reach this address can read the graph (source paths, snippets, structure). There is no authentication.` | `--host` is not a loopback address. There is no TLS either; bind to `127.0.0.1`. |
| `serving ... at ...  (read-only; Ctrl+C to stop)` | Not an error: the viewer is up, at the address shown. |
| `status: ... no output directory at ...` | Exit 2. The folder does not exist. |
| `status: ... no manifest.json in ...: nothing has been built here (run legacy-graph build)` | Exit 2. Run `legacy-graph build`. |
| `... is not readable JSON: ...` | Exit 2. `manifest.json` is damaged. Rebuild. |
| `is not a manifest written by legacy-graph (a required field is missing); rebuild` | Exit 2. The manifest is incomplete or from an incompatible tool. |
| `... names a database outside the output directory (...); refusing to open it` | Exit 2. The manifest was edited. |
| `the manifest names ... but that file is missing: the output directory is incomplete; rebuild` | Exit 2. Someone deleted `db/codegraph.sqlite`. |
| `... cannot be read as a legacy-graph database: ...` | Exit 2. The file is damaged, or from another schema version. Rebuild. |
| `the database and manifest.json do not belong together (different content hash): one of the files was replaced; rebuild` | Exit 2. Also shown for a moment while a build publishes: run it again. |
| `the database holds ... nodes and ... edges but the manifest says ...; rebuild` | Exit 2. A truncated or replaced database. |

In a browser, the viewer answers a request whose `Host` or `Origin` it does not expect with HTTP 403 (DNS-rebinding and cross-site protection): open `http://127.0.0.1:<port>/`, not a name that resolves to it.
A 503 with `"kind": "database"` means the database was replaced by an incompatible one while the viewer ran; the message says why.

## MCP tool errors

A tool call that is wrong returns an error result (`isError`) with one of these; `not_found` and `ambiguous` are answers, not errors.

| Message | Meaning and fix |
|---|---|
| `unknown argument(s) ... for ...; accepted: ...` | A tool was called with an argument it does not have. |
| `unknown label ...; known labels: ...` | Use a label from `get_schema`. |
| `unknown relationship type ...; known types: ...` | Use a relationship type from `get_schema`. |
| `limit must be a positive integer, got ...` | `limit` is at least 1. |
| `invalid cursor` | Pass the `next_cursor` of the previous page of the same query, unchanged. |
| `the cursor does not belong to this database version (it was rebuilt); repeat the query without a cursor` | A rebuild happened between pages. |

## `llm` commands

| Message | Meaning and fix |
|---|---|
| `cannot adjudicate: ... no provider configured; see the decision gate ...` | Exit 1. `llm.provider` is `none`. Only `mock` and `replay` exist ([llm.md](llm.md)). |
| `provider 'replay' needs llm.cassette` | Set `llm.cassette` to a recorded file. |
| `llm ... failed: ... no database at ...; run legacy-graph build first` | Build first; every `llm` command reads the built database. |
| `llm ... failed: ... does not exist; run the previous stage first (extract, candidates, adjudicate)` | Run the stages in order, or `llm run`. |
| `llm ... failed: ... does not exist; run llm extract and llm candidates first` | `llm adjudicate` needs the candidates: run `llm extract`, `llm candidates`, or `llm run`. |
| `select what to decide: --ids, --kind, --family, --bucket, --solution, --min-confidence/--max-confidence, or --all` | `review approve` and `review reject` need a selection. Try `--dry-run`. |
| `cannot replace ...: ... Close any program that has the database open` | `llm apply` could not replace the database (Windows). |
| `invalid label file:` | `llm calibrate`: the labels file has errors, listed under it: each line needs `ref` or the natural key `from`, `kind` and `text`; `true` is a node id or `none`; `labeller` and `labeller_type` are required; `date` is `YYYY-MM-DD`; a reference is labelled once. |
| `: needs 'ref' or the natural key 'from', 'kind' and 'text'` | One of those label errors. |
| `: 'true' must be a node id or 'none'` | One of those label errors. |
| `: 'labeller' is required` | One of those label errors. |
| `: 'labeller_type' must be one of ...` | One of those label errors. |
| `: 'date' must be YYYY-MM-DD` | One of those label errors. |
| `... is labelled twice` | One of those label errors. |

## When nothing matches

- Run with `-v` to see which stage was running: `legacy-graph build --config config.json -v`.
- Keep the intermediates: `--keep-intermediate`, then read `work/adapters/<adapter>/<repo>/adapter.log` and the JSONL next to it.
- `python install.py --check` reports Python, SQLite/FTS5, Node.js and codegraph.
- A viewer page that stays blank: the browser console shows why; the server prints nothing for a page it served. Use `serve -v` to see the requests.
