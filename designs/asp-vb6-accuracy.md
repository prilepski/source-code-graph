# Accuracy of the classic ASP, VB6 and COM graph (Phase 7)

Questions: when the graph says an ASP page includes a file, creates a COM component, calls a procedure or a method of a VB6 class, or runs SQL against a table, is it right, and how much is missed? And can a page be followed through a COM ProgID and a VB6 class to the SQL it runs?

No oracle exists (no IIS, no VB6 runtime, no registered components, no SQL Server), so the method is the one used for T-SQL, .NET and iBATIS: closed-world resolution (a link is only made to something the repository defines), mechanical audits of whole populations against the source line each edge cites, independent counts over the source with regular expressions written separately from the adapter, adjudicated samples with Wilson 95% intervals, and chains read end to end. **The labels were made by an AI assistant (Claude), not by a human; they are proposals until someone reviews them** (`tests/asp-vb6-eval/gold/README.md`).

Corpora (both MIT, pinned): QuickerSite `PieterCooreman/QuickerSite@3e41b856` (394 `.asp`, classic ASP with VBScript classes and ADO) and VBCorLib `kellyethridge/VBCorLib@100acbba` (20 `.vbp` in 3 groups, 594 `.cls`, 46 `.bas`). Run: `cd tests/asp-vb6-eval && python asp_vb6_gold.py` (the whole report below, about 40 s).

**The corpora contain no ASP page that creates a VB6 class by ProgID.** QuickerSite is ASP (its COM objects are system components and a few third-party ones, its "classes" are VBScript classes), VBCorLib is a VB6 library with no ASP caller and no database access. The page to COM to class to SQL chain is therefore measured on a **synthetic** chain lab (generated, expected results known by construction) and on the hand-built fixture of `tests/vbasp_repo.py`, and the real QuickerSite chains stop at the system component `ADODB.Connection`. Synthetic data measures the machinery on the styles it was written to contain, not the real repository.

## Results

| Measurement | Result |
|---|---|
| `INCLUDES` edges (QuickerSite), whole population | 1,258 edges (1,266 `#include` directives, some repeated); every one audited against its line (the directive on that line names the target): **0 wrong** |
| `INSTANTIATES` of ProgIDs (QuickerSite), whole population | 254 edges; every one audited (`CreateObject("<progid>")` on the cited line): **0 wrong** |
| Page references (`Response.Redirect`, `Server.Transfer`, `<form action>`, `<script src>`), whole population | 197 edges; every cited line names the target file: **0 wrong** |
| `EXPOSES` ProgID edges (VBCorLib), whole population | 284 edges; each re-derived from the `.vbp` and the class header (`VB_Creatable`, `VB_Exposed`, project `Type`, `Name`): **0 wrong** |
| Procedure attribution, whole population | for 6,721 QuickerSite and 31,716 VBCorLib claims (calls, instantiations, page references, SQL records) the procedure the claim starts from is the one that encloses the cited line, by a separate line scanner: **0 wrong** (10 QuickerSite lines hold a header and code together and are left out) |
| Seeded adjudicated sample, precision | 210 claims read in their source (QuickerSite 125, VBCorLib 85): **210 correct**, Wilson 95% interval 0.982 to 1.0; per stratum in the table below |
| Chains read end to end | 22 of 22 correct: 10 real QuickerSite chains, 12 synthetic |
| Synthetic chain lab | 42 generated chains (7 ASP styles x 7 SQL styles): 20 are expected to resolve and all 20 do; the 22 that must not (late-bound ProgID, method the class does not have, table name built at run time) are refused as designed; 0 wrong, 0 rejected records |
| Recall, include directives | 1,266 of 1,266 (independent regex) |
| Recall, `CreateObject("literal")` | 274 of 274 outside VBScript comments (the 4 others are in comments) |
| Recall, class definitions and `New` of them | 102 of 102 `Class` blocks; 392 of 392 (procedure, class) pairs where a page does `New cls_x` |
| Recall, procedure definitions | QuickerSite 1,272 of 1,272 (file, name) pairs (client-side JavaScript functions excluded by the independent scanner); VBCorLib 13,199 of 13,199 |
| Recall, SQL in direct calls (`x.Execute "select ...`, `x.Open "..."`) | 369 of 372 sites; the 3 others build the table name at run time (`"select * from " & tablename`): counted, not reported, by design |
| Recall, literal redirects | 110 of 110 (page, target) pairs whose target is in the corpus; 12 more name `.htm` files the corpus subset does not hold |
| Recall, ProgIDs of VB6 classes | 284 of 284 creatable classes of ActiveX projects (independent re-derivation) |
| Recall, calls through typed receivers (**lower bound**) | QuickerSite 788 of 1,445 (0.55), VBCorLib 1,911 of 5,083 (0.38); see the limits below for why this bound is low |

