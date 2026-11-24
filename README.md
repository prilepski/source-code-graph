# source-code-graph

Builds one portable code graph (SQLite) across a legacy Microsoft-stack mono-repo, with an MCP server and a viewer on top.
Design and plan: [designs/legacy-code-graph-design-and-plan.md](designs/legacy-code-graph-design-and-plan.md).

## Status

- Phase 0 (spikes and decisions): complete. Results: [designs/phase-0-results.md](designs/phase-0-results.md).
- Phase 1 (foundations): complete. `legacy-graph build` classifies files, runs adapters, merges and validates their output and loads it into
  one SQLite database with reports and a manifest. No real adapters yet; Phase 2 (project/build graph) is next.

## Install

```
./install.sh                          # macOS / Linux
powershell -ExecutionPolicy Bypass -File .\install.ps1      # Windows
```

The script checks for Python 3.10+, offers to install it with your package manager (Homebrew, apt, dnf, zypper, pacman, apk, or winget)
if it is missing, and then runs `install.py`, which creates `.venv` and installs `legacy-graph` with its development and test
dependencies. Nothing system-wide is installed without asking (`--yes` / `-Yes` answers yes for unattended use).

| Option (`install.sh` / `install.ps1`) | Effect |
|---|---|
| `--check` / `-Check` | Report what is present and what is missing; change nothing. |
| `--runtime-only` / `-RuntimeOnly` | Install only what `legacy-graph build` needs. |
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
```

`config.json` lists the repositories to index and the output directory (an absolute path, or relative to the config file; it can be
inside a repository). Example:

```json
{
  "version": 1,
  "output": {"dir": "/path/to/output", "include_snippets": true, "keep_intermediate": false},
  "repositories": [{"name": "aqs", "path": "/path/to/aqs", "ref": "main"}],
  "adapters": [{"name": "tsql", "command": ["python", "my_adapter.py", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}", "--out", "{out_dir}"]}],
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
```

An adapter is any executable that writes `nodes.jsonl` and `edges.jsonl` (and optionally `errors.jsonl`, `unresolved.jsonl`) into the
`{out_dir}` it is given; the record format is in section 5 of the design doc. A non-zero exit code fails the build.

## Development

```
pip install -e . -r requirements-dev.txt
cd tests && pytest
```

Platform independence is a requirement: everything must run on Windows, macOS and Linux with Python 3.10+ (and Node only for codegraph).
CI runs the tests on all three systems with Python 3.10 and 3.12.

## How phases work

Work follows the phases in section 11 of the design doc. A phase is finished only when:

1. all tests pass (locally, and in CI once it exists);
2. the code is committed and pushed to `main`;
3. the commit is tagged `phase-<n>`.

The next phase does not start before that.
