"""Guard against copyleft dependencies in the product (design doc risk table: a GPL library such as igraph must not slip in).

Only the runtime dependencies of `legacy-graph` (transitively) are checked. Test, spike and benchmark tools are not part of the product.
"""
from __future__ import annotations

import re
from importlib import metadata

import pytest
from packaging.requirements import Requirement

DENY = re.compile(r"\b(A?L?GPL)\b|GNU (General|Lesser|Library|Affero)|\bMPL\b|Mozilla Public|\bEPL\b|Eclipse Public|\bSSPL\b|\bCC-BY-NC", re.I)
ALLOW = re.compile(r"\b(MIT|BSD|Apache|ISC|Unlicense|Zlib|PSF|Python Software Foundation|CC0|0BSD|HPND)\b", re.I)
# Packages whose metadata carries no usable license text; each entry needs a reason and a license verified by hand.
VERIFIED_BY_HAND: dict[str, str] = {}


def license_text(dist: metadata.Distribution) -> str:
    md = dist.metadata
    parts = [md.get("License-Expression") or "", md.get("License") or ""]
    parts += [c for c in (md.get_all("Classifier") or []) if c.startswith("License ::")]
    return " ".join(p for p in parts if p).strip()


def classify(text: str) -> str:
    """'denied', 'allowed' or 'unknown'."""
    if DENY.search(text):
        return "denied"
    return "allowed" if ALLOW.search(text) else "unknown"


def runtime_closure(root: str = "legacy-graph") -> dict[str, metadata.Distribution]:
    seen: dict[str, metadata.Distribution] = {}
    todo = [root]
    while todo:
        name = todo.pop()
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in seen:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue                                    # an optional or platform-specific dependency that is not installed
        seen[key] = dist
        for req_text in dist.requires or []:
            req = Requirement(req_text)
            if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                continue
            todo.append(req.name)
    return seen


@pytest.mark.parametrize("text,expected", [
    ("MIT", "allowed"), ("BSD-3-Clause", "allowed"), ("Apache Software License", "allowed"),
    ("License :: OSI Approved :: MIT License", "allowed"),
    ("GNU General Public License (GPL)", "denied"), ("GPL-2.0-or-later", "denied"), ("LGPL-3.0", "denied"),
    ("GNU Lesser General Public License v3", "denied"), ("AGPL-3.0", "denied"), ("MPL-2.0", "denied"),
    ("MIT OR GPL-2.0", "denied"),                        # dual-licensed with a copyleft option: review by hand
    ("", "unknown"), ("Proprietary", "unknown"),
])
def test_license_classifier(text, expected):
    assert classify(text) == expected


def test_runtime_dependencies_have_permissive_licenses():
    deps = runtime_closure()
    assert "legacy-graph" in deps and "pyyaml" in deps
    problems = []
    for key, dist in sorted(deps.items()):
        if key == "legacy-graph":
            continue
        text = license_text(dist)
        verdict = classify(text)
        if key in VERIFIED_BY_HAND:
            continue
        if verdict != "allowed":
            problems.append(f"{key}: {verdict} ({text[:80]!r})")
    assert not problems, "dependency license check failed:\n  " + "\n  ".join(problems)