| Sample stratum | Reviewed | Correct | 95% interval |
|---|---|---|---|
| QuickerSite: call by name | 30 | 30 | 0.886 to 1.0 |
| QuickerSite: call by name, name also declared as a variable elsewhere in the file (the weak spot) | 15 | 15 | 0.796 to 1.0 |
| QuickerSite: call through a typed receiver | 25 | 25 | 0.867 to 1.0 |
| QuickerSite: `New cls_x` | 15 | 15 | 0.796 to 1.0 |
| QuickerSite: page reference | 10 | 10 | 0.722 to 1.0 |
| QuickerSite: SQL record (name read from a string, 8 of the 30 held in a variable) | 30 | 30 | 0.886 to 1.0 |
| VBCorLib: call by name | 30 | 30 | 0.886 to 1.0 |
| VBCorLib: call by name, declared elsewhere | 10 | 10 | 0.722 to 1.0 |
| VBCorLib: call through a typed receiver | 20 | 20 | 0.839 to 1.0 |
| VBCorLib: call through a GlobalNameSpace member (`Cor.NewX`, `Path.X`) | 15 | 15 | 0.796 to 1.0 |
| VBCorLib: `New` / `As New` | 10 | 10 | 0.722 to 1.0 |

## What the review found (and what changed)

- **The first sample of the GlobalNameSpace stratum had 6 wrong claims of 15.** The identifiers in a procedure header's return type (`Public Function F() As Int64`) and in the `VERSION 1.0 CLASS` header of a `.cls` were read as calls of a global member named `Int64` or `Version`. The reader now consumes the return type and skips the file header; the stratum was re-drawn and re-read (15 of 15). The same defect had put the evidence line of some name-based calls on the header line instead of the line with the call.
- **The audit of page references found a guess.** `Response.Redirect redirect & "..."` with `redirect` assigned six different `.asp` names was resolved to the last assignment. Redirect targets are now only a literal in the call itself.
- **The same flaw in SQL text.** A variable holding several different statements used its last one. A variable named alone at the sink now stands for each of its texts (a flow-insensitive "may", which also reports earlier texts at a later sink; one edge per pair after linking); inside a longer expression a variable with several texts is dynamic.
- **The independent counts were wrong first, not the adapter.** Counting `Class` blocks, procedure headers and redirects by line gave different numbers until the counters learned that headers sit after `<%`, that JavaScript has `function` too, that an edge exists once per (procedure, class) and once per (page, target), and that `Property Get/Let/Set` share a node.
- VBCorLib's `Cor.NewX`, `TimeSpan.FromSeconds`, `Statics.X` idioms (a `Property Get Cor() As Constructors` of a class with `VB_GlobalNameSpace`, and `VB_PredeclaredId` classes) were missed until the reader learned declared return types, predeclared classes and global-namespace members (recall lower bound 0.11 to 0.38).

## The ProgID rule, verified on VBCorLib

A creatable class of an ActiveX DLL or EXE has the ProgID `<project Name>.<class name>`. Checked on the corpus itself:

