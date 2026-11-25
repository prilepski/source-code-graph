"""The vendored frontend libraries: every file is in vendor/MANIFEST.json with its version, license, upstream and SHA-256; licenses are permissive; no ELK."""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest

from legacy_graph.viewer.assets import web_root

ALLOWED_LICENSES = {"MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC"}
FORBIDDEN_TEXT = ("GNU GENERAL PUBLIC", "GNU LESSER", "GNU AFFERO", "Eclipse Public License", "Mozilla Public License", "Server Side Public")
FORBIDDEN_NAMES = ("elk", "elkjs")
MIN_AGE_DAYS = 14


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def check_vendor(vendor: Path, today: date | None = None) -> list[str]:
    """Every problem found with a vendor directory (empty list: all good)."""
    problems: list[str] = []
    mf_path = vendor / "MANIFEST.json"
    if not mf_path.is_file():
        return ["MANIFEST.json is missing"]
    mf = json.loads(mf_path.read_text(encoding="utf-8"))
    listed = {e["path"]: e for e in mf.get("files", [])}
    on_disk = {p.name for p in vendor.iterdir() if p.is_file() and p.suffix in (".js", ".mjs", ".css", ".map", ".wasm")}
    for name in sorted(on_disk - set(listed)):
        problems.append(f"{name} is vendored but not in MANIFEST.json")
    for name, e in sorted(listed.items()):
        p = vendor / name
        for key in ("name", "version", "license", "upstream", "source", "sha256", "license_file", "published"):
            if not e.get(key):
                problems.append(f"{name}: manifest field {key!r} is missing")
        if not p.is_file():
            problems.append(f"{name} is in the manifest but missing on disk")
            continue
        if e.get("sha256") != sha256(p):
            problems.append(f"{name}: SHA-256 differs from the manifest")
        if e.get("license") not in ALLOWED_LICENSES:
            problems.append(f"{name}: license {e.get('license')!r} is not in the allow-list {sorted(ALLOWED_LICENSES)}")
        if any(bad in e.get("name", "").lower() for bad in FORBIDDEN_NAMES) or e.get("name", "").lower() in FORBIDDEN_NAMES:
            problems.append(f"{name}: ELK (EPL-2.0) must not be vendored")
        lic = vendor / e.get("license_file", "")
        if not lic.is_file():
            problems.append(f"{name}: license file {e.get('license_file')!r} is missing")
        try:
            published = date.fromisoformat(e.get("published", ""))
            if published > (today or date.today()) - timedelta(days=MIN_AGE_DAYS):
                problems.append(f"{name}: version {e.get('version')} was published {published}, less than {MIN_AGE_DAYS} days ago")
        except ValueError:
            problems.append(f"{name}: 'published' is not an ISO date")
    texts = {t["path"]: t["sha256"] for t in mf.get("license_texts", [])}
    lic_dir = vendor / "licenses"
    for p in sorted(lic_dir.glob("*")) if lic_dir.is_dir() else []:
        rel = f"licenses/{p.name}"
        if rel not in texts:
            problems.append(f"{rel} is shipped but not in the manifest")
        elif texts[rel] != sha256(p):
            problems.append(f"{rel}: SHA-256 differs from the manifest")
        body = p.read_text(encoding="utf-8", errors="replace").upper()
        for bad in FORBIDDEN_TEXT:
            if bad.upper() in body:
                problems.append(f"{rel}: mentions {bad!r}")
    for b in mf.get("bundled_in_dagre_min_js", []):
        if b.get("license") not in ALLOWED_LICENSES or not (vendor / b.get("license_file", "")).is_file():
            problems.append(f"bundled {b.get('name')}: license {b.get('license')!r} or its text is not acceptable")
    return problems


VENDOR = web_root() / "vendor"


def test_the_shipped_vendor_directory_is_clean():
    assert check_vendor(VENDOR) == []


