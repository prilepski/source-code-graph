# Third-party notices

Legacy Graph is licensed under the Apache License 2.0 (see [LICENSE](LICENSE) and [NOTICE](NOTICE)). It is free for anyone to use, including on
commercial code. This file lists everything else that ships with it, is installed with it, or is used to test it, and the license of each.
There are four groups, because they carry different obligations:

| Group | Is it in this repository or in a package of it? | What the license asks |
|---|---|---|
| 1. Copied into the repository (viewer libraries) | Yes | Keep the copyright and license text: they are in the folder named below |
| 2. Installed from PyPI by `pip` | No: pip fetches them when you install | Nothing of this project; their own terms apply to them |
| 3. Downloaded by the installer or by `npm ci` | No | Nothing of this project; their own terms apply to them |
| 4. Open-source repositories downloaded for tests | No, and never packaged | None (read-only test inputs, license-checked before use) |

Each table below is generated from the repository itself (`python tools/third_party_notices.py --write`), and a test fails if it goes stale or if a
new dependency appears that nobody has reviewed. The text around the tables is written by hand.

## 1. Copied into this repository: the viewer's JavaScript libraries

Served by `legacy-graph serve` from `src/legacy_graph/viewer/web/vendor/`. All are MIT-licensed. Their exact versions, source archives, integrity
hashes and release dates are in `vendor/MANIFEST.json`, and each license text, with its copyright line, is next to them in `vendor/licenses/`.

