# Accuracy of the iBATIS chain (Phase 5)

Question: when the graph says a C# method calls an iBATIS statement, and that statement executes a stored procedure or reads a table, is it right, and how much is missed?

No oracle exists (no running iBATIS, no SQL Server), so the method is the one used for T-SQL and .NET: closed-world resolution (a link is only made to something the repository defines), mechanical audits where the evidence allows them, adjudicated samples with Wilson 95% intervals, independent recall counts. **The labels were made by an AI assistant (Claude), not by a human; they are proposals until someone reviews them** (`tests/ibatis-eval/gold/README.md`).

Corpus: `rasitha1/SqlBatis` (Apache-2.0), pinned commit `edadcc4036ac6bd8ecd5330eb4abadcbf4aef72a`; 122 map files for seven provider families, 9 configurations, 354 distinct (file, statement) call sites in C# tests. All four adapters (`project-build`, `tsql`, `xml`, `codegraph`) and the link stage. Run: `cd tests/ibatis-eval && python ibatis_gold.py`.

| Measurement | Result |
|---|---|
| Caller to statement (`CALLS`), whole population | 538 edges; every one audited mechanically against the C# line it cites (receiver is `sqlMap`, an iBATIS call, the literal names the statement): **0 wrong** |
| Statement to SQL object (`READS`, `WRITES`, `EXECUTES`) plus caller edges, seeded sample | 103 reviewed (45 caller, 13 of 13 EXECUTES, 25 of 196 READS, 20 of 41 WRITES): **103 correct**, Wilson 95% interval 0.964 to 1.0 |
| Caller to statement to procedure chains | 19 found, **all 19 read end to end** (C# line, statement element, procedure definition): correct. 4 of them are tests for the Oracle provider that reach the MSSQL procedure of the same statement id (provider-variant caveat below) |
| Call-site recall (independent regex over the C# files) | 351 of 354 (file, statement) pairs linked. The 3 others name ids that exist in two namespaces (`ComplexMap`, `GetAccountJIRA45`, `InsertComplexAccountViaInlineDefaultNull`) and are left `ibatis_call_ambiguous` on purpose |
| Procedure statements | 13 of 15 link to a procedure; the other 2 name Oracle package procedures (`REF_CURSOR_TEST...`) the repository does not define |
| Unresolved after linking | about 700 SQL names ambiguous (no connection string names a database for the Access, Oracle and some MSSQL maps, and the tables are defined in three databases), 68 not found (Oracle/MySQL objects, `DUAL`, test variables), 8 map files missing, 394 + 27 type references outside the repository |

## What the review found (and what changed)

- 122 maps were recognised but **no statement was produced**: iBATIS.NET nests statements in `<statements>`. Fixed; 269 statements.
- Map resources are written relative to an unknown base (`../../Maps/...`): matched by suffix when unique; `${directory}` paths listed as `unexpanded_variable`.
- Connection strings use `${database}` filled from a properties file: the properties are read (in memory) to give maps a database hint, which resolved about half of the ambiguity. Nothing from them is stored.
- **A scanner bug**: a script that starts with `USE [db]` lost every statement after it in the same batch (the `Coupons` table). Found because a table the maps read was "not found". Fixed with a regression test; the T-SQL gold sets still pass.
- SQL Server 2000 catalog views (`dbo.sysobjects`) were reported as missing objects; now system names.
- Two workers storing the same cache key (identical script files) collided on one temp file and failed the adapter. Fixed with a regression test.

## Limits

- **Provider variants collapse.** `Maps/MSSQL/.../Account.xml` and `Maps/Oracle/.../Account.xml` define the same statement ids; the graph has one node, with the union of the SQL objects of all variants. True for "may use", wrong for "uses in provider X".
- Statement ids built at run time are not followed; only a complete string literal as the first argument counts. Calls through a wrapper that passes the id as a variable are missed (counted in `unresolved` only when a literal is present).
- Without a database hint, a table defined in several databases stays ambiguous (the safe answer).
- Calls on receivers other than iBATIS types are ignored by design (the file must mention an iBATIS type); the 538 audited edges all have the receiver `sqlMap`, which says nothing about other naming styles in the real repository.
- Gold labels: one adjudicator, one corpus; nothing here was measured on the real repository.

## Thresholds (proposed)

Precision lower bound at least 0.90 (measured 0.964); every caller edge audited clean; all 19 chains present and no chain nobody has read; recall tripwires on the exact counts above. The project owner should confirm or change them.
