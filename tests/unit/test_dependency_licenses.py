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
VERIFIED_BY_HAND: dict[str, str] = {
    "numpy": "numpy is BSD-3-Clause (classifier 'BSD License' / License-Expression). On Python 3.10 pip installs numpy 2.2.x, whose License field embeds the notices "
             "of the libraries its binary wheels vendor: libgfortran (GPL-3.0 with the GCC Runtime Library Exception, which permits use under any terms) and "
             "libquadmath (LGPL-2.1-or-later, a shared library inside the wheel). test_numpy_bundled_licenses_are_the_known_ones fails if anything else appears. "
             "Accepted by the Phase 6 author; needs the project owner's confirmation (see the design doc risk table).",
}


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


# ---- the optional T-SQL parser extra (`pip install legacy-graph[tsql-parser]`) is not part of the core closure above, so it is checked here.
# sqlfluff itself is MIT; two of its dependencies are MPL-2.0 (file-level copyleft, unmodified use as a library). They are the reason it is
# an extra and not a core dependency. Any NEW non-permissive package in its closure must fail this test, not slip in unnoticed.
KNOWN_MPL_IN_TSQL_PARSER = {"pathspec", "tqdm"}


def test_optional_tsql_parser_closure_has_no_unexpected_copyleft():
    try:
        deps = runtime_closure("sqlfluff")
    except Exception:                                         # pragma: no cover
        pytest.skip("sqlfluff is not installed")
    if "sqlfluff" not in deps:
        pytest.skip("sqlfluff is not installed")
    problems, mpl = [], set()
    for key, dist in sorted(deps.items()):
        text = license_text(dist)
        verdict = classify(text)
        if verdict == "allowed":
            continue
        if key in KNOWN_MPL_IN_TSQL_PARSER and re.search(r"\bMPL\b|Mozilla Public", text, re.I):
            mpl.add(key)
            continue
        problems.append(f"{key}: {verdict} ({text[:80]!r})")
    assert not problems, "unexpected license in the sqlfluff closure:\n  " + "\n  ".join(problems)
    assert mpl <= KNOWN_MPL_IN_TSQL_PARSER


def test_sqlfluff_is_not_a_core_dependency():
    core = {re.sub(r"[-_.]+", "-", name).lower() for name in runtime_closure()}
    assert "sqlfluff" not in core and "pathspec" not in core and "tqdm" not in core


# ---- Phase 6: the query library's in-memory graph is numpy only. scipy is deliberately NOT a dependency (one fewer package whose wheels vendor GCC runtime
# libraries, and the graph is unweighted so csgraph buys nothing). The MCP SDK is not used either (own stdio JSON-RPC).
def test_query_library_depends_on_numpy_only():
    core = {re.sub(r"[-_.]+", "-", name).lower() for name in runtime_closure()}
    assert "numpy" in core
    assert not core & {"scipy", "igraph", "rustworkx", "networkx", "mcp"}


def test_numpy_bundled_licenses_are_the_known_ones():
    """numpy's wheel metadata (versions that embed third-party notices) may name only these licenses; a new one must be reviewed by hand."""
    known = {"BSD-3-Clause", "BSD-3", "BSD-2-Clause", "MIT", "Zlib", "Apache 2.0", "Apache-2.0", "BSD-3-Clause-Attribution", "0BSD", "CC0-1.0",
             "GPL-3.0-with-GCC-exception", "GPL-3.0-or-later WITH GCC-exception-3.1", "LGPL-2.1-or-later"}
    dist = metadata.distribution("numpy")
    declared = (dist.metadata.get("License-Expression") or "") + " ".join(c for c in (dist.metadata.get_all("Classifier") or []) if c.startswith("License ::"))
    assert ALLOW.search(declared) and not DENY.search(declared), declared
    found = set(re.findall(r"^\s+License: (.+?)\s*$", dist.metadata.get("License") or "", re.M))
    assert found <= known, f"numpy now bundles unreviewed licenses: {sorted(found - known)}"
