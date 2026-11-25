# The MCP server: `legacy-graph mcp`

```
legacy-graph mcp --out /path/to/output          # a built output directory; no repositories needed
legacy-graph mcp --config config.json           # reads output.dir from the build configuration
```

| Option | Effect |
|---|---|
| `--out DIR` or `--config FILE` | One of the two is required. |
| `--immutable` | Open the database with `immutable=1` (a read-only share; the file must not change while serving). |
| `--require-version X` | Refuse to start (exit code 2) unless the installed `legacy-graph` is exactly version `X`. `mcp/mcp.json` carries it so a graph built by one version is not served by another. |

The server speaks the Model Context Protocol over **stdio** (newline-delimited JSON-RPC 2.0; stdout carries protocol messages only, messages for humans go to stderr). It is a client's
job to start it: you do not run it in a terminal. It is **read-only**: it opens the database with `mode=ro` for each call and closes it again, it never writes a file, and it refuses a
database with another `application_id` or schema version. Protocol versions 2025-06-18, 2025-03-26 and 2024-11-05 are accepted. It also offers two resources (`graph://schema`, `graph://id-rules`)
and two prompts (`impact_analysis`, `trace_request`).

## Register it in an MCP client

Every build writes `<output.dir>/mcp/mcp.json`, in the standard `mcpServers` shape:

```json
{
  "mcpServers": {
    "legacy-graph": {
      "command": "legacy-graph",
      "args": ["mcp", "--out", "/path/to/output", "--require-version", "0.1.0"]
    }
  }
}
```

Copy the `legacy-graph` entry into your client's MCP configuration (Claude Code reads a project-level `.mcp.json`; Claude Desktop reads `claude_desktop_config.json`; other clients use the same
`mcpServers` shape). The output directory is an absolute path, and the file holds no secret and no environment. Two things to adjust:

- `command` is looked up on the client's `PATH`. If you installed into a virtual environment that the client does not activate, replace it with the full path (`/opt/graph/.venv/bin/legacy-graph`, or
  `C:\graph\.venv\Scripts\legacy-graph.exe`).
- `--require-version` pins the version the graph was built with. After upgrading the tool, rebuild (or remove the pin).

Not verified here: the clients' own behaviour. The server is tested over real pipes with a hand-written client (`tests/unit/test_mcp_server.py`), not inside Claude Code or Claude Desktop.

To check by hand that the server starts and answers, send it two lines on standard input:

```
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}' \
               '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | legacy-graph mcp --out /path/to/output
```

## The 17 tools

All are read-only. A name you give (`dbo.Orders`, `usp_SaveOrder`, an iBATIS id) is resolved to a canonical node id; an ambiguous name returns the candidates and is **never guessed**. Results are capped and
paged (`limit`, `next_cursor`, `truncated`), every result states the filters it applied, and an empty result carries a note saying that it is not proof of absence.

| Group | Tool | Use it to |
|---|---|---|
| Orientation | `get_schema` | List node labels with id prefixes, relationship types with allowed endpoints, evidence classes, origins, id rules, the default relationship set of each tool and the SQL views. |
| | `graph_stats` | Counts of nodes and edges by label, relationship, evidence class, producer and confidence band, plus coverage: files by origin, parse failures and unresolved references per producer. Judge completeness before trusting a negative answer. |
| | `list_scopes` | Repositories, solutions, projects (with member counts) and SQL databases (with object counts). |
| Discovery | `search_nodes` | Full-text search on names and ids, filtered by label, repo or solution. |
| | `get_node` | Everything stored about one node, a per-relationship count of its edges (and how many the filters hide), its unresolved references and, for files, parse errors. |
| | `resolve_name` | Turn a name or alias into canonical ids: `ok`, `ambiguous` (candidates listed, none preferred) or `not_found`. |
| Traversal | `callers_of` | Who calls, executes or instantiates a node (transitively with `depth`, at most 12). |
| | `callees_of` | What a node calls, executes or instantiates. |
| | `dependencies_of` | What a project, assembly, database or service depends on. |
| | `dependents_of` | What depends on it. |
| | `neighbors` | One hop in either direction, optionally limited to some relationship types. |
| | `trace_path` | The shortest path(s) between two nodes, each edge with its evidence. |
| Domain analysis | `impact_of` | The blast radius of changing a table, column, view, procedure, type, method or setting, grouped by solution and kind. |
| | `table_usage` | Who reads and writes a table, view or column, and for each accessor the call chains up to the code that triggers it. A chain ends at a root: a node with no known caller, which may or may not be an entry point. |
| | `where_used_ibatis` | For an iBATIS statement: the SQL objects it maps to and the application callers. |
| Provenance | `explain_edge` | The evidence of one edge: file, line, snippet, producer, evidence class, confidence, and whether it passes the current filters. |
| | `read_sql` | The escape hatch: one `SELECT` or `WITH` on a read-only connection with an authorizer, a row limit (200 by default, 2,000 at most) and a time limit (5 s by default, 30 s at most). |

`trace_request` (an ASP page or service operation traced to tables) is named in the design but **not built**; there are 17 tools, not 18.

## Trust filters

Tools that take all five filters: `get_node`, `callers_of`, `callees_of`, `dependencies_of`, `dependents_of`, `neighbors`, `trace_path`, `impact_of`, `table_usage`, `where_used_ibatis`, `explain_edge`.
`search_nodes` takes only `include_vendor` and `origins`; `get_schema`, `graph_stats`, `list_scopes`, `resolve_name` and `read_sql` take none (`read_sql` sees the whole database: its guard is the read-only connection, not these filters).
They exist so that an answer is not polluted by third-party code or by guesses, and **every result states the filters applied**.

| Filter | Default | Effect |
|---|---|---|
| `min_confidence` | `0.8` | Ignore edges below this confidence. Lower it (for example 0.5) to see dynamic-SQL and heuristic edges. |
| `evidence_classes` | all except `llm` | Only follow these kinds of evidence: `parser`, `codegraph`, `regex`, `config`, `structural`, `llm`. |
| `include_vendor` | `false` | Include nodes whose origin is `vendor` (third-party code). Generated and demo code are kept, because generated data-access code is part of real call chains. |
| `include_likely` | `false` | Include `LIKELY_*` relationships and `llm` evidence (the cross-solution linker, [llm.md](llm.md)). |
| `origins` | none | Allowed node origins (`first-party`, `generated`, `demo`, `vendor`); overrides `include_vendor`. |

A node the caller names is always usable as a start, with a note when its origin is excluded; the filters apply to everything reached. Every edge carries file, line, snippet (when stored), producer, evidence
class and confidence so an answer can be cited, and every string in a result passes a redactor for credentials and connection strings (a second lock: adapters should never store them).

## While a rebuild runs

Because no file is held open between calls, a rebuild can replace the database at any time (also on Windows); the next call sees the new graph and the in-memory structure is rebuilt when the
content hash changes. A long-running agent session needs no restart. Cursors (`next_cursor`) are tied to a content hash: a cursor from before a rebuild is refused with a message asking to repeat the query.
See [scheduled-rebuilds.md](scheduled-rebuilds.md).

## What is not known

How well an agent picks among these tools is **not measured**: the 32-question baseline ([../designs/agent-baseline.md](../designs/agent-baseline.md)) checks that the right tool, called with the right arguments,
returns cited evidence; it does not put a language model in the loop. Tuning the tools from a model run is still open ([limits.md](limits.md)).
