# legacy-graph user guide

`legacy-graph` reads one or more source repositories (SQL Server, .NET, classic ASP and VB6, iBATIS, web markup, build and pipeline files) and writes **one SQLite file**
that holds the code graph: what calls what, what reads and writes which table, what includes what, each fact with the file and line it was read from, which tool
read it and how confident that tool is. On top of that file sit an MCP server for AI agents, a local web viewer and a few reports.

Everything in this guide was checked against the code or by running the command; `tests/unit/test_docs.py` fails when a documented subcommand, flag, configuration key
or MCP tool no longer exists, or when a link in the README or in these pages is broken. **Nothing here has been measured on the real mono-repo: it has never been run.**
What is known and what is not is on [limits.md](limits.md).

## Start here

1. [Install](install.md): pip, and codegraph through `tools/node`.
2. [Write the configuration file](configuration.md): every key, with an annotated example.
3. [Build the graph and read the output folder](build.md): `legacy-graph build`, what lands in `output.dir`, exit codes.
4. [Read the coverage and unresolved reports](coverage-and-unresolved.md): how to judge a build before trusting it.
5. Use the graph: [the viewer](serve.md) (`legacy-graph serve`) or [an AI agent through MCP](mcp.md) (`legacy-graph mcp`, 17 tools).

## Operate it

- [Scheduled rebuilds](scheduled-rebuilds.md): cron, Windows Task Scheduler and GitHub Actions recipes, `legacy-graph status`, how a script tells whether a rebuild changed anything.
- [Troubleshooting](troubleshooting.md): every message the command line can print, with the fix.
- [The `llm` command group](llm.md): the cross-solution linker, with provider-agnostic adjudication. **It calls no model unless `llm.live`, both spending caps and the key are all set.**

## Understand it

- [Architecture](architecture.md): the stages of a build and the code that does each.
- [Limits and known gaps](limits.md): the honest residue.
- Design and decisions: [../designs/legacy-code-graph-design-and-plan.md](../designs/legacy-code-graph-design-and-plan.md); measurements: [../designs/rebuild-performance.md](../designs/rebuild-performance.md).

## Commands at a glance

| Command | What it does | Page |
|---|---|---|
| `legacy-graph validate-config --config FILE` | Checks the configuration file and exits. | [configuration.md](configuration.md) |
| `legacy-graph build --config FILE` | Classifies files, runs the adapters, links, loads, verifies, writes the reports. | [build.md](build.md) |
| `legacy-graph status (--config FILE or --out DIR)` | Read-only summary of a built output; exit code 2 when it is missing or inconsistent. | [scheduled-rebuilds.md](scheduled-rebuilds.md) |
| `legacy-graph serve (--config FILE or --out DIR)` | Local web viewer (Explorer, Lineage, Coverage, edge inspector). | [serve.md](serve.md) |
| `legacy-graph mcp (--config FILE or --out DIR)` | MCP server over stdio for an agent. | [mcp.md](mcp.md) |
| `legacy-graph llm ...` | The cross-solution linker (a model is called only behind the live gate). | [llm.md](llm.md) |
