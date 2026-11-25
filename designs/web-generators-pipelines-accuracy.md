# Accuracy of the web, generator and pipeline adapters (Phase 8)

Question: when the graph says a page includes a master page, imports a script or style sheet, is backed by a .NET type, calls an event handler or a child action; or that a template generates a file; or that a script or pipeline calls a script, builds a project or runs a SQL file: is it right, how much is missed, and how much of what is read is vendored noise?

No oracle exists (no IIS, no Visual Studio, no CodeSmith, no CI runner), so the method is the one used for T-SQL, .NET and iBATIS (`designs/ibatis-accuracy.md`): closed-world resolution (a reference becomes an edge only when it names exactly one repository file or type), mechanical audits of whole populations against the line each edge cites, adjudicated samples with Wilson 95% intervals, independent recall counts. **The labels were made by an AI assistant (Claude), not by a human; they are proposals until someone reviews them** (`tests/phase8-eval/gold/README.md`). Every sampled item was read in its real source before it was labelled.

Corpora (all license-gated, pinned commits in `tests/corpora/corpora.json`): `OrchardCMS/Orchard` (BSD-3-Clause; Razor, a few Web Forms pages, LESS), `dnnsoftware/Dnn.Platform` (MIT; Web Forms controls, HTML, LESS/SCSS), `dotnet/ef6` (MIT; T4), `codesmithtools/Templates` (Apache-2.0; 529 CodeSmith templates), `dataplat/dbatools` (MIT; 19 GitHub workflows, 1,788 PowerShell files), `microsoft/sql-server-samples` (MIT; batch and PowerShell scripts, Travis, GitHub and azd files). The tests add the file types they need to the shared work tree of each corpus. Run: `cd tests/phase8-eval && python phase8_gold.py audit` (needs network on first use).

## Results

