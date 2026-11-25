# Test and status report: 2026-11-25

Snapshot of `main` at `1ed957a` (tag `phase-9b`). Everything below was measured on open-source stand-in corpora and synthetic fixtures. **Nothing has run on the
real repository**, so none of these numbers is a promise about it. Method and limits of each number are in the accuracy documents named in section 3.

## 1. Summary

| | |
|---|---|
| Phases tagged | 0, 0b, 1, 1.1, 2, 3, 4, 5, 6, 6b, 7, 8, 9 (stage 1), 9b, 10 (stage 1) |
| Full test suite on `main` | **1,767 passed, 5 skipped, 0 failed** (7 min 12 s; Python 3.12, macOS; run twice, same result) |
| CI on the last merged changes | 4 of 4 jobs green (Ubuntu and Windows, Python 3.10 and 3.12) on the head of every pull request that changed code |
| Code | 124 Python files, about 18,700 lines in `src/`; 97 test files, about 19,300 lines; 14 own JavaScript modules for the viewer |
| Documentation | 12 user-guide pages (`docs/`), 11 design and accuracy documents (`designs/`) |
| License | Apache-2.0 (`LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`) |
| Not done | real-repository run; Phase 9 stage 2 (needs owner decisions); MCP tool-choice measurement (needs a model run); incremental indexing (measured, not recommended for v1) |

## 2. Test results

### 2.1 By area (1,772 tests collected: 1,767 passed, 5 skipped)

| Area | Tests | What it covers |
|---|---|---|
| `unit/` | 1,430 | adapters, linkers, query library, MCP tools, viewer server, LLM layer (fake server only), installer, docs checked against code, license and notices guards |
| `e2e/` | 192 | whole builds on fixture repositories: iBATIS pipeline, UTF-16 files, scheduled rebuild with a running viewer and MCP engine, viewer lineage, LLM linker, MCP over stdio |
| `corpora/` | 111 | real open-source corpora (pinned commits, license-gated): resolution, structure, held-out SQL, license gate |
| `tsql-eval/`, `ibatis-eval/`, `codegraph-eval/`, `asp-vb6-eval/`, `phase8-eval/` | 35 | scoring each adapter against adjudicated gold labels, with Wilson 95% intervals |
| `spikes/` | 4 | the Phase 0 storage benchmark |
| Viewer JavaScript | 40 `node --test` tests, run from the Python suite | graph shaping, filters, DOT and Mermaid export and escaping |

### 2.2 The five skips

| Skip | Reason |
|---|---|
| 4 in `unit/test_install.py` | PowerShell is not installed on this Mac (the Windows installer script is syntax-checked on Windows CI only) |
| 1 in `corpora/test_license_gate.py` | the `com_xpcom` technology has no open-source corpus; fixtures only |

### 2.3 Continuous integration

- GitHub Actions runs Ubuntu and Windows on Python 3.10 and 3.12 for every push to `main` and every pull request. **macOS is disabled and manual-only** (owner decision, 2026-11-25).
- Merges used `[skip ci]` only where the exact tree had just passed on the pull request head.
- Problems CI found that local runs on macOS could not:

| Found by | Problem | Fix |
|---|---|---|
| Windows | an open SQLite file cannot be deleted | clear message, tests |
| Windows | two writers replacing one cache file raise `PermissionError` | an existing content-hash entry counts as success |
| Windows | the viewer served `/vendor/cytoscape.min.js::$DATA` (an NTFS data stream) | segments with a colon or a trailing dot or space are refused, on every platform |
| macOS and Windows, Python 3.10 | FTS5 search failed under the read-only authorizer | connect the index first; substring fallback with a note |
| Python 3.10 | numpy's license metadata differs | a named exception in the license test |
| Python 3.10 | an unreviewed dependency (`typing-extensions`) appeared | reviewed (PSF-2.0) and added to the notices table |

## 3. Accuracy evidence (stand-in corpora, AI-made labels)

Every label below was made by an AI assistant and has **not** been reviewed by a person. "Lower bound" is the lower end of the Wilson 95% interval; trust it, not the point value.