- VBCorLib's `CorLib.vbp` has `Name="CorLib"` and `Type=OleDll`; the other projects that reference it write `As CorLib.Stream`, `As CorLib.IComparer`, `As CorLib.Guid`: 31 qualified names, **27 name a class of `CorLib.vbp`, the other 4 are two Enums** (`SeekOrigin`, `ResourceTypes`) declared in the library (asserted in `tests/corpora/test_vbasp_corpora.py`). Other spellings (`VBCorLib.Exception`) name the type library, not the project.
- 284 (project, class) pairs are creatable in ActiveX projects (`VB_Creatable` and `VB_Exposed` true; the two CorLib builds count twice); 313 more are public but not creatable (no ProgID, only a type name); the rest are private.
- **Two projects, `CorLib.vbp` and `CorLib.Build.vbp`, have the same Name and the same classes** (two builds of one library: `VBCorLib4.dll` and `VBCorLib3.dll`). Every one of their ProgIDs is therefore claimed twice: `CreateObject("CorLib.ArrayList")` is `progid_ambiguous` and nothing is picked (tested). The real repository (400 `.vbp`) is likely to have such pairs.
- `VersionCompatible` and binary compatibility keep a component's CLSID, not its ProgID, so the ProgID rule does not read them. A versioned ProgID (`Acme.Orders.1`) is matched to `Acme.Orders` at 0.8.

## Limits

- **Late binding.** `CreateObject(x)` with a non-literal argument is listed as `late_bound_createobject` (6 in VBCorLib, none in QuickerSite) and never followed. `GetObject` is only counted (6 and 10 sites). The narrow LLM pass of design section 8.3 is not built.
- **Name-based, flow-insensitive resolution.** An identifier is a call when it names exactly one procedure of the scope and is not declared in the unit; a name defined twice in a scope is `call_ambiguous` (QuickerSite: `GetFileExtension` in three files, 11 sites). A file that several pages include is resolved in every scope that has it and the answers must agree. A variable that is assigned several different objects has no type (2,274 receiver uses in QuickerSite, 10,728 in VBCorLib are untyped or mixed).
- **The recall lower bound for typed-receiver calls is low on purpose.** Its "unique member names" also occur on objects the reader cannot type: `rs.close`, `x.count`, `Response.Redirect`; on the result of another call (`a.b.c`: no types are followed through properties in VBScript, where there are no declarations); and in idioms it does not follow (`Error.X`, `Console.X`). Part of the misses are therefore not misses.
- **Edges are one per pair.** Two redirects to the same page are one `CALLS` edge with the first evidence line. A `Property Get/Let/Set` of one name is one procedure node.
- **SQL**: only literal text, `&`-concatenation of literals and variables assigned such text in the same procedure or at the page's top level; names built from variables are counted (`sql_dynamic_names`), not reported; a bare name in `CommandText` is a stored procedure only when the same receiver sets `CommandType` to `adCmdStoredProc` or 4. QuickerSite's tables live in an Access file the corpus does not hold, so all 508 SQL records are `sql_object_not_found` in the real pipeline run (truthful: the link is made when the repository defines the table, as the synthetic chains show).
- **No ASP `<%` semantics beyond the lexical**: no evaluation, no `On Error` flow, no `Server.Execute` argument built at run time; JScript pages are not read as VBScript (counted); `.vbs` files only as far as procedures and `CreateObject`.
- **VB6**: forms and user controls are not read (15 in VBCorLib); `Implements` of interfaces from a referenced type library cannot resolve (365); a class listed by two projects is two nodes; `Declare`d API functions are skipped (76).
- Gold labels: one adjudicator, two corpora; the synthetic chains are generated by the author of the adapter. Nothing here was measured on the real repository.

## Thresholds (proposed)

Precision lower bound at least 0.90 (measured 0.982); every audited population clean; all independent counts equal (include directives, `CreateObject` literals, class definitions, procedure headers, ProgIDs); all 22 chains present; the synthetic lab resolves every chain it should and none it should not; recall lower bounds for typed receivers at least 0.5 (QuickerSite) and 0.35 (VBCorLib) as tripwires, not as targets. The project owner should confirm or change them.
