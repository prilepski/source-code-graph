# Install

You need Python 3.10 or newer (3.12 is what the development machine uses). Windows, macOS and Linux are supported; CI runs Linux and Windows on Python 3.10 and 3.12,
and macOS only by a manual run. `legacy-graph` is **not published** to a package index: you install it from a clone of this repository.

## The short way: the installer

```
./install.sh                          # macOS / Linux
powershell -ExecutionPolicy Bypass -File .\install.ps1      # Windows
```

The script checks for Python 3.10+ (and offers to install it with your package manager), then runs `install.py`, which creates `.venv` in the clone and installs
`legacy-graph` with its production dependencies only (PyYAML and numpy). Add `--with-codegraph` (`-WithCodegraph` on Windows) to also install codegraph, `--check` to see
what is present without changing anything, `--dry-run` to see the steps. Nothing system-wide is installed without asking. The options are listed in the
[README](../README.md#install) and by `python install.py --help`.

Then activate the environment (`source .venv/bin/activate`, or `.venv\Scripts\Activate.ps1` on Windows) and check:

```
legacy-graph --version
```

## By hand: pip

```
python -m venv .venv
.venv/bin/pip install -e .            # Windows: .venv\Scripts\pip install -e .
```

`-e` (editable) is the recommended way for now, for one reason beyond convenience: codegraph is looked for in `tools/node` **next to the package source**, which an
editable install keeps and a regular `pip install .` does not (see below).

Runtime dependencies are PyYAML and numpy, nothing else; no network is used at run time. Dependency licenses are checked by a test on every CI run.

## codegraph (.NET and JavaScript call graphs)

The `codegraph` adapter reads C#, VB.NET and JavaScript through [codegraph](https://github.com/colbymchenry/codegraph) 1.6.2 (MIT), which needs Node.js 18 or newer. The version is
pinned in `tools/node/package.json` and its lockfile has integrity hashes. Install it with the installer (`./install.sh --with-codegraph`), or by hand:

```
cd tools/node
npm ci --ignore-scripts --no-audit --no-fund
```

`--ignore-scripts` is deliberate: nothing downloaded is executed during installation. The adapter finds codegraph in this order: `$LEGACY_GRAPH_CODEGRAPH`, then
`tools/node/node_modules/.bin/codegraph` above the package source, then `codegraph` on `PATH`. With a regular (non-editable) `pip install .` the package lives in
`site-packages`, there is no `tools/node` above it, so set `LEGACY_GRAPH_CODEGRAPH` to the full path of the executable.
The adapter runs codegraph on a copy of the sources inside `work/`, with telemetry, the update check and the daemon switched off, and never writes into your repositories. Plan for
**2.6 to 3.2 GB of memory at about 5,000 files** (measured on open-source corpora: [../designs/rebuild-performance.md](../designs/rebuild-performance.md)).

If codegraph is missing, the build stops with `adapter 'codegraph' failed ...` and the line `codegraph is not installed. Run python install.py --with-codegraph ...`;
leave the `codegraph` adapter out of the configuration to build without .NET and JavaScript calls ([troubleshooting](troubleshooting.md)).

## Optional extras

| Extra | What for | How |
|---|---|---|
| sqlfluff | A second opinion for the T-SQL adapter (`evidence_class` parser instead of only the token scanner). MIT, but it pulls two MPL-2.0 packages, which is why it is never installed by default. Without it the adapter runs on its own scanner and says so in the coverage report. | `pip install -e ".[tsql-parser]"` or `install.py --with-tsql-parser` |
| ANTLR | Only for the Phase 0 grammar checks; not needed by any command here. | `install.py --with-antlr` (needs Java 11+) |
| Development tools | pytest and the test and benchmark tools. | `./install.sh --dev` or `pip install -e . -r requirements-dev.txt` |

## Check the installation

```
legacy-graph --version
python install.py --check
```

The second command lists Python, `venv` support, SQLite with FTS5 (the database needs it), Node.js, Java and codegraph, and says which are missing. If your Python's SQLite was
built without FTS5, `build` stops with `this Python's SQLite ... was built without FTS5` ([troubleshooting](troubleshooting.md)).