| Measurement | Result |
|---|---|
| **Web**, mechanical audit, whole population | 16 edges (Orchard) and 375 (Dnn.Platform): every one cites a line that holds the name of the file it points at. 0 wrong |
| **Web**, adjudicated sample | 89 reviewed (all 16 Orchard edges, 73 Dnn edges drawn with seed 8 across relationship, source type, evidence class and top directory, at most one per directory): **89 correct**, Wilson 95% interval 0.959 to 1.0 |
| **Web**, independent recall (regular expressions over the raw files, nothing shared with the adapter) | Dnn: `<script src>` 10 of 10, `<link>` 1 of 1, `@import` 47 of 47, `CodeBehind` 136 of 136, relative `Register Src` 3 of 3; 166 `Inherits` directives = 166 records; 26 of 26 event-handler attributes. Orchard: `@import` 10 of 10, `Html.Partial("...")` literals 5 of 5 |
| **Web linker** (real codegraph), mechanical audit, whole population | 829 edges (Orchard 527, Dnn 302): the cited line says what the edge claims and the type is declared (`class X`) in the file the graph names. 0 wrong. For the 140 Dnn pages that name a code-behind file, the linked type is declared in exactly that file (140 of 140) |
| **Web linker**, adjudicated sample | 77 reviewed (Orchard 39: 14 `@model`, 24 controller conventions, the 1 child action; Dnn 38: 14 `Inherits`, 14 custom controls, 10 handlers): **76 correct, 1 wrong**, Wilson 0.930 to 0.998. The wrong one (a view of another module linked to the Layouts module's controller by name) came from a fallback that was **removed** |
| **Web linker**, recall | Dnn: 166 of 166 `Inherits` linked, 110 of 110 custom controls, 26 of 26 handlers; 0 `type_not_found` left. Orchard: 321 of 322 `@model` types linked (the other is not in the repository), 204 of 400 views under `Views/<Folder>/` linked to a controller (182 have no controller of that name, 13 are ambiguous and left so, 1 has its only controller in another project) |
| **Generators**, mechanical audit | 899 edges (ef6 112, CodeSmith 787): 0 wrong |
| **Generators**, adjudicated sample | 72 reviewed (61 drawn with seed 8 by edge kind, plus every `GENERATES` edge that is not a `DependentUpon` one, 22 of them, 11 already drawn): **72 correct**, Wilson 0.949 to 1.0 |
| **Generators**, recall | Template nodes 13 of 13 (T4) and 529 of 529 (CodeSmith); `LastGenOutput` elements whose output is committed: 17 of 17 (ef6) and 2 of 2 (CodeSmith) |
| **Pipeline**, mechanical audit | 53 edges (dbatools 44, sql-server-samples 9): 0 wrong |
| **Pipeline**, adjudicated sample | the whole population of 53 edges read: **53 correct**, Wilson 0.932 to 1.0 (after the fixes below; the first draw was 46 of 59, see below) |
| **Pipeline**, recall | literal `.ps1`/`.bat`/`.cmd` invocations that start a line or follow `call`, `&`, `.`, `-File`: 17 of 17 (dbatools) and 5 of 5 (sql-server-samples) |
| All four samples together | 290 of 291, Wilson 0.981 to 0.999 |

## Vendor noise (exit criterion)

How much of what the web adapter produces comes from vendored files, before and after the classifier rules found here (`tests/phase8-eval`, vendor files read versus skipped; "from vendor" = cited in a file that is `vendor` under the final rules):

| | Files read | Edges | of which cited in vendor files | Edges to vendor files | `unresolved` rows | missing `url()`/imports counted |
|---|---|---|---|---|---|---|
| Dnn.Platform, everything read (vendor files included) | 970 | 1,105 | 730 (66%) | 591 | 685 | 1,680 |
| Dnn.Platform, old rules, vendor skipped | 904 | 1,101 | 726 (66%) | 587 | 685 | 472 |
| **Dnn.Platform, new rules, vendor skipped (the default)** | 771 | **375** | **0** | 7 | 570 | 356 |
| Orchard, everything read | 1,131 | 50 | 34 (68%) | 34 | 738 | 274 |
| Orchard, old rules, vendor skipped | 1,072 | 50 | 34 (68%) | 34 | 736 | 152 |
| **Orchard, new rules, vendor skipped (the default)** | 1,023 | **16** | **0** | 0 | 723 | 111 |

Vendor files by the file rules: Dnn.Platform 426 of 6,659 before, 833 after; Orchard 947 of 6,231 before, 1,036 after. The skip alone does little: the old rules already knew `node_modules`, `jquery*.js` and the like, so the edges came from library trees the rules did not recognise (CodeMirror, Monaco, SimpleMDE, Bootstrap's own `Assets/Js`, FontAwesome, jQuery.* plugin folders) and from the demo pages of those libraries. The rule gaps, all additive and tested (`tests/unit/test_config_output_cache_classifier.py`):

- library directory names (`codemirror`, `monacoeditor`, `monaco-editor`, `simplemde`, `selectize`, `select2`, `bootstrap`, `fontawesome`, `font-awesome`, `angular`, `tokeninput`) and directory globs `jquery.*`, `jquery-*`;
- name globs `*-min.js`, `*-min.css`, `*.pack.js`;
- the banner of a well-known library at the very top of a script or style sheet (a comment block that opens the file, or a run of `//` lines: `// CodeMirror, copyright (c) by ...`), a curated list; 200 CodeMirror add-ons in Dnn.Platform had no other tell;
- generated: `file is generated by` (Gulp-built files in Orchard, 12);
- an `.html` page in a directory whose scripts are all vendor (and there is at least one) is the demo or documentation page of a vendored library: 113 pages, 66% of the web edges that were left in Dnn.Platform.

Across the other eight corpora the new rules changed 2 of 8,479 files (both correct: Bootstrap's own `grunt` files). Known false positive: Dnn's own `dnn.combobox.js` sits in a `Selectize` directory and is now vendor. Residual noise the rules cannot know (a first-party directory name for a vendored library, such as Dnn's `CodeEditor/mode/rpm/changes/index.html`, which has no script beside it): the classification review page lists "first-party files that look vendored", and the fix is a `classification.rules` entry, not code.

What references from first-party files to vendor files do: they are kept (a first-party page that pulls in jQuery is a real dependency); the target node carries `origin: vendor`, so `include_vendor=false` hides it. 7 of the 375 Dnn edges and none of the Orchard ones point at vendor files.

## What the review found (and what changed)

- **A mechanical audit found a wrong line number in 45 CodeSmith edges.** A `<%@ Register ... Template=... %>` directive that spans lines was cited at the line of its first attribute, not the line that holds the template path. The adapter now cites each attribute's own line.
- **Independent recall found a linker miss: 22 of 48 unresolved control types were declared in the repository.** A tag prefix is registered several times (`<%@ Register TagPrefix="dnn" Namespace=... %>` for three namespaces) and `<dnn:Label>` is also a user control registered with `Src`. The adapter kept only the last namespace and treated user controls as custom types. Now every namespace under a prefix is tried, user controls are left to their `Src`: resolved custom controls 79 of 155, now 110 of 110, none left.
- **The first pipeline sample was 46 of 59, and 13 were wrong.** A line that is only a quoted file name (an element of `$notACommandTest = @("a.Tests.ps1", ...)`), a path assigned to a variable (`$p = Join-Path $PSScriptRoot "../x.ps1"`, later read with `Get-Content`) and a test that reads another script as text were all reported as `CALLS`. PowerShell does not run a string. Now a quoted or assigned path is a `DEPENDS_ON` (0.7) only when it has a directory part, a bare name in a list says nothing, a script read as text is a `DEPENDS_ON`. The fixed set is the 53 above.
- **One wrong web-linker edge in the first sample (1 of 77).** The controller convention fell back to a unique controller name in another project (0.5); the one edge it made was a DynamicForms view linked to the Layouts module's controller. A controller in another project is no longer linked (`mvc_controller_other_project`); without project data a unique name is still linked at 0.5.
- **A view-search fallback was too confident.** Orchard resolves `Html.Partial("X")` in the `Views` root of a module, which stock MVC does not: those edges are 0.7, the controller folder and `Shared` are 0.9.
- **A project-file reading fix.** `LastGenOutput` of a custom tool (`ResXFileCodeGenerator`, `EntityModelCodeGenerator`) gives `Project GENERATES File` even when the `.resx` or `.edmx` item is not in the checkout. CodeSmith `.csp` project files (21 in the corpus, 6 with a committed output) turned out to be the explicit source of `GENERATES`; they were not in the plan and are read now.
- Smaller: the GitHub `defaults: run: working-directory` and Azure Developer CLI `azure.yaml` hooks (they run from the file's directory) were being missed (found on sql-server-samples); `Cmd = $x` and `-ErrorAction Stop).PSObject.Properties` were read as files; a regular expression for directives was quadratic on a file of unclosed `<%@` (14 s for 3,000 of them, found by the hostile-input test) and is a single forward pass now.

## Limits

- **Expressions are never evaluated.** `<%= x %>`, `@Model.Path`, `Join-Path $root $name`, `$(Var)`, `${{ expr }}` are counted and listed as `unexpanded_variable`, except a lone string literal handed to a path helper (`ResolveUrl("~/a.js")`, `Url.Content("~/a.js")`, `Join-Path $PSScriptRoot "a.ps1"`), which is the same as writing it. Razor bundles (`Scripts.Render("~/bundles/x")`) and Orchard `Script.Require` are counted (391 in Orchard), not followed.
- **Root-relative paths** (`~/x`, `/x`) start at the project directory of the page when the project-build adapter knows it (0.95, 0.85), else at a unique ancestor (0.8), else at a unique path suffix anywhere in the repository (0.6). That last step is the weakest: Dnn module sources live outside `Website/`, so `~/controls/LabelControl.ascx` from a module resolves by suffix; every such edge in the samples was right, but nothing proves it for the real repository.
- **One relationship type carries several meanings.** `IMPORTS File to DotnetType` means "backed by" (`Inherits`, 0.9 to 0.95), "uses as model" (`@model`) or "is served by" (controller convention, 0.7); the schema has no edge properties, so the snippet says which. `File CALLS File` is a link (`<a href>`, `<form action>`), capped at 0.9, only when the target is a repository file.
- **`@model` of an unqualified name needs the view's `@using` lines**; namespaces from `Views/Web.config` or `_ViewImports` are not read (Orchard: 25 views have `dynamic` or framework models, 1 type is not found).
- **A controller convention needs the project membership of both ends.** 182 of 400 Orchard views have no controller of that name (Orchard's shape engine renders them by other means); nothing is claimed for those.
- **Templates are never run.** Output paths built from variables (`entity.Name + ".cs"`: 18 in ef6, 128 in CodeSmith) are counted, not followed; an output nobody committed has no node. T4 convention (same name, output extension) is 0.6 or 0.7; CodeSmith convention only counts when the classifier already calls the file generated. The generator for one `.tt` that renders many files is known only through `DependentUpon` (94 entity files in ef6).
- **Pipelines.** Only literal paths. YAML anchors are not expanded. `working-directory` is honoured when literal. A step that cd's elsewhere (`cd src && dotnet build`) is not followed, so the relative path may be missing (listed as `missing_file`) or resolve to the wrong file when two exist (then `reference_ambiguous`). `.bat` files were scarce in the corpora (10 in sql-server-samples, none in dbatools): batch handling rests on unit tests and those 10 files; the real repository's 57 `.bat` and 2 `.cmd` are unmeasured.
- UTF-16 files are skipped by the classifier as binary (a NUL byte), so a UTF-16 `.aspx`, `.bat` or `.ps1` is invisible (counted in `binary_skipped`).
- Gold labels: one adjudicator, six corpora, all of them seen during development (the Dnn and dbatools figures are optimistic); nothing here was measured on the real repository.

## Thresholds (proposed)

Precision lower bound at least 0.90 for each adapter's sample (measured 0.959, 0.949, 0.932 and 0.930 for the linker); every edge audited clean; recall tripwires on the exact counts above (Dnn: 166 `Inherits`, 110 controls, 26 handlers, 136 code-behind files; ef6: 13 templates and 17 `LastGenOutput`; dbatools: 17 script invocations); the classifier changes may not move the other eight corpora. The project owner should confirm or change them.
