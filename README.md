# source-code-graph

Builds one portable code graph (SQLite) across a legacy Microsoft-stack mono-repo, with an MCP server and a viewer on top.
Design and plan: [designs/legacy-code-graph-design-and-plan.md](designs/legacy-code-graph-design-and-plan.md).

## Status

Phase 0 (spikes and decisions) is complete: design doc, T-SQL parser evaluation and real-corpus bake-off (`tests/tsql-eval/`),
open-source test corpora with an automatic license gate and fetcher (`tests/corpora/`), and the storage spike (`tests/spikes/`).
Results and decisions: [designs/phase-0-results.md](designs/phase-0-results.md). No product code yet; Phase 1 (foundations) is next.

## Development

```
pip install -r requirements-dev.txt
cd tests && pytest
```

Platform independence is a requirement: everything must run on Windows, macOS and Linux with Python 3.10+ (and Node only
for codegraph). So far the tests have been run on macOS with Python 3.12; Linux, Windows and Python 3.10/3.11 runs are still to
be established in CI (Phase 1).

## How phases work

Work follows the phases in section 11 of the design doc. A phase is finished only when:

1. all tests pass (locally, and in CI once it exists);
2. the code is committed and pushed to `main`;
3. the commit is tagged `phase-<n>`.

The next phase does not start before that.
