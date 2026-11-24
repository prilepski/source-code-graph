# T-SQL adapter accuracy (Phase 3)

Date: 2026-11-24. There is no SQL Server in this project, so nothing here is "accuracy against an oracle". Four substitutes are used. Every number
below is from open-source corpora, none from the real repository. Read the limits section.

## 1. Closed-world resolution (automated, in CI)

A complete SSDT project defines every object it references, so a reference that does not resolve is a bug in the tool or a gap in the repository.
On WideWorldImporters (409 files, 10 MB, two databases): 828 reference sites (one per statement batch) resolve to a defined object; 720 are system
objects (counted, not listed); 39 are aliases or CTE names; 45 are sequences (not graph objects). **One** does not resolve:
`Application.Configuration_ApplyPartitionedColumnstoreIndexing`, called from a procedure and defined nowhere in the repository (checked by hand).
The test asserts exactly that one.

Independent structure checks, also in CI: 278 of 279 objects have the kind their SSDT folder says (`Tables/` holds tables ...); the exception is
a procedure upstream put in `Functions/`. The structural parse finds exactly the 134 `FOREIGN KEY` clauses that a regex over comment-stripped text
counts, in every one of the files, and the 134 collapse to the 105 distinct table pairs that are emitted as edges.

## 2. Adjudicated gold set (`tests/tsql-eval/gold`)

| | point | 95% Wilson interval |
|---|---|---|
| precision: 157 reviewed edges (120 sampled + 48 exhaustive, 157 distinct), 0 wrong | 1.000 | 0.976 to 1.000 |
| recall: 68 labelled items in 18 files read before looking at the tool, 0 missed | 1.000 | 0.947 to 1.000 |

Identical with and without sqlfluff. Proposed pass thresholds (to be agreed): precision lower bound 0.95, recall lower bound 0.90.
Method and limits: `tests/tsql-eval/gold/README.md`. The labels were made by an AI assistant and have not been reviewed by a person.

## 3. Invariance (metamorphic) tests

The scanner must extract the same definitions, columns, keys and references from the same SQL however it is written. Each file is re-rendered from
its tokens as: one space between tokens; a block comment between every token and a line comment every seventh; all upper case; all lower case;
batches in reverse order. Applied to the 26 synthetic samples, the fixture repository, 40 WideWorldImporters files and the large Ola Hallengren
scripts: no difference. (The helper that checks this was itself checked: it reports a real difference when a name changes.)

## 4. Held-out corpora (SQL the scanner was never tuned on)

Same MIT repository, other databases (`tsql_heldout`: IoT, in-memory OLTP, manufacturing, a JSON/temporal demo, SQL graph, SQL DW) and Ola
Hallengren's maintenance solution (`tsql_dynamic_sql`, MIT). The first run found **four defect classes** that WideWorldImporters had never shown, all
fixed with regression tests:

* `CREATE USER u FROM LOGIN l` / `RESTORE ... FROM URL = '...'`: the word after `FROM` was read as a table (it had also produced one false edge on
  WideWorldImporters: a procedure `login` that does not exist)
* `CREATE EXTERNAL TABLE` was not recognised as a table definition
* objects of scripts that name no database were invisible to scripts that say `USE db`
* (found while measuring) the cache was 152% of the source size because data-seeding scripts repeat the same `INSERT` target tens of thousands of
  times; references are now deduplicated per batch and the cache is compressed (2.3%)

After the fixes five of the six held-out projects resolve every reference; the sixth (`sql-graph`) queries tables of WideWorldImporters and
AdventureWorks that live in other databases, which is correct to report as unresolved.

The First Responder Kit was considered as a second stress corpus and not used: GitHub reports its license as `NOASSERTION`, so the fail-closed license
gate would drop it.

## Performance

Scanner alone: 10 MB in 1.5 s on one core (about 7 MB/s). With sqlfluff: 409 files in 17.8 s on 8 workers; sqlfluff parses 366 files cleanly, 26 degrade
(SQL Server 2014+ syntax such as `MEMORY_OPTIMIZED`), 17 data-seeding scripts above the 200 KB cap get the scanner only. Warm cache: 0.08 s. For the real
repository (about 20,000 `.sql` files, total size unknown) expect minutes with the scanner and tens of minutes with sqlfluff on a multi-core machine for the
first build, seconds afterwards.

## Limits

* Gold labels: one adjudicator, an AI assistant, not reviewed by a human; small samples (wide intervals; trust the lower bound).
* WideWorldImporters is the corpus the scanner was developed on: the figures for it are optimistic. A sample missed a rare false edge (about 1 in 681 is
  the honest order of magnitude).
* Dynamic SQL built by concatenation (the usual kind) is counted, not resolved: 161 sites in WideWorldImporters, 99 in Ola Hallengren's scripts, none
  with a literal-only argument.
* References are object level. No column-level lineage. Synonyms are followed, sequences and user-defined types are not graph objects.
* Not measured: the real repository (SQLCMD variables, DACPAC references, very large legacy procedures, cross-database and linked-server names,
  non-UTF-8 encodings, scripts that are never deployed).

## What the project owner should do on the real repository

1. Run `legacy-graph build` with `{"builtin": "project-build"}` and `{"builtin": "tsql"}`; read the "Adapter tsql" section of `reports/coverage.md`
   (fallback rate, dynamic-SQL objects, unresolved by kind) and the `unresolved` table.
2. Review the largest groups of `sql_object_not_found`: each is either a real gap, a database the config does not list, or a scanner defect; send the
   defects (a few lines of SQL each) back; they become regression tests.
3. Label about 15 files and 100 edges of the real repository with the procedure in `tests/tsql-eval/gold/README.md`, and re-run `gold.py` on them.
