"""Keeps the generated tables of THIRD_PARTY_NOTICES.md in step with the repository.

    python tools/third_party_notices.py --check    exit 1 if a generated block differs from what the repository says (CI runs this as a test)
    python tools/third_party_notices.py --write    rewrite the generated blocks in place

Four blocks are generated, each between `<!-- BEGIN GENERATED: name -->` and `<!-- END GENERATED: name -->`:
  vendored   the JavaScript libraries copied into the viewer (from vendor/MANIFEST.json and the license texts next to them)
  python     the Python packages installed from PyPI (a reviewed table: a package that is not in it is a failure, so a new dependency
             cannot arrive without somebody reading its license)
  npm        the pinned codegraph and its platform packages (from tools/node/package-lock.json)
  corpora    the open-source repositories downloaded for tests only (from tests/corpora/corpora.json)
The text around the blocks is written by hand. Standard library only.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
VENDOR = ROOT / "src" / "legacy_graph" / "viewer" / "web" / "vendor"

# The reviewed table of Python packages: key (normalised name) -> (SPDX license expression, where it applies / note).
# Reviewed by hand against each package's own metadata. A new package fails the tests until it is added here.
PYTHON_PACKAGES: dict[str, tuple[str, str]] = {
    "chardet": ("0BSD", "versions before 7 are LGPL; pyproject.toml requires chardet>=7"),
    "click": ("BSD-3-Clause", ""),
    "colorama": ("BSD-3-Clause", "Windows only"),
    "diff-cover": ("Apache-2.0", ""),
    "exceptiongroup": ("MIT", "Python 3.10 only"),
    "iniconfig": ("MIT", ""),
    "jinja2": ("BSD-3-Clause", ""),
    "markupsafe": ("BSD-3-Clause", ""),
    "numpy": ("BSD-3-Clause", "binary wheels bundle other libraries; see the numpy note"),
    "packaging": ("Apache-2.0 OR BSD-2-Clause", ""),
    "pathspec": ("MPL-2.0", "file-level copyleft; installed unmodified; see the MPL note"),
    "platformdirs": ("MIT", ""),
    "pluggy": ("MIT", ""),
    "pygments": ("BSD-2-Clause", ""),
    "pytest": ("MIT", "required by sqlfluff"),
    "pyyaml": ("MIT", ""),
    "regex": ("Apache-2.0 AND CNRI-Python", ""),
    "sqlfluff": ("MIT", "the T-SQL parser"),
    "tblib": ("BSD-2-Clause", ""),
    "tomli": ("MIT", "Python 3.10 only"),
    "typing-extensions": ("PSF-2.0", "Python 3.10 only (required by exceptiongroup)"),
    "tqdm": ("MPL-2.0 AND MIT", "file-level copyleft for the MPL part; installed unmodified; see the MPL note"),
}


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|")


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(_md_escape(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def vendored_block() -> str:
    manifest = json.loads((VENDOR / "MANIFEST.json").read_text(encoding="utf-8"))
    rows, listed = [], set()
    for f in manifest["files"]:
        listed.add(f["license_file"].split("/")[-1])
        rows.append([f"{f['name']} {f['version']}", f["license"], f"[{f['upstream'].removeprefix('https://')}]({f['upstream']})",
                     f"`src/legacy_graph/viewer/web/vendor/{f['license_file']}`"])
    # libraries that are bundled inside one of the files above (their license texts sit in the same folder)
    for p in sorted((VENDOR / "licenses").glob("*.LICENSE.txt")):
        if p.name in listed:
            continue
        name_version = p.name.removesuffix(".LICENSE.txt").rsplit("-", 1)
        rows.append([f"{name_version[0]} {name_version[1]}", "MIT", "bundled inside `dagre.min.js`", f"`src/legacy_graph/viewer/web/vendor/licenses/{p.name}`"])
    return table(["Library", "License", "Upstream", "License text in this repository"], rows)


def python_block() -> str:
    rows = [[f"`{name}`", lic, note] for name, (lic, note) in sorted(PYTHON_PACKAGES.items())]
    return table(["Package", "License", "Note"], rows)


def npm_block() -> str:
    lock = json.loads((ROOT / "tools" / "node" / "package-lock.json").read_text(encoding="utf-8"))
    rows = []
    for key, pkg in sorted(lock["packages"].items()):
        if not key:
            continue
        name = key.removeprefix("node_modules/")
        rows.append([f"`{name}`", pkg.get("version", ""), pkg.get("license", "unknown")])
    return table(["Package", "Version", "License"], rows)


def corpora_block() -> str:
    data = json.loads((ROOT / "tests" / "corpora" / "corpora.json").read_text(encoding="utf-8"))
    repos: dict[str, str] = {}
    for tech in data["technologies"]:
        repo = tech.get("repo")
        if repo and repo.get("url"):
            repos[repo["url"]] = repo.get("license", "unknown")
    rows = [[f"[{url.removeprefix('https://github.com/')}]({url})", lic] for url, lic in sorted(repos.items(), key=lambda kv: kv[0].lower())]
    return table(["Repository", "License"], rows)


BLOCKS = {"vendored": vendored_block, "python": python_block, "npm": npm_block, "corpora": corpora_block}


def render(text: str) -> str:
    for name, build in BLOCKS.items():
        pattern = re.compile(rf"(<!-- BEGIN GENERATED: {name} -->\n).*?(<!-- END GENERATED: {name} -->)", re.S)
        if not pattern.search(text):
            raise SystemExit(f"{NOTICES.name}: the generated block '{name}' is missing")
        text = pattern.sub(lambda m: m.group(1) + build() + "\n" + m.group(2), text)
    return text


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else "--check"
    current = NOTICES.read_text(encoding="utf-8")
    wanted = render(current)
    if mode == "--write":
        if wanted != current:
            NOTICES.write_text(wanted, encoding="utf-8", newline="\n")
            print(f"{NOTICES.name} updated")
        return 0
    if wanted != current:
        print(f"{NOTICES.name} is out of date; run: python tools/third_party_notices.py --write")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
