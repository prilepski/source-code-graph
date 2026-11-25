# source-code-graph

Builds one portable code graph (SQLite) across a legacy Microsoft-stack mono-repo, with an MCP server and a viewer on top.
Design and plan: [designs/legacy-code-graph-design-and-plan.md](designs/legacy-code-graph-design-and-plan.md).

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
- Phase 5 (XML, iBATIS, services): built on branch `dev/phase-5`, not tagged yet. The built-in `xml` adapter reads iBATIS/MyBatis maps and configuration, application config (secrets redacted), XSD, XSLT, WSDL and ASMX/SVC; the new link stage connects C# call sites to statements, statements to stored procedures and tables, and endpoints to their classes. Accuracy: [designs/ibatis-accuracy.md](designs/ibatis-accuracy.md).
- Phase 8 (web markup, generators, pipelines): built on branch `dev/phase-8`. The built-in `web` adapter reads Web Forms pages and controls, Razor views, HTML, style sheets and HTML components (page to code-behind, master page, user controls, partial views, scripts, style sheets), the `web` linker ties pages and views to their .NET types, handlers and controllers, the `generators` adapter reads T4 and CodeSmith templates and what they generate, and the `pipeline` adapter reads PowerShell, batch and CI YAML for build and deployment dependencies. Vendor noise is controlled in the classifier. Accuracy: [designs/web-generators-pipelines-accuracy.md](designs/web-generators-pipelines-accuracy.md).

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
| `--dev` / `-Dev` | Also install `requirements-dev.txt`: pytest, and the T-SQL parser bake-off and spike tools. Some of these are not permissively licensed (sqlfluff brings MPL-2.0 packages), which is why they are never part of the default install. |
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
```

`{"builtin": "project-build"}` runs the adapter shipped with this package (as `python -I -m legacy_graph.adapters.project_build`, so nothing in
the repository being read can shadow a Python module). It uses the classifier's file list, so membership edges only point at files that
are graph nodes, and projects inherit the origin (first-party, vendor, ...) of their file. Anything it cannot resolve (a file a project lists
that is not on disk, an MSBuild variable, a path outside the repository, an unsupported project type) is listed in the `unresolved` table
instead of being guessed.

`{"builtin": "tsql"}` reads the `.sql` files. It takes the database of a file from the SSDT project that lists it, keeps a content-hash cache in
`work/cache/tsql`, uses all cores, and writes `stats.json` (parse and fallback rate, dynamic SQL, resolution), which appears in `reports/coverage.md`.
References to objects the repository does not define are never turned into edges: system objects are counted, the rest is listed in `unresolved`.
sqlfluff is an optional second opinion (`pip install -e ".[tsql-parser]"` or `install.py --with-tsql-parser`): it is MIT-licensed but depends on two
MPL-2.0 packages, so it is not installed by default; without it the adapter runs on its own token scanner and says so in its statistics.

`{"builtin": "codegraph"}` needs codegraph (`python install.py --with-codegraph`, Node.js 18+) and should come after `project-build`, which gives it the assembly names
and the project references. It indexes only first-party, generated and demo `.cs`, `.vb` and `.js` files, in a copy of them under `work/`: the repository is never
written to, telemetry and every other network feature of codegraph are switched off, and codegraph's own database is read and discarded. Plan for 2.6 to 3.2 GB of
memory at about 5,000 files (codegraph's own).

`{"builtin": "web"}`, `{"builtin": "generators"}` and `{"builtin": "pipeline"}` (Phase 8) read `.aspx`, `.ascx`, `.master`, `.cshtml`, `.htm`, `.html`, `.xhtml`, `.htc`, `.css`, `.less`, `.scss`;
`.tt`, `.ttinclude`, `.cst` and the generator metadata of project files (`LastGenOutput`, `DependentUpon`, CodeSmith `.csp`); `.ps1`, `.psm1`, `.bat`, `.cmd`, `.yml`, `.yaml`. List `project-build` first:
`web` and `generators` use its file membership (the application root of `~/x` is the project directory) and `pipeline` its Solution and Project nodes. The web linker needs the `.NET`
types, so `codegraph` should come before the link stage (it always does). Nothing is evaluated or executed: expressions and variable-built paths are listed in `unresolved`
(`unexpanded_variable`), external URLs are counted by host, templates are not run, YAML is read with a safe loader, and no command line, variable value or secret is stored.
Vendor files (as the classifier decides) are not read; a first-party page that references a vendor script keeps its edge, and the target node is marked `vendor`.

An adapter is any executable that writes `nodes.jsonl` and `edges.jsonl` (and optionally `errors.jsonl`, `unresolved.jsonl`) into the
`{out_dir}` it is given; the record format is in section 5 of the design doc. A non-zero exit code fails the build.

## Development

```
./install.sh --dev                      # or: pip install -e . -r requirements-dev.txt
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
