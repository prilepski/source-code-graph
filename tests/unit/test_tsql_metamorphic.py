"""The scanner must extract the same facts from the same SQL however it is formatted, commented, cased or ordered."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

import tsql_meta
import tsql_repo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tsql-eval"))
import corpus  # noqa: E402  (the 26 synthetic samples)


@pytest.mark.parametrize("name", sorted(corpus.S))
def test_synthetic_samples_are_invariant(name):
    assert tsql_meta.check(corpus.S[name]["sql"]) == []


@pytest.mark.parametrize("path", sorted(p for p in tsql_repo.FILES if p.endswith(".sql")))
def test_fixture_repository_files_are_invariant(path):
    assert tsql_meta.check(tsql_repo.FILES[path]) == []


def test_the_renderer_itself_preserves_tokens():
    sql = "SELECT 'a''b', [x]]y], \"q\" FROM dbo.T -- c\nGO\n:setvar A 1\nSELECT 1"
    for style in ("tight", "comments", "upper", "lower"):
        out = tsql_meta.render(sql, style)
        assert [t.text.casefold() for t in tsql_meta.tokenize(out)[0] if t.kind != "cmd"] == \
               [t.text.casefold() for t in tsql_meta.tokenize(sql)[0] if t.kind != "cmd"]


def test_unclosed_text_is_not_rendered():
    assert tsql_meta.render("select 'open", "tight") is None and tsql_meta.render("select /* open", "comments") is None


def test_the_check_detects_a_real_difference():
    """Guard against a vacuous check: a style that changes meaning must be reported."""
    base = tsql_meta.signature(tsql_meta.scan("SELECT * FROM dbo.A"))
    assert base != tsql_meta.signature(tsql_meta.scan("SELECT * FROM dbo.B"))
    assert base == tsql_meta.signature(tsql_meta.scan("select *\nfrom DBO.a -- same"))
