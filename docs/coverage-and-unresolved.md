# Reading the coverage and unresolved reports

A build tells you how far to trust it. Before you rely on any answer, read three things: `reports/coverage.md`, the `unresolved` table, and (when there are some) `reports/rejected.jsonl`.
The viewer's **Coverage** view shows the same numbers, computed from the database ([serve.md](serve.md)); the MCP tool `graph_stats` gives the totals.

**Nothing here has been measured on the real repository.** The numbers in this page are what a build prints for a tiny sample, to show what the lines mean.

## `reports/coverage.md` and `coverage.json`

`coverage.json` is the same content for scripts. Sections, in order:

| Section | What to look at |
|---|---|
| Header counts | Nodes, edges, **rejected records**, **per-file parse errors**, **unresolved references**. Rejected should be 0 (or each one explained). |
| Files by origin | Per repository: how many files were `first-party`, `vendor`, `generated`, `demo`, and how many binary files were skipped. A first-party count that looks too low, or a vendor count that looks too high, means the classification rules do not fit: read `classification-review-<repo>.md`. |
| Nodes by label and origin, Edges by relationship and evidence class | The shape of the graph. An adapter that should have found things but whose label is missing here found nothing: check its section. |
| Adapter `<name>` on `<repo>` | The adapter's own statistics (`stats.json`): files read and skipped, parse status, fallback rate, resolution counts, unresolved by kind, seconds. |
| Linkers | Per linker: edges added, edges rejected, unresolved consumed. |
| **By adapter** | A table with one row per producer (an adapter or a linker): **nodes, edges, unresolved, parse errors**, then the unresolved references **by adapter and reason**. |
| **By technology** | A table per technology (SQL, .NET, JavaScript, ASP / VB6 / COM, iBATIS / XML / services, Config / scripts / pipelines, Structure, Other): nodes, edges, unresolved, then the unresolved references **by technology and reason**. |
| Unresolved references by kind | The same unresolved counts, by reason only. |
| Rejections | Counts of rejected records by reason; the records are in `rejected.jsonl`. |

Example (a sample with one SQL file and one project file):

```
## By adapter (the producer of each row)

| adapter | nodes | edges | unresolved | parse errors |
|---|---|---|---|---|
| classifier@1.0 | 2 | 2 | 0 | 0 |
| project-build@1.0 | 4 | 3 | 1 | 0 |
| tsql@1 | 4 | 3 | 1 | 0 |

Unresolved references by adapter and reason:

- project-build@1.0 / missing_file: 1
- tsql@1 / sql_object_not_found: 1
```

How the grouping works, so you can trust the totals: *adapter* is the `producer` recorded on every node, edge, unresolved reference and parse error. *Technology* is the viewer's grouping of node labels
(a table and a procedure are SQL; a method is .NET). A node counts under its own label, an edge and an unresolved reference under the node they start from (an unresolved reference with no node is
listed as `(no source node)`). A parse error belongs to a file, not to a node, so **parse errors are counted per adapter only**. Each column adds up to the totals in the header (a test checks it).

## Unresolved references: the `unresolved` table

When an adapter or linker sees a reference it cannot settle, it **does not guess and does not create a node**: it writes a row with the text, the place and a **kind** that says why. Reading these is how you
find what the graph does not know.

```sql
SELECT kind, COUNT(*) FROM unresolved GROUP BY kind ORDER BY 2 DESC;
SELECT u.ref_text, u.kind, f.path, u.line FROM unresolved u LEFT JOIN files f ON f.id = u.file_id WHERE u.kind = 'sql_object_not_found' LIMIT 50;
```

The commonest kinds, by what to do about them:

| Kind | Meaning | What to do |
|---|---|---|
| `sql_object_not_found` | SQL names an object (table, procedure) that no repository defines. System objects are counted separately, not listed. | Is the object in a database outside the indexed repositories? Add that repository, or accept it. |
| `sql_object_ambiguous` | The name matches several objects (the same name in several databases or schemas). | Nothing is picked. A database hint in the code or the project would resolve it. |
| `cross_database_not_in_repository`, `linked_server` | A three- or four-part name pointing at another database or a linked server that is not in the indexed repositories. | Expected for cross-database code. |
| `ibatis_statement_not_found`, `ibatis_call_ambiguous` | A call site names an iBATIS statement that no map defines, or several maps do. | Check the map files are in an indexed repository; ids built at run time cannot be followed. |
| `progid_not_found`, `progid_ambiguous` | A `CreateObject("A.B")` names a ProgID no VB6 project in the repositories exposes, or several do. | Third-party components are expected here. Two builds of the same project make every ProgID ambiguous. |
| `late_bound_createobject` | `CreateObject(x)` with an argument that is not a literal. | Not followed (nothing is evaluated). |
| `include_ambiguous`, `missing_include`, `unexpanded_include` | A classic ASP include that matches several files, no file, or is built at run time. | Check the include paths. |
| `unexpanded_variable`, `unexpanded_property` | A path or name built from a variable, an MSBuild property or an expression (`<%= x %>`, `$(Var)`). | Cannot be resolved without running the code. |
| `missing_file`, `missing_project_file`, `missing_import` | A project, solution, page or script lists a file that is not on disk. | A real broken reference, or a file outside the indexed repositories. |
| `outside_repository` | A path that leaves the repository. | Add the other repository. |
| `unsupported_project_type`, `com_reference_without_guid` | A project type or COM reference the project reader does not understand. | Listed so you know what is missing. |
| `not_supported_by_project_references` | The codegraph adapter found a .NET call between assemblies with no project-reference path between them, and dropped it as probably wrong. | Usually correct to drop; see [../designs/codegraph-accuracy.md](../designs/codegraph-accuracy.md). |

The list in the code is longer (search the adapters for `kind`). A kind that ends in `_not_found` means "nothing defines it", one that ends in `_ambiguous` means "more than one thing does, none was picked", one that starts with
`unexpanded_` means "built at run time". The cross-solution linker ([llm.md](llm.md)) works on exactly these rows.

## Parse errors

`errors` holds per-file failures: a file an adapter could not read or parse, with file, line and message (for example `sqlfluff could not fully parse this batch; the token scanner's results are used`).
Per adapter: the **By adapter** table and `graph_stats` (`parse_failures_by_producer`). In the viewer: the Coverage view lists the first failures. A parse failure is never fatal to a build.

## Rejected records

An adapter record that is invalid against the schema, points at a node that does not exist (a dangling edge), or joins endpoints the schema does not allow is **rejected**, never repaired. They are counted in
`coverage.md` and listed (at most 10,000) in `reports/rejected.jsonl` with the reason. A rejected record means an adapter bug or a schema gap, not a property of your code: report it.

## Classification review

`reports/classification-review-<repo>.md` shows, per repository, what each origin contains, which rules fired and which never did, where code is concentrated, and the first-party files that look like vendor or generated
code. The rules are generic; **only the people who own the repository can say whether they fit**. Review this page first on a new repository, then fix the rules with `classification.rules` ([configuration.md](configuration.md#classification)).

## A first-run checklist

1. `rejected` is 0, or you know why not.
2. The classification review page looks right to the repository's owners.
3. Every adapter you configured has a section, and its counts are plausible (not 0).
4. The top three unresolved kinds make sense for your code; a very large `sql_object_not_found` may mean a repository is missing.
5. Parse errors are a small fraction of the files read.