| Adapter | Precision (reviewed edges) | Recall | Corpus and note |
|---|---|---|---|
| T-SQL | 157 of 157, lower bound 0.976 | 68 of 68 items, lower bound 0.947 | WideWorldImporters, the corpus the scanner was developed on, so optimistic. Held-out corpora found four defect classes, all fixed |
| .NET and JavaScript (codegraph) | 94 of 94, lower bound 0.961 | 0.78 on the sample (interval 0.58 to 0.90); every miss is missing type inference | Dnn.Platform |
| iBATIS and services | 103 of 103, lower bound 0.964 | 351 of 354 call sites linked; the 3 others are ambiguous and listed | SqlBatis |
| Classic ASP, VB6, COM | 210 of 210, lower bound 0.982 | calls through untyped receivers: lower bounds 0.55 and 0.38 | QuickerSite, VBCorLib |
| Web markup, generators, pipelines | 290 of 291, lower bound 0.981 (web linker 76 of 77) | recall checks on exact counts | Orchard, Dnn.Platform |
| LLM linker (Phase 9) | not applicable | not applicable | 27 labels on a synthetic fixture and a mock adjudicator: this shows the tooling works and says **nothing** about model accuracy |

Proposed pass thresholds (still to be confirmed by the owner): precision lower bound 0.95, recall lower bound 0.90 for T-SQL; precision lower bound 0.90 for the other adapters.
Method for every adapter: closed-world resolution (a reference becomes an edge only if the repository defines the target), mechanical population audits, seeded adjudicated samples, independent recall counts.

## 4. Performance (measured on this laptop, local corpora)

| Corpus | Cold build | Warm build | Peak memory |
|---|---|---|---|
| Dnn.Platform, 6,653 files, with codegraph | 25.7 s | 26.7 s | 2.9 GB |
| Dnn.Platform, without codegraph | 3.7 s | 3.3 s | 109 MB |
| VBCorLib | 4.0 s | 3.5 s | 216 MB |

codegraph is 75 to 79% of a build and has no cache. A nightly full rebuild is the recommendation for v1; incremental indexing is not built (`designs/rebuild-performance.md`).
These are floors for the real repository, not predictions.

## 5. What was delivered, by phase

| Phase | Result |
|---|---|
| 0 to 1 | spikes and decisions, foundations (config, classifier, cache, SQLite schema v1, installers) |
| 2 to 5 | project and build graph, T-SQL, .NET and JavaScript, XML and iBATIS and services |
| 6, 6b | MCP server with 17 read-only tools; viewer (`legacy-graph serve`) |
| 7, 8 | classic ASP, VB6/COM; web markup, generators, pipelines |
| 9, 9b | cross-solution LLM linker (stage 1, no model); provider-agnostic layer: Claude, any OpenAI-compatible or Anthropic-compatible endpoint, `auto` and `pinned` model selection, per-model calibration, live-call gate. GitHub Copilot is supported only as an MCP client |
| 10 | user guide, `status` command, staged build publish (a failed build leaves the previous graph untouched), coverage breakdown, rebuild-cost measurement |
| Licensing | Apache-2.0; sqlfluff (MIT) is a core dependency with its two MPL-2.0 packages accepted and named in a test; third-party notices generated and checked |

## 6. Not verified

- **The real repository was never run.** Real size, encodings, SQLCMD variables, DACPAC references and non-UTF-8 files are untested.
- **No model has been called.** The LLM layer runs against a fake local server only; real providers, real answers and the code-fence behaviour of real models are untested.
- **MCP tool choice** (which of the 17 tools an agent picks) has not been measured with any model.
- **Windows and Python 3.10** are covered by CI only for the checks listed; the PowerShell and Task Scheduler recipes and the Windows database-swap retry were never run on a real machine.
- **The viewer** was looked at in headless Chrome only: not on a large graph, not with drag or touch, not in Firefox or Safari; there is no browser test in CI.
- **macOS** is not tested in CI any more.
- **Gold labels** have had no human review.

## 7. Open decisions and work

| Item | Needed from | Recommendation |
|---|---|---|
| First real-repository run | owner (access) | do this next; it settles half of this list |
| Phase 9 stage 2: provider and model, what may leave the machine, redaction, spending cap, who labels 50 to 100 calibration links | owner | no real call before these are decided |
| Confirm the accuracy thresholds | owner | 0.95 / 0.90 for T-SQL as proposed |
| Review the AI-made labels | a person | all 18 T-SQL recall files first, then 40 random edges and the risky kinds; about 3 to 4 hours |
| Roslyn adapter, column-level T-SQL lineage, cross-repository linking, streamable-HTTP transport | owner | defer all four; revisit after the real run |
| Confirm the right to publish the repository, and the copyright holder name | owner | before making the repository public |

## 8. How to reproduce

```
python install.py --dev --with-codegraph      # or: pip install -e . -r requirements-dev.txt ; (cd tools/node && npm ci --ignore-scripts)
cd tests && python -m pytest -q -p no:cacheprovider
```
Network corpora are downloaded at pinned commits and skipped when offline (`--corpora-offline`).
