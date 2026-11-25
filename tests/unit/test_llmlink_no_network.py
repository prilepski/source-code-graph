"""Nothing about the user's code leaves the machine (design doc section 12, Phase 9 stage 1).

Two locks: no module of `legacy_graph/llmlink/` imports a network library or an LLM SDK (checked on the syntax tree, so a lazy import inside a
function counts too), and the pipeline runs with `socket` made to fail (tests/e2e/test_llmlink_pipeline.py::test_the_whole_stage_one_pipeline_opens_no_socket).
The package adds no runtime dependency either.
"""
from __future__ import annotations

import ast
import socket
import re
from pathlib import Path

import pytest

import legacy_graph.llmlink as pkg
from legacy_graph.llmlink import adjudicate as adj

PKG_DIR = Path(pkg.__file__).parent
FORBIDDEN = {"socket", "socketserver", "http", "urllib", "urllib3", "requests", "httpx", "aiohttp", "ssl", "ftplib", "smtplib", "telnetlib", "xmlrpc",
             "websocket", "websockets", "grpc", "asyncio",
             "anthropic", "openai", "cohere", "google", "vertexai", "boto3", "botocore", "azure", "mistralai", "litellm", "langchain", "ollama", "transformers"}


def imported_modules(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.add(node.module.split(".")[0])
    return out


def test_no_module_of_the_package_imports_a_network_library_or_an_llm_sdk():
    files = sorted(PKG_DIR.glob("*.py"))
    assert {f.name for f in files} >= {"adjudicate.py", "extract.py", "candidates.py", "loading.py", "queue.py", "calibrate.py", "cli.py", "pipeline.py"}
    bad = {f.name: sorted(imported_modules(f) & FORBIDDEN) for f in files if imported_modules(f) & FORBIDDEN}
    assert bad == {}


def test_the_scan_would_notice_a_forbidden_import(tmp_path):
    p = tmp_path / "x.py"
    p.write_text("def f():\n    import requests\n    from urllib.request import urlopen\n", encoding="utf-8")
    assert imported_modules(p) & FORBIDDEN == {"requests", "urllib"}


def test_no_runtime_dependency_was_added():
    text = (PKG_DIR.parents[2] / "pyproject.toml").read_text(encoding="utf-8")
    block = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.M | re.S).group(1)
    deps = {re.match(r"[A-Za-z0-9_.-]+", d).group(0).lower() for d in re.findall(r'"([^"]+)"', block)}
    # no LLM or HTTP library was added (the point of this test). sqlfluff and the chardet floor are the T-SQL parser and its license floor (2026-11-25).
    assert deps == {"pyyaml", "numpy", "sqlfluff", "chardet"}, deps


def test_the_stub_and_the_mock_open_no_socket(monkeypatch, tmp_path):
    def refuse(*a, **k):
        raise AssertionError("a network socket was opened")
    monkeypatch.setattr(socket, "socket", refuse)
    with pytest.raises(adj.ProviderNotConfigured):
        adj.get_adjudicator("none", "m")
    m = adj.MockAdjudicator()
    assert m.adjudicate(adj.build_request({"id": "r_1", "kind": "k", "family": "sql", "text": "t", "from": "f", "from_label": "File", "from_name": "n",
                                           "solution": "s"}, []))["choice"] == "none"
