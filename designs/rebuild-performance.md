# Rebuild cost and the incremental-indexing decision (Phase 10)

Answers open question 5 of the design document ("is incremental indexing needed in v1, or are nightly full rebuilds acceptable?") with what could be measured **without the real repository**.

**Nothing here was measured on the real mono-repo.** It has never been run. Every number is from the open-source corpora already present on the development machine (`tests/corpora/.cache`, license-gated, nothing
downloaded for this work). Corpora that are not present were not measured. The corpora are smaller than the real repository by an unknown factor, so the numbers are a floor for it, not an estimate.

## Recommendation

**Nightly full rebuilds are acceptable for v1. Do not build incremental indexing now.** Reasons, each from the measurements below:

1. **A full build is cheap at the sizes measured:** 1 to 6 seconds for everything except .NET code, and 26 to 30 seconds with codegraph at 3,200 to 6,700 files (48,000 to 55,000 nodes, 120,000 to 173,000 edges).
2. **What dominates cannot be made incremental by us.** codegraph is 75 to 79% of the wall time and all of the memory (2.0 to 2.9 GB peak, against under 220 MB for everything else). It indexes a whole tree; it has no cache in our adapter and it
   was **as slow on a warm build as on a cold one** (19.7 s cold, 20.9 s warm). An incremental graph update that still has to re-run codegraph for any .NET change saves nothing on the largest part.
3. **The part that grows with bytes already has a cache.** The T-SQL adapter's content-hash cache takes a cold run from 17.7 to 23.4 seconds (sqlfluff installed) to 0.6 to 0.8 seconds warm, and from 1.8 to 0.5 seconds with the token scanner only.
4. **The graph is global, so an incremental update is a correctness risk, not just work.** The linkers resolve names against the whole node set: a table added in one file turns `sql_object_not_found` references in other files into edges; an iBATIS statement renamed
   in one map changes the call sites elsewhere. A build today is a pure function of its inputs, which is what gives the content hash ("same inputs, same hash", used by the scheduled-rebuild scripts), the verification gates and the atomic publish their simplicity. An
   incremental updater would have to reproduce a full rebuild **exactly**, for ever, and be tested against one.
5. **Freshness of "as of last night" is what the owners can have today** with the scheduled rebuild, the atomic swap and the content-hash skip ([../docs/scheduled-rebuilds.md](../docs/scheduled-rebuilds.md)).

**Revisit when** the first cold build on the real repository (a) does not fit the scheduling window (say it takes longer than a couple of hours), or (b) needs more memory than the build machine has (the real repository has a similar number of C# and VB files as Dnn.Platform, so about 3 GB is the
first guess, unmeasured), or (c) someone needs the graph fresher than a day. In that order of preference the next steps would be: cache codegraph's result per project, build only the repositories that changed (the adapters already run per repository), and only then consider updating the
graph itself.

## What was measured and how

`tests/corpora/measure_rebuild.py` (not a test; pytest does not collect it) runs one build per process, so the peak memory is that of one build: `ru_maxrss` of the largest process in the tree (the orchestrator or one adapter; adapters run one after the other, so it is not a sum).
**Cold** = a new output directory. **Warm** = the same output directory again, with `work/cache` (the file-hash cache and the T-SQL parse cache) and nothing else changed. **One file edited** = a copy of the corpus with one file appended to, then a warm build.
Timings are wall-clock seconds for the whole `legacy-graph build`; stage times come from the build itself (`reports/coverage.json`, `seconds`).

