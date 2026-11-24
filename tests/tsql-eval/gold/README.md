# T-SQL gold set

There is no SQL Server in this project (a standing decision), so there is no oracle such as `sys.sql_expression_dependencies` or
ScriptDOM to say what the T-SQL adapter *should* have found. This directory holds the substitute: a small set of labels made by reading
the source, and the code that scores the adapter against it with confidence intervals.

`wwi-gold.json` is for the WideWorldImporters SSDT projects (`tsql_ssdt` in `tests/corpora/corpora.json`, MIT, pinned commit).
Run `python gold.py [--parser off|auto]` from `tests/tsql-eval`, or `pytest tests/tsql-eval/test_gold.py`.

## What was labelled and how

**Recall (independent of the tool).** 18 files, chosen by a seeded random draw within strata (stored procedures of both projects, data-loading
procedures, views, functions, tables). Each file was read in full, comments removed, **before** looking at any tool output. For each file the
labels list every object it defines, every table/view it reads or writes, every procedure or function it executes, every foreign key, the
system-versioning history table, and the number of columns. 68 items in total. Temp tables, table variables, CTEs, aliases, system objects and
sequences are not references. Column-qualified names (`Warehouse.StockItems.StockItemName`) are not table reads.

**Precision (of what the tool emitted).** 120 of the 681 `READS`/`WRITES`/`EXECUTES` edges of the scanner-only run, drawn by a seeded
stratified sample (relationship x routine-or-file source), each reviewed in its source context and labelled true or false. In addition every
edge of two risky kinds was reviewed exhaustively: all 7 writes attributed through an alias (`UPDATE sih ... FROM Warehouse.StockItemHoldings sih`)
and all 41 schema-qualified function calls. 157 distinct edges after overlap.

Both are reported with Wilson 95% intervals. With samples this small the interval is wide; **the lower bound is the number to trust**.

## Result (scanner only, the default installation; identical with sqlfluff)

| | point | 95% interval |
|---|---|---|
| precision, 157 reviewed edges, 0 wrong | 1.000 | 0.976 to 1.000 |
| recall, 68 items, 0 missed | 1.000 | 0.947 to 1.000 |

## Limits: read these before quoting a number

* **The adjudicator is an AI assistant, not an independent human.** The labels have not been reviewed by a person. Whoever owns the real
  repository should spot-check them (the file list is in the JSON) before the numbers are used for a decision.
* **WideWorldImporters is not independent of the scanner.** It was the corpus the scanner was developed against, so these figures are
  optimistic. The held-out corpora (`tsql_heldout`, `tsql_dynamic_sql`) exist for that reason: the first run of the adapter on them found three
  defect classes WideWorldImporters had never shown (`CREATE USER x FROM LOGIN y`, `RESTORE ... FROM URL = ...`, `CREATE EXTERNAL TABLE`, and
  objects of scripts without `USE` being invisible to scripts with `USE`).
* **A sample misses rare errors.** The held-out fix removed one false edge from the WideWorldImporters output (`CREATE USER WebApi FROM LOGIN WebApi`
  was read as `EXECUTES` of a procedure `login`) that none of the 120 sampled edges contained. About 1 false edge in 681 (0.15%) is therefore the
  honest order of magnitude, not 0%.
* **Dynamic SQL is counted, not resolved.** Statements built by string concatenation (the common case: 99 sites in Ola Hallengren's scripts, none
  with a literal-only argument) cannot be analysed statically.
* The labels describe object-level references, not column-level lineage, which the adapter does not emit.
* The real repository (about 20,000 `.sql` files, SQLCMD variables, DACPAC references, cross-database names) is not represented. The accuracy
  there is unknown until the same procedure is run on a sample of it. `python gold.py`'s code and the labelling procedure above are reusable for that.

## Extending it

Add files to the recall list by reading them without the tool's output, add reviewed edges to the precision sample with a label, and keep a
`FP` label for any false edge you find (the test then asserts it is no longer emitted). Thresholds asserted in `test_gold.py` are proposals.
