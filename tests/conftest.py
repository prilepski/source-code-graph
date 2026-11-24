"""Shared pytest setup.

License gate: before any test marked `corpus` runs, every open-source corpus in
tests/corpora/corpora.json is license-checked (tests/corpora/license_gate.py).
Corpora with a restrictive, missing, mismatching or unverifiable license are
dropped; tests that need them are skipped with the reason. Other tests are not
affected and do not touch the network.

Offline runs: pass --corpora-offline (or CORPORA_OFFLINE=1) to use cached
verdicts only; a corpus with no cached verdict is dropped (fail closed).

Writing a corpus test:

    @pytest.mark.corpus
    @pytest.mark.parametrize("tech", license_gate.technology_ids())
    def test_something(tech, corpus_verdict):
        ...   # only runs when the corpus for `tech` passed the gate
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "corpora"))
import license_gate  # noqa: E402


def pytest_addoption(parser):
    parser.addoption("--corpora-offline", action="store_true",
                     default=os.environ.get("CORPORA_OFFLINE") == "1",
                     help="use cached license verdicts only; drop corpora without one")


def pytest_configure(config):
    config.addinivalue_line("markers", "corpus: needs a license-approved open-source corpus (tests/corpora)")
    config.addinivalue_line("markers", "codegraph: runs the real codegraph executable (python install.py --with-codegraph); skipped when it is not installed")
    config._license_verdicts = None


def _codegraph_installed() -> bool:
    try:
        from legacy_graph.adapters.codegraph.adapter import locate_codegraph
        locate_codegraph()
        return True
    except Exception:
        return False


def pytest_collection_modifyitems(config, items):
    cg_items = [i for i in items if i.get_closest_marker("codegraph")]
    if cg_items and not _codegraph_installed():
        for item in cg_items:
            item.add_marker(pytest.mark.skip(reason="codegraph is not installed (python install.py --with-codegraph)"))
    corpus_items = [i for i in items if i.get_closest_marker("corpus")]
    if not corpus_items:
        return
    verdicts = license_gate.run_gate(offline=config.getoption("--corpora-offline"))
    config._license_verdicts = verdicts
    for item in corpus_items:
        tech = getattr(getattr(item, "callspec", None), "params", {}).get("tech")
        v = verdicts.get(tech)
        if v is None:
            item.add_marker(pytest.mark.skip(reason="corpus tests must be parametrised with `tech`"))
        elif v["status"] != "allowed":
            item.add_marker(pytest.mark.skip(reason=f"corpus '{tech}' not used: {v['status']} ({v['reason']})"))


@pytest.fixture
def corpus_verdict(request, pytestconfig):
    """License verdict (with pinned repo and ref) for the `tech` parameter of the current test."""
    return pytestconfig._license_verdicts[request.node.callspec.params["tech"]]


def pytest_terminal_summary(terminalreporter, config):
    verdicts = getattr(config, "_license_verdicts", None)
    if not verdicts:
        return
    terminalreporter.section("corpus license gate")
    for tid, v in verdicts.items():
        det = ",".join(v["detected"]) or "-"
        terminalreporter.write_line(f"{v['status']:8s} {tid:24s} {det:14s} {v['repo'] or '-'}"
                                    + ("" if v["status"] == "allowed" else f"  ({v['reason']})"))
