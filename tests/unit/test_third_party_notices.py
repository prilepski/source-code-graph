"""The license file, NOTICE and THIRD_PARTY_NOTICES.md: present, correct, and impossible to leave stale.

A new dependency fails here until somebody has read its license and added it to the reviewed table in tools/third_party_notices.py.
"""
from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from importlib import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "third_party_notices.py"
APACHE_2_0_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"      # the canonical text published at apache.org

sys.path.insert(0, str(Path(__file__).parent))
from test_dependency_licenses import runtime_closure  # noqa: E402


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("third_party_notices_tool", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_license_file_is_the_unmodified_apache_2_0_text():
    data = (ROOT / "LICENSE").read_bytes().replace(b"\r\n", b"\n")           # a Windows checkout may have changed the line endings
    assert hashlib.sha256(data).hexdigest() == APACHE_2_0_SHA256
    assert data.lstrip().startswith(b"Apache License")


def test_notice_names_the_project_the_license_and_the_third_party_file():
    text = read("NOTICE")
    assert "Apache License, Version 2.0" in text and "THIRD_PARTY_NOTICES.md" in text and re.search(r"Copyright 20\d\d ", text)


def test_the_package_declares_the_license_and_ships_the_files():
    text = read("pyproject.toml")
    assert 'license = "Apache-2.0"' in text
    declared = re.search(r"license-files\s*=\s*\[(.*?)\]", text, re.S).group(1)
    files = re.findall(r'"([^"]+)"', declared)
    assert set(files) == {"LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"}
    assert all((ROOT / f).is_file() for f in files)
    # no classifier may contradict the SPDX expression (PEP 639 forbids both)
    assert "License ::" not in text


def test_installed_metadata_carries_the_license():
    md = metadata.distribution("legacy-graph").metadata
    assert md.get("License-Expression") == "Apache-2.0"


def test_generated_tables_are_up_to_date(tool):
    current = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert tool.render(current) == current, "run: python tools/third_party_notices.py --write"


def test_every_installed_runtime_dependency_has_been_reviewed(tool):
    closure = set(runtime_closure())
    closure.discard("legacy-graph")
    unreviewed = sorted(closure - set(tool.PYTHON_PACKAGES))
    assert not unreviewed, f"read the license of {unreviewed}, then add them to PYTHON_PACKAGES in tools/third_party_notices.py and run it with --write"


def test_the_reviewed_table_has_no_permissive_claim_that_the_package_contradicts(tool):
    """If a package's own metadata now says something copyleft that the reviewed table does not, fail."""
    from test_dependency_licenses import DENY, license_text
    for key, dist in runtime_closure().items():
        if key == "legacy-graph" or key not in tool.PYTHON_PACKAGES:
            continue
        reviewed = tool.PYTHON_PACKAGES[key][0]
        declared = license_text(dist)
        if DENY.search(declared):
            assert re.search(r"MPL", reviewed) and key in ("pathspec", "tqdm") or key == "numpy", f"{key}: metadata says {declared[:60]!r}, reviewed as {reviewed!r}"


def test_every_package_listed_for_a_platform_is_marked_so(tool):
    notes = {k: v[1] for k, v in tool.PYTHON_PACKAGES.items()}
    assert "Windows" in notes["colorama"] and "3.10" in notes["tomli"] and "3.10" in notes["exceptiongroup"] and "3.10" in notes["typing-extensions"]


def test_the_mpl_packages_are_described_where_users_will_look():
    text = read("THIRD_PARTY_NOTICES.md")
    for needle in ("MPL-2.0", "pathspec", "tqdm", "file-level", "unmodified"):
        assert needle in text
    assert "pathspec" in read("tests/unit/test_dependency_licenses.py")
