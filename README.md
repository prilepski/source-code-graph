# source-code-graph

Builds one portable code graph (SQLite) across a legacy Microsoft-stack mono-repo, with an MCP server and a viewer on top.
Design and plan: [designs/legacy-code-graph-design-and-plan.md](designs/legacy-code-graph-design-and-plan.md).

## Status

Phase 0 (bootstrap): design doc, T-SQL parser evaluation (`tests/tsql-eval/`), open-source test corpora with an automatic
license gate (`tests/corpora/`). No product code yet.

## Development

```
pip install -r requirements-dev.txt
cd tests && pytest
```

Platform independence is a requirement: everything must run on Windows, macOS and Linux with Python 3.10+ (and Node only
for codegraph). So far the tests have been run on macOS with Python 3.9; the 3.10+ and Windows/Linux runs are still to be
established in CI.

## How phases work

Work follows the phases in section 11 of the design doc. A phase is finished only when:

1. all tests pass (locally, and in CI once it exists);
2. the code is committed and pushed to `main`;
3. the commit is tagged `phase-<n>`.

The next phase does not start before that.