def test_the_expected_libraries_are_vendored_and_elk_is_not():
    mf = json.loads((VENDOR / "MANIFEST.json").read_text(encoding="utf-8"))
    names = {e["name"] for e in mf["files"]}
    assert {"cytoscape", "cytoscape-dagre", "dagre", "cytoscape-fcose", "cytoscape-expand-collapse"} <= names
    assert not [n for n in names if "elk" in n.lower()]
    assert not list(VENDOR.glob("*elk*"))
    assert all(e["license"] in ALLOWED_LICENSES for e in mf["files"])
    assert all(e["source"].startswith("https://registry.npmjs.org/") for e in mf["files"]), "downloaded from the official npm registry"


def test_the_page_loads_exactly_the_vendored_scripts():
    html = (web_root() / "index.html").read_text(encoding="utf-8")
    import re
    scripts = re.findall(r'<script\s+src="vendor/([^"]+)"', html)
    mf = json.loads((VENDOR / "MANIFEST.json").read_text(encoding="utf-8"))
    assert sorted(scripts) == sorted(e["path"] for e in mf["files"])


# ---- the check itself must fail when it should (run on a throw-away copy)
@pytest.fixture()
def copy(tmp_path):
    dst = tmp_path / "vendor"
    shutil.copytree(VENDOR, dst)
    return dst


def test_an_unlisted_vendored_file_fails(copy):
    (copy / "sneaky.js").write_text("alert(1)", encoding="utf-8")
    assert any("sneaky.js is vendored but not in MANIFEST.json" in p for p in check_vendor(copy))


def test_a_changed_file_fails(copy):
    p = copy / "cytoscape.min.js"
    p.write_bytes(p.read_bytes() + b"\n/* tampered */")
    assert any("cytoscape.min.js: SHA-256 differs" in x for x in check_vendor(copy))


def test_a_missing_file_fails(copy):
    (copy / "dagre.min.js").unlink()
    assert any("dagre.min.js is in the manifest but missing" in x for x in check_vendor(copy))


@pytest.mark.parametrize("lic", ["GPL-3.0-only", "LGPL-2.1", "AGPL-3.0", "EPL-2.0", "MPL-2.0", "UNLICENSED", ""])
def test_a_license_outside_the_allow_list_fails(copy, lic):
    mf = json.loads((copy / "MANIFEST.json").read_text(encoding="utf-8"))
    mf["files"][0]["license"] = lic
    (copy / "MANIFEST.json").write_text(json.dumps(mf), encoding="utf-8")
    assert any("not in the allow-list" in x or "'license' is missing" in x or "manifest field 'license'" in x for x in check_vendor(copy))


def test_elk_by_name_fails(copy):
    mf = json.loads((copy / "MANIFEST.json").read_text(encoding="utf-8"))
    mf["files"][0]["name"] = "elkjs"
    (copy / "MANIFEST.json").write_text(json.dumps(mf), encoding="utf-8")
    assert any("ELK" in x for x in check_vendor(copy))


def test_a_copyleft_license_text_fails(copy):
    p = next((copy / "licenses").glob("*"))
    p.write_text("Eclipse Public License - v 2.0", encoding="utf-8")
    probs = check_vendor(copy)
    assert any("Eclipse Public License" in x for x in probs) and any("SHA-256 differs" in x for x in probs)


def test_a_release_younger_than_two_weeks_fails(copy):
    mf = json.loads((copy / "MANIFEST.json").read_text(encoding="utf-8"))
    mf["files"][0]["published"] = (date.today() - timedelta(days=3)).isoformat()
    (copy / "MANIFEST.json").write_text(json.dumps(mf), encoding="utf-8")
    assert any("less than 14 days ago" in x for x in check_vendor(copy))


def test_a_missing_license_file_fails(copy):
    next((copy / "licenses").glob("cytoscape-3*")).unlink()
    assert any("license file" in x and "missing" in x for x in check_vendor(copy))
