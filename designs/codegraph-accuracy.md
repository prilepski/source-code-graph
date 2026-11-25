# codegraph adapter accuracy (Phase 4)

Date: 2026-11-25. codegraph (colbymchenry/codegraph 1.6.2, MIT) parses C#, VB.NET and JavaScript with tree-sitter and resolves references **by name**.
It has no type inference and no project awareness. This report measures what that costs, and what this adapter does about it. Corpus: Dnn.Platform (MIT),
pinned commit, 4,937 first-party files (C#, VB.NET, JavaScript). No number here comes from the real repository.

## 1. What was measured

**Precision, before any policy change.** 120 edges drawn by a seeded stratified sample (ten strata, the risky ones over-sampled), each reviewed in its
source context. 95 correct, 25 wrong:

| Stratum | Population | Correct / reviewed |
|---|---:|---|
| C# calls | 25,697 | 21 / 22 (`int.ToString` resolved to an unrelated `ToString`) |
| **C# calls between assemblies that no project reference connects** | 342 | **0 / 20** (Moq, LINQ, log4net, `Microsoft.Extensions` calls resolved by name to unrelated methods) |
| VB.NET calls | 385 | 13 / 14 (a `ToString` again) |
| JavaScript calls resolved through an `import` | 155 | 8 / 8 |
| JavaScript calls resolved by name only | 4,860 | 10 / 12 (both wrong ones in minified, vendor-like files) |
| Interface-dispatch edges codegraph synthesises (marked heuristic) | 5,058 | 10 / 10 |
| Instantiations | 4,825 | 9 / 10 (a VB indexer `Me.List(i)` read as `new List`) |
| Inherits / implements / uses-type | 1,217 / 687 / 20,993 | 7 / 7, 5 / 5, 12 / 12 |

**Four policy changes follow from the review** (each backed by the cases above, each with a regression test):

1. CALLS and INSTANTIATES between two assemblies that no project reference connects are **dropped** and listed in `unresolved`
   (`not_supported_by_project_references`). 0 of 21 reviewed were right. This is the one place where Phase 2's project data corrects codegraph.
   On the corpus: 28,551 cross-assembly edges are supported by a reference path, 430 are dropped (1.5%).
2. Interface-dispatch edges are checked in the implementer-to-interface direction (an implementer references the interface's project, not the reverse);
   the check used to halve them wrongly.
3. A receiver-qualified call to a member every object has (`x.ToString()`, `Equals`, `GetHashCode`, `GetType`, `Dispose`, `Clone`, `CompareTo`) is capped at 0.3.
4. Minified or bundled JavaScript (a line of 1,500 characters or more) is not staged: 100 files on the corpus. Their one-letter function names resolve to each other by name.

**Precision after the changes** (same reviewed edges, the ones the adapter still claims at confidence 0.5 or more): **94 of 94, 95% interval 0.961 to 1.0.**
The reviewed wrong edges are all dropped or demoted below 0.5. One reviewed correct edge disappeared because its file (a vendored PDF library the classifier
had missed) is now excluded as minified; it is recorded as such, not counted.

**Recall.** 10 methods drawn independent of the tool (8 C#, 2 VB.NET), read in full before looking at its output; every call, instantiation and type use
that targets repository code was written down first (23 items): **18 of 23 found, 0.783, 95% interval 0.581 to 0.903.** All five misses are the same thing,
missing type inference: `var scheduler = SchedulingProvider.Instance(); scheduler.GetScheduleStatus()`, a lambda parameter inside a Moq expression,
`var repository = new PetaPocoRepository<Dog>(...); repository.GetPage(...)`, `typeof(PatternConverter)`, and a VB `DirectCast(x, NodeImage)`.
No JavaScript method was drawn, so JavaScript recall is unmeasured.

## 2. What the numbers mean

* Edges the adapter emits are trustworthy (precision about 0.96 or better at the interval's lower bound on this sample), because the weak ones are filtered by evidence.
* The graph is **incomplete, not wrong**: roughly one call in five that targets repository code is missing, concentrated in code that calls through a `var`, a lambda
  parameter or a generic. A missing edge means "not found", never "does not exist".
* codegraph's unresolved references are mostly legitimate: of 59,015 failed C# calls, 59% name a method that also exists somewhere in the repository, but the commonest
  names are framework ones (`IsNullOrEmpty`, `Add`, `ToString`, `Replace`, `Format`), correctly left unresolved. VB.NET: 477 calls resolved, 1,149 failed, 30% with a name
  that exists in the repository.

## 3. The Roslyn decision (Phase 0 left it open)

The design says to add a syntax-only Roslyn adapter only if codegraph is too coarse. It is **not too coarse for precision** and it **is incomplete for recall**.
Recommendation: do not build the Roslyn adapter now (it needs .NET, which is outside the default pipeline). Build it only if the team finds the missing
`var`/lambda/generic call chains matter for the questions they ask. The measurement above is the basis for that conversation, not a reason to start it.

## 4. Running it

Scale on Dnn.Platform (4,937 files): codegraph 22 to 33 s, mapping 2.7 s, the whole pipeline (classify, project-build, codegraph, load) about 36 to 47 s,
database 39 MB (50,457 nodes, 123,825 edges). **Peak memory is 2.6 to 3.2 GB**, almost all codegraph's own: plan for that on small machines.
Method identity: parameter types are read from the source because codegraph reports no signatures (99.3% readable; 376 of 35,016 methods needed a line-number suffix).

codegraph runs on a staging copy (hard links where possible) because it writes its index inside the directory it indexes; the repository is never touched.
Telemetry, the background daemon, the file watcher and the update check are always switched off and `HOME` is a throw-away directory (tests check each of these
with a fake codegraph; the real run is checked to leave the repository and the corpus tree byte-identical).
codegraph skips directories named `build`, `dist`, `target`, `bin`, ... by default and says nothing: 55 first-party files in `Build/` folders were silently missing
until the adapter re-included them; any file codegraph still does not index is reported in `errors`.

**Line endings change codegraph's answer.** The same corpus gave different results on Windows CI and on Linux: with Windows (CRLF) line endings codegraph attributes some JavaScript calls to the wrong enclosing function (`serversTabActions` instead of `loadServers`), losing reviewed edges. It was reproduced locally by converting the files, reduced to a 49-line fixture (`tests/fixtures/crlf_reproducer.js`) and fixed by staging files with `\n` line endings (the repository is never changed; `stats.json` counts them). A legacy Microsoft repository is very likely mostly CRLF, so this is probably the more common case in practice. A test builds the fixture with both line endings and requires the same graph; it fails without the fix.

## 5. Limits

* Labels made by one adjudicator, an AI assistant, not reviewed by a human; small samples (read the lower bounds).
* Dnn.Platform is the corpus the policies were tuned on, so its figures are optimistic.
* Not measured: the real repository (about 5,200 `.cs`, 1,700 `.vb`, many `.js`, 190 projects, .NET Framework projects), JavaScript recall, cross-repository calls.
* Not mapped (counted): fields, constants, enum members, `route` nodes (569 Web API routes on the corpus; Phase 5 services), namespace imports,
  JavaScript imports of individual functions, type references from fields.
* Strings that name SQL objects or iBATIS statements are not analysed here (a Phase 5 linker).
* Shared source files compiled into several projects belong to the first project in path order.
