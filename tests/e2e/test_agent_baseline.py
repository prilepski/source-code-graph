"""The agent baseline (design doc Phase 6 exit criterion): baseline questions for SQL, .NET and iBATIS answered through the MCP tools with cited evidence.

The graph is built by the real adapters (project-build, tsql, xml, codegraph) and the link stage from the small repository in tests/baseline_repo.py.
Questions that need .NET need codegraph and are skipped without it (CI installs it).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

import baseline_repo
from baseline import runner
from baseline.questions import QUESTIONS, BY_ID
from legacy_graph.query import GraphStore, QueryEngine

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "designs" / "agent-baseline.md"


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    return runner.build_fixture(tmp_path_factory.mktemp("baseline_full"), with_dotnet=True)


@pytest.fixture(scope="module")
def sql_only(tmp_path_factory):
    return runner.build_fixture(tmp_path_factory.mktemp("baseline_sql"), with_dotnet=False)


def engine_of(fx) -> QueryEngine:
    return QueryEngine(GraphStore.from_output_dir(fx.out_dir))


@pytest.mark.codegraph
@pytest.mark.parametrize("q", QUESTIONS, ids=[q.id for q in QUESTIONS])
def test_baseline_question(q, full):
    outcome = runner.run_questions(engine_of(full), [q], full.repo_root)[0]
    assert outcome.passed, f"{q.id}: {q.question}\n  " + "\n  ".join(outcome.problems)


@pytest.mark.codegraph
def test_baseline_scores_every_area_fully(full):
    outcomes = runner.run_questions(engine_of(full), QUESTIONS, full.repo_root)
    s = runner.summary(outcomes)
    assert s["total"][0] == s["total"][1] == len(QUESTIONS), runner.render(outcomes)
    assert {"SQL", ".NET", "iBATIS", "cross-technology", "trust"} <= set(s["areas"])
    print("\n" + runner.render(outcomes))


@pytest.mark.parametrize("q", [q for q in QUESTIONS if not q.needs_dotnet], ids=[q.id for q in QUESTIONS if not q.needs_dotnet])
def test_baseline_questions_that_need_no_codegraph(q, sql_only):
    """The SQL, project and iBATIS-to-SQL questions run on every machine, with or without codegraph."""
    outcome = runner.run_questions(engine_of(sql_only), [q], sql_only.repo_root, with_dotnet=False)[0]
    assert outcome.passed, f"{q.id}: {q.question}\n  " + "\n  ".join(outcome.problems)


def test_without_codegraph_the_dotnet_questions_are_skipped_not_failed(sql_only):
    outcomes = runner.run_questions(engine_of(sql_only), QUESTIONS, sql_only.repo_root, with_dotnet=False)
    assert all(o.skipped for o in outcomes if o.q.needs_dotnet) and all(o.passed for o in outcomes if not o.q.needs_dotnet)


def test_every_question_names_its_expected_answer_and_a_known_tool():
    from legacy_graph.mcp import BY_NAME
    for q in QUESTIONS:
        assert q.answer and "?" in q.question and q.tool in BY_NAME and q.area, q.id
    assert len(QUESTIONS) >= 20 and len({q.area for q in QUESTIONS}) == 5


def test_the_documentation_lists_every_question():
    text = DOC.read_text(encoding="utf-8")
    missing = [q.id for q in QUESTIONS if f"| {q.id} |" not in text]
    assert not missing, f"designs/agent-baseline.md does not list {missing}; regenerate with: python tests/baseline/runner.py --markdown"
    for q in QUESTIONS:
        assert q.question in text, q.id


# ---------------------------------------------------------------------------------------------------------- the iBATIS data is the real adapter's
def test_ibatis_statements_come_from_the_xml_adapter_and_the_link_stage(sql_only):
    with GraphStore.from_output_dir(sql_only.out_dir).raw_connection() as con:
        producers = {r[0].split("@")[0] for r in con.execute("SELECT p.name FROM nodes n JOIN producers p ON p.id = n.producer_id WHERE n.key LIKE 'ibatis:%'")}
        edge_producers = {r[0].split("@")[0] for r in con.execute("SELECT producer FROM v_edges_named WHERE src_key LIKE 'ibatis:%' AND rel IN ('MAPS_TO', 'READS', 'EXECUTES')")}
    assert producers == {"xml"} and edge_producers and not any("synthetic" in p for p in edge_producers)


def test_runner_script_runs_and_scores(tmp_path):
    import subprocess
    p = subprocess.run([sys.executable, str(Path(runner.HERE) / "runner.py"), "--out", str(tmp_path / "b"), "--no-dotnet"], capture_output=True, timeout=300)
    out = p.stdout.decode("utf-8")
    assert p.returncode == 0, p.stderr.decode()[-800:] + out[-800:]
    assert re.search(r"\| \*\*All\*\* \| \*\*\d+\*\* \| \*\*\d+\*\* \|", out) and "[FAIL]" not in out and "[skipped]" in out