<!-- BEGIN GENERATED: vendored -->
| Library | License | Upstream | License text in this repository |
|---|---|---|---|
| cytoscape 3.34.4 | MIT | [github.com/cytoscape/cytoscape.js](https://github.com/cytoscape/cytoscape.js) | `src/legacy_graph/viewer/web/vendor/licenses/cytoscape-3.34.4.LICENSE.txt` |
| dagre 0.8.5 | MIT | [github.com/dagrejs/dagre](https://github.com/dagrejs/dagre) | `src/legacy_graph/viewer/web/vendor/licenses/dagre-0.8.5.LICENSE.txt` |
| cytoscape-dagre 2.5.0 | MIT | [github.com/cytoscape/cytoscape.js-dagre](https://github.com/cytoscape/cytoscape.js-dagre) | `src/legacy_graph/viewer/web/vendor/licenses/cytoscape-dagre-2.5.0.LICENSE.txt` |
| layout-base 2.0.1 | MIT | [github.com/iVis-at-Bilkent/layout-base](https://github.com/iVis-at-Bilkent/layout-base) | `src/legacy_graph/viewer/web/vendor/licenses/layout-base-2.0.1.LICENSE.txt` |
| cose-base 2.2.0 | MIT | [github.com/iVis-at-Bilkent/cose-base](https://github.com/iVis-at-Bilkent/cose-base) | `src/legacy_graph/viewer/web/vendor/licenses/cose-base-2.2.0.LICENSE.txt` |
| cytoscape-fcose 2.2.0 | MIT | [github.com/iVis-at-Bilkent/cytoscape.js-fcose](https://github.com/iVis-at-Bilkent/cytoscape.js-fcose) | `src/legacy_graph/viewer/web/vendor/licenses/cytoscape-fcose-2.2.0.LICENSE.txt` |
| cytoscape-expand-collapse 4.1.1 | MIT | [github.com/iVis-at-Bilkent/cytoscape.js-expand-collapse](https://github.com/iVis-at-Bilkent/cytoscape.js-expand-collapse) | `src/legacy_graph/viewer/web/vendor/licenses/cytoscape-expand-collapse-4.1.1.LICENSE.txt` |
| graphlib 2.1.8 | MIT | bundled inside `dagre.min.js` | `src/legacy_graph/viewer/web/vendor/licenses/graphlib-2.1.8.LICENSE.txt` |
| lodash 4.17.21 | MIT | bundled inside `dagre.min.js` | `src/legacy_graph/viewer/web/vendor/licenses/lodash-4.17.21.LICENSE.txt` |
<!-- END GENERATED: vendored -->

## 2. Python packages installed from PyPI

Not copied into this repository or into a wheel or source archive of it: `pip` installs them from PyPI on the user's machine, unmodified. A package
marked "Windows only" or "Python 3.10 only" is installed only there. `sqlfluff` and its requirements (`pathspec`, `tqdm`, `chardet`, `pytest` and the rest of
the table) are installed with the tool.

<!-- BEGIN GENERATED: python -->
| Package | License | Note |
|---|---|---|
| `chardet` | 0BSD | versions before 7 are LGPL; pyproject.toml requires chardet>=7 |
| `click` | BSD-3-Clause |  |
| `colorama` | BSD-3-Clause | Windows only |
| `diff-cover` | Apache-2.0 |  |
| `exceptiongroup` | MIT | Python 3.10 only |
| `iniconfig` | MIT |  |
| `jinja2` | BSD-3-Clause |  |
| `markupsafe` | BSD-3-Clause |  |
| `numpy` | BSD-3-Clause | binary wheels bundle other libraries; see the numpy note |
| `packaging` | Apache-2.0 OR BSD-2-Clause |  |
| `pathspec` | MPL-2.0 | file-level copyleft; installed unmodified; see the MPL note |
| `platformdirs` | MIT |  |
| `pluggy` | MIT |  |
| `pygments` | BSD-2-Clause |  |
| `pytest` | MIT | required by sqlfluff |
| `pyyaml` | MIT |  |
| `regex` | Apache-2.0 AND CNRI-Python |  |
| `sqlfluff` | MIT | the T-SQL parser |
| `tblib` | BSD-2-Clause |  |
| `tomli` | MIT | Python 3.10 only |
| `tqdm` | MPL-2.0 AND MIT | file-level copyleft for the MPL part; installed unmodified; see the MPL note |
| `typing-extensions` | PSF-2.0 | Python 3.10 only (required by exceptiongroup) |
<!-- END GENERATED: python -->

Each package's own license text and copyright holders are in its distribution (`<site-packages>/<name>-<version>.dist-info/`) and on its PyPI page
(`https://pypi.org/project/<name>/`).

**MPL-2.0 (`pathspec`, and the MPL-licensed part of `tqdm`).** The Mozilla Public License 2.0 is a file-level ("weak") copyleft license. Its terms apply to the files
under that license. They do not reach the other files of this project, or the code you analyse with it, or the graphs it writes. This project uses both
packages as unmodified libraries installed from PyPI and contains no copy of their files. If you redistribute them yourself (for example inside a container
image or an installer), keep their license notices and make their source available: it is on the packages' PyPI pages. If you modify one of those files and
distribute it, the MPL requires you to publish your modification of that file under the MPL. The license text is at <https://www.mozilla.org/en-US/MPL/2.0/>.
The license test (`tests/unit/test_dependency_licenses.py`) names these two packages explicitly; any other non-permissive package fails the build.

**numpy.** numpy itself is BSD-3-Clause. Some of its binary wheels contain the shared libraries they were built with: `libgfortran` (GPL-3.0 with the GCC
Runtime Library Exception, which allows use under any terms) and `libquadmath` (LGPL-2.1-or-later). They are separate libraries inside numpy's wheel; this project
does not link to them, modify them or copy them. A test fails if a numpy wheel starts to bundle a license that nobody has reviewed.

## 3. Downloaded by the installer or by `npm ci`

| Tool | Version | License | Where it comes from |
|---|---|---|---|
| codegraph (`@colbymchenry/codegraph` and its platform packages) | 1.6.2 | MIT | npm; pinned with integrity hashes in `tools/node/package-lock.json`; installed by `install.py --with-codegraph` or `npm ci --ignore-scripts` |
| ANTLR 4 tool (`antlr4-complete.jar`) and `antlr4-python3-runtime` | 4.13.2 | BSD-3-Clause | Maven Central and PyPI; only with `install.py --with-antlr`, and only for the Phase 0 grammar checks; pinned with checksums in `tools.lock.json` |

The packages npm installs for codegraph (from `tools/node/package-lock.json`):

<!-- BEGIN GENERATED: npm -->
| Package | Version | License |
|---|---|---|
| `@colbymchenry/codegraph` | 1.6.2 | MIT |
| `@colbymchenry/codegraph-darwin-arm64` | 1.6.2 | MIT |
| `@colbymchenry/codegraph-darwin-x64` | 1.6.2 | MIT |
| `@colbymchenry/codegraph-linux-arm64` | 1.6.2 | MIT |
| `@colbymchenry/codegraph-linux-x64` | 1.6.2 | MIT |
| `@colbymchenry/codegraph-win32-arm64` | 1.6.2 | MIT |
| `@colbymchenry/codegraph-win32-x64` | 1.6.2 | MIT |
<!-- END GENERATED: npm -->

## 4. Open-source repositories used only as test inputs

The test suite downloads these repositories at a pinned commit, reads them, and discards them. None of their content is copied into this repository,
and none of it is in any package of it. A repository is used only if its license is on the allow-list (MIT, BSD-2-Clause, BSD-3-Clause, Apache-2.0, ISC,
Unlicense, CC0-1.0, Zlib) and the license text matches; otherwise the test skips it (`tests/corpora/license_gate.py`).

<!-- BEGIN GENERATED: corpora -->
| Repository | License |
|---|---|
| [codesmithtools/Templates](https://github.com/codesmithtools/Templates) | Apache-2.0 |
| [dataplat/dbatools](https://github.com/dataplat/dbatools) | MIT |
| [dnnsoftware/Dnn.Platform](https://github.com/dnnsoftware/Dnn.Platform) | MIT |
| [dotnet/ef6](https://github.com/dotnet/ef6) | MIT |
| [dotnet/wcf](https://github.com/dotnet/wcf) | MIT |
| [kellyethridge/VBCorLib](https://github.com/kellyethridge/VBCorLib) | MIT |
| [microsoft/sql-server-samples](https://github.com/microsoft/sql-server-samples) | MIT |
| [olahallengren/sql-server-maintenance-solution](https://github.com/olahallengren/sql-server-maintenance-solution) | MIT |
| [OrchardCMS/Orchard](https://github.com/OrchardCMS/Orchard) | BSD-3-Clause |
| [PieterCooreman/QuickerSite](https://github.com/PieterCooreman/QuickerSite) | MIT |
| [rasitha1/SqlBatis](https://github.com/rasitha1/SqlBatis) | Apache-2.0 |
<!-- END GENERATED: corpora -->

The test fixtures that are in this repository were written for this project.

## How this file is kept correct

- `python tools/third_party_notices.py --check` fails if a generated table differs from the repository (the viewer manifest, the npm lockfile, the corpora list).
- `tests/unit/test_third_party_notices.py` fails if the installed Python dependencies include a package that is not in the reviewed table of group 2, or if a
  file referenced here is missing.
- To add a dependency: add it to `pyproject.toml`, read its license, add it to `PYTHON_PACKAGES` in `tools/third_party_notices.py`, and run the tool with `--write`.