Machine: an Apple laptop with 10 cores and 24 GB, macOS (Darwin 25.6), Python 3.12.16, local SSD, node 22. **The machine was not idle:** other work ran on it at the same time (load average about 5 on 10 cores when checked), and the same configuration varied by up to 25% between runs
(Orchard's codegraph took 14.2 to 20.8 s in four runs). Compare stages by order of magnitude, not by the tenth of a second. One run per row of the first table; the second table shows two runs.

sqlfluff (an optional T-SQL parser) **was installed** in the environment of these runs, which is how the development and test environment is set up; a default install has only the token scanner. The rows marked "scanner only" were run with the T-SQL adapter's `--parser off`.

### Cold and warm builds (final code, adapters in the order project-build, tsql, xml, codegraph, web, generators, pipeline as noted)

| Corpus (files read) | Adapters | Graph | Cold | Warm | One file edited | Peak memory (cold) | Dominant stage |
|---|---|---|---|---|---|---|---|
| Dnn.Platform (6,653) | seven (all but vb6-asp), with codegraph | 48,433 nodes, 120,565 edges, 39 MB | 25.7 s | 26.7 s | 29.4 s | 2,902 MB | codegraph 19.7 s of 25.7 |
| Dnn.Platform (6,653) | without codegraph | 6,963 nodes, 13,468 edges, 7 MB | 3.7 s | 3.3 s | 3.4 s | 109 MB | classify 1.3, report 0.8, adapters 1.0 |
| Entity Framework 6 (3,215) | with codegraph | 55,296 nodes, 173,278 edges, 54 MB | 29.8 s | 28.8 s | | 2,692 MB | codegraph 23.6 s of 29.8 |
| Orchard CMS (6,231) | with codegraph | 32,905 nodes, 90,481 edges, 27 MB | 27.7 s | 25.6 s | | 1,956 MB | codegraph 20.8 s of 27.7 |
| SqlBatis (665) | tsql, xml, codegraph, web | 4,661 nodes, 10,977 edges, 3 MB | 5.5 s | 3.7 s | | 492 MB | codegraph 2.5, tsql 1.9 |
| CodeSmith templates (1,290) | with codegraph | 8,207 nodes, 15,430 edges, 6 MB | 5.5 s | 3.7 s | | 795 MB | codegraph 2.7, tsql 1.6 |
| VBCorLib (664) | project-build, vb6-asp, xml | 24,259 nodes, 59,170 edges, 16 MB | 4.0 s | 3.5 s | | 216 MB | vb6-asp 1.7, assemble 0.5 |
| QuickerSite (395) | project-build, tsql, xml, vb6-asp, web, generators, pipeline | 2,193 nodes, 9,881 edges, 2 MB | 3.1 s | 3.0 s | | 70 MB | vb6-asp 2.0 |
| SQL Server samples (472) | project-build, tsql, xml, pipeline | 2,628 nodes, 4,452 edges, 1.5 MB | **24.2 s** (116 CPU s) | **1.5 s** | | 153 MB | tsql 23.4 with sqlfluff |
| same, scanner only | | 2,628 nodes, 4,432 edges | 2.8 s | 1.1 s | | 55 MB | tsql 1.8 |
| dbatools (1,850) | project-build, tsql, xml, web, generators, pipeline | 3,733 nodes, 3,811 edges, 2 MB | **14.2 s** | **3.8 s** | | 152 MB | tsql 10.5, pipeline 2.8 with sqlfluff |
| same, scanner only | | | 5.2 s | 4.8 s | | 56 MB | pipeline 3.5 |

Not measured: the smaller sparse checkouts of Orchard and Dnn.Platform (the directories without the `__phase8` suffix), the `__phase8` checkout of the SQL Server samples, dotnet/wcf, sql-server-maintenance-solution, and every combination of adapters other than the ones above.

### Stage times of the largest runs (seconds, cold, final code)

| Corpus | classify | adapters | assemble | link | load | verify | report | total |
|---|---|---|---|---|---|---|---|---|
| Dnn.Platform, with codegraph | 1.0 | 20.6 (codegraph 19.7) | 1.2 | 0.4 | 0.9 | 0.6 | 0.8 | 25.7 |
| Entity Framework 6 | 0.7 | 24.3 (codegraph 23.6) | 1.6 | 0.6 | 1.1 | 0.7 | 0.6 | 29.8 |
| Orchard CMS | 1.9 | 22.2 (codegraph 20.8) | 0.9 | 0.3 | 0.7 | 0.5 | 0.8 | 27.7 |
| VBCorLib (24,259 nodes) | 0.2 | 1.8 | 0.5 | 0.2 | 0.4 | 0.6 | 0.1 | 4.0 |

### What the cache does (warm against cold, 100% of the file hashes hit)

| Stage | Effect |
|---|---|
| File-hash cache (classify) | **None measurable** on a local SSD: classify took 1.0 s cold and 1.0 s warm on 6,653 files. It may matter on a network share; not measured. |
| T-SQL parse cache | 17.7 to 23.4 s down to 0.6 to 0.8 s with sqlfluff; 1.8 s down to 0.5 s scanner only; dbatools 10.5 down to 0.6. |
| codegraph, vb6-asp, web, pipeline, xml, project-build | None: they run in full every time (codegraph 19.7 s cold, 20.9 s warm). |
| Peak memory | Unchanged by the cache. |

### Memory

The peak is the largest single process, and with codegraph it is codegraph: 2.0 to 2.9 GB on 3,200 to 6,700 files, against 109 MB for the same Dnn.Platform build without it. Without codegraph everything stayed under 220 MB (VBCorLib, 24,259 nodes and 59,170 edges: 216 MB).
The Python side keeps every record in memory between the adapters and the loader; it was not measured beyond 55,000 nodes and 173,000 edges, and how it grows to the millions of rows of the Phase 0 synthetic graph is **not measured** (the Phase 0 loader alone built 1M nodes and 5M edges in about 11 s).

## What was changed because of the measurement

Profiling the Python stages (`cProfile` on VBCorLib, the graph with the most records per file) found two pieces of repeated work. Both are fixed; nothing else was changed.

1. **`assemble` built a `pathlib.Path` for every record** only to write its location ("file:line") for a possible rejection message: 83,977 calls to `Path.relative_to` took 5.7 of 6.8 profiled seconds. The path is now worked out once per file. **Assemble: 1.9 s to 0.5 s (VBCorLib), 4.3 s to 1.2 s (Dnn.Platform), 3.1 s to 0.9 s (Orchard).**
2. **The link stage rebuilt its node lookups and the edge index for each of its five linkers.** Each call to `add_edges` hashed every existing edge again (3.25 million key comparisons for 59,170 edges), and each linker rebuilt the label index. They are now built once for the stage
   (`EdgeIndex` in `assemble.py`; linkers never add or remove nodes). **Link: 0.5 s to 0.2 s (VBCorLib), 1.2 s to 0.4 s (Dnn.Platform), 0.9 s to 0.3 s (Orchard).**

On the largest graph that is about 4 seconds of a 29-second build; the rest is codegraph. **The output is unchanged:** the database content hash is identical before and after on VBCorLib, SqlBatis and QuickerSite (built with the code of `main` and with this branch), and the whole test suite passes.
The "before" numbers are from a run on the same machine earlier the same day, so the comparison carries the same noise as above; the stage numbers moved by 3 to 4 times, well outside it.

**Considered and not changed.** The content hash is computed twice (in the loader and again in `verify`: 0.2 s per 24,000 nodes, about 1 s on the largest graph): the second computation is the gate that detects a file altered after loading, so it stays. The report stage (0.6 to 0.8 s) reads up to 50,000 file
heads for the classification review page; too small to matter. The adapters run one after the other; running the small ones concurrently would save about a second of 26. The file-hash cache gains nothing measurable locally but costs nothing either, and is kept. No measurement justified a change to codegraph.

## What the change in this phase did to cost

Building the database and reports in a staging area and publishing them at the end (so a failed build keeps the previous graph and a running viewer keeps answering) adds a file rename and a directory rename to a build, and the staged database
is opened once more read-only to compute the per-adapter coverage numbers (about 20 ms on 24,000 nodes). The stage times above include both.

## How to repeat it

```
cd tests/corpora
python measure_rebuild.py .cache/repos/<corpus directory> --name corp --adapters project-build,tsql,xml,codegraph,web,generators,pipeline --changed-file <a file>
python measure_rebuild.py .cache/repos/<corpus directory> --adapters project-build,tsql --no-sqlfluff
```

`--changed-file` copies the repository to a scratch directory first (the corpus is never written to). The corpora are fetched by the license-gated fetcher in `tests/corpora` (see its README); this work used the ones already on disk.
**On the real repository, run the first command once with its real configuration and put the numbers here: that single run decides open question 5 for good.**
