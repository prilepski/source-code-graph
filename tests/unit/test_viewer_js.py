"""The pure-JavaScript logic of the viewer (graph shaping, filters, DOT/Mermaid export, escaping, the API client, the source guard against unsafe sinks)
is tested with `node --test` (tests/js/*.test.mjs). Node 22 is installed in CI for codegraph; without Node these tests are skipped."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

JS_TESTS = sorted((Path(__file__).resolve().parents[1] / "js").glob("*.test.mjs"))


def test_the_js_test_files_exist():
    assert len(JS_TESTS) >= 5


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_node_tests_pass():
    p = subprocess.run(["node", "--test", *map(str, JS_TESTS)], capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "# fail 0" in p.stdout and "# pass" in p.stdout
