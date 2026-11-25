"""Build the baseline fixture graph, run the questions through the MCP server's tool-call path, and score them.

No language model is involved: a question passes when the tool's answer contains the expected facts AND every expected fact is cited
(file, line, producer, evidence class, confidence, and a snippet for anything read from source), AND the citation is real: the cited line
exists in the fixture repository and contains the snippet.

    python tests/baseline/runner.py [--out DIR] [--no-dotnet] [--markdown FILE]       # exit code 1 if any question fails

Library use: `build_fixture(tmp)` then `run_questions(engine, questions, repo_root)`.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))                         # tests/: baseline_repo, tsql_repo

import baseline_repo                                         # noqa: E402
from legacy_graph import config, orchestrator               # noqa: E402
from legacy_graph.mcp.server import Server                  # noqa: E402
from legacy_graph.query import GraphStore, QueryEngine       # noqa: E402

REPO = "shop"
STRUCTURAL = {"CONTAINS", "HAS_COLUMN", "MEMBER_OF_PROJECT", "PART_OF_SOLUTION"}
# Snippet conventions the check tolerates (descriptor snippets are checked for file and line only): codegraph edges carry "<callee> [<resolution kind>]" (the callee must be on the line); project edges carry the
# start tag of the element; the tsql adapter's DEPENDS_ON snippets describe the dependency ("trigger on dbo.Orders", "HISTORY_TABLE = dbo.Orders_History"); they are not the
# text of the cited line, so only the file and line are checked for them.
DESCRIPTIVE_SNIPPETS = {"DEPENDS_ON"}
DESCRIPTIVE_PRODUCERS = ("linker-",)          # the link stage cites a line with a descriptor (`iBATIS statement "Orders.SaveOrder"`, `procedure statement`)


@dataclass
class Fixture:
    out_dir: Path
    repo_root: Path
    with_dotnet: bool
    result: object = None


def build_fixture(tmp: Path, with_dotnet: bool = True) -> Fixture:
    """The real adapters (project-build, tsql, xml and, with_dotnet, codegraph) and the link stage, on the fixture repository."""
    tmp = Path(tmp)
    repo = baseline_repo.write_repo(tmp / "src" / REPO)
    adapters = [{"builtin": "project-build"}, {"builtin": "tsql"}, {"builtin": "xml"}] + ([{"builtin": "codegraph"}] if with_dotnet else [])
    cfg = tmp / "config.json"
    cfg.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out")}, "repositories": [{"name": REPO, "path": str(repo)}],
                               "adapters": adapters}), encoding="utf-8")
    res = orchestrator.run_build(config.load_config(cfg))
    assert res.assembled.rejections == [], [r.reason for r in res.assembled.rejections][:5]
    return Fixture(tmp / "out", repo, with_dotnet, res)


@dataclass(frozen=True)
class Q:
    id: str
    area: str                                   # SQL, .NET, iBATIS (synthetic data), cross-technology, trust
    question: str
    tool: str
    args: dict
    status: str = "ok"
    nodes: tuple = ()                           # node ids that must be in the answer's nodes or candidates
    absent: tuple = ()                          # node ids that must not be
    cited: tuple = ()                           # (src, rel, dst, file, line): edges that must be in the answer, with this exact citation (file/line None = any)
    check: object = None                        # extra: callable(result) -> list of problems
    needs_dotnet: bool = False
    answer: str = ""                            # the expected answer in words, for the documentation


@dataclass
class Outcome:
    q: Q
    problems: list = field(default_factory=list)
    skipped: bool = False

    @property
    def passed(self) -> bool:
        return not self.problems and not self.skipped


def call_tool(server: Server, name: str, args: dict) -> tuple[dict, bool]:
    r = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
    return r["structuredContent"], r["isError"]


def _norm(s: str) -> str:
    return re.sub(r"[\s\[\]\"'`]", "", s).casefold()


def citation_problem(repo_root: Path, edge: dict) -> str | None:
    """None when the cited file and line exist and the line holds the snippet (ignoring brackets, quotes, whitespace and case)."""
    f, line, snip = edge.get("file"), edge.get("line"), edge.get("snippet")
    if not f or not line:
        return f"{edge['src']} -{edge['rel']}-> {edge['dst']} has no file/line"
    rel = f.split("/", 1)[1] if "/" in f else f
    p = repo_root / rel
    if not p.is_file():
        return f"cited file {f} does not exist"
    lines = p.read_bytes().decode("utf-8", errors="replace").splitlines()
    if not 1 <= line <= len(lines):
        return f"{f}:{line} is outside the file ({len(lines)} lines)"
    if snip and edge["rel"] not in DESCRIPTIVE_SNIPPETS and not str(edge.get("producer", "")).startswith(DESCRIPTIVE_PRODUCERS):
        core = snip.split(" [")[0] if edge.get("evidence_class") == "codegraph" else snip       # codegraph snippets are "<callee> [<resolution kind>]"
        want = re.sub(r"/?>$", "", _norm(core))                                                  # project snippets are the start tag, the line may end "/>"
        if want not in re.sub(r"/?>$", "", _norm(lines[line - 1])):
            return f"{f}:{line} does not contain the snippet {snip!r}; the line is {lines[line - 1].strip()!r}"
    return None


def evaluate(q: Q, res: dict, is_error: bool, repo_root: Path) -> list[str]:
    problems: list[str] = []
    if is_error:
        return [f"tool error: {res.get('message')}"]
    if res.get("status") != q.status:
        problems.append(f"status {res.get('status')!r}, expected {q.status!r}")
    listed = [x for k in ("nodes", "candidates") if isinstance(res.get(k), list) for x in res[k]]
    have = {n["id"] for n in listed}
    problems += [f"missing node {n}" for n in q.nodes if n not in have]
    problems += [f"unexpected node {n}" for n in q.absent if n in have]
    edges = res.get("edges") or []
    for src, rel, dst, f, line in q.cited:
        match = [e for e in edges if (e["src"], e["rel"], e["dst"]) == (src, rel, dst)]
        if not match:
            problems.append(f"missing edge {src} -{rel}-> {dst}")
            continue
        e = match[0]
        if f is not None and (e["file"], e["line"]) != (f, line):
            problems.append(f"{src} -{rel}-> {dst} cited at {e['file']}:{e['line']}, expected {f}:{line}")
        for k in ("producer", "evidence_class", "confidence"):
            if e.get(k) in (None, ""):
                problems.append(f"{src} -{rel}-> {dst} has no {k}")
        if rel not in STRUCTURAL and not e.get("snippet"):
            problems.append(f"{src} -{rel}-> {dst} has no snippet")
        cp = citation_problem(repo_root, e)
        if cp:
            problems.append(cp)
    if q.check:
        problems += q.check(res)
    return problems


def run_questions(engine: QueryEngine, questions, repo_root: Path, with_dotnet: bool = True) -> list[Outcome]:
    server = Server(engine)
    out = []
    for q in questions:
        if q.needs_dotnet and not with_dotnet:
            out.append(Outcome(q, skipped=True))
            continue
        res, err = call_tool(server, q.tool, q.args)
        out.append(Outcome(q, evaluate(q, res, err, repo_root)))
    return out


def summary(outcomes: list[Outcome]) -> dict:
    areas: dict[str, list[int]] = {}
    for o in outcomes:
        if o.skipped:
            continue
        a = areas.setdefault(o.q.area, [0, 0])
        a[1] += 1
        a[0] += o.passed
    total = [sum(v[0] for v in areas.values()), sum(v[1] for v in areas.values())]
    return {"areas": areas, "total": total}


def render(outcomes: list[Outcome]) -> str:
    s = summary(outcomes)
    lines = ["| Area | Passed | Questions |", "|---|---|---|"]
    lines += [f"| {a} | {p} | {n} |" for a, (p, n) in sorted(s["areas"].items())]
    lines += [f"| **All** | **{s['total'][0]}** | **{s['total'][1]}** |", ""]
    for o in outcomes:
        mark = "skipped" if o.skipped else "pass" if o.passed else "FAIL"
        lines.append(f"- {o.q.id} [{mark}] {o.q.question}")
        lines += [f"    - {p}" for p in o.problems]
    return "\n".join(lines)


DOC_HEAD = """# Agent baseline (Phase 6)

Generated by `python tests/baseline/runner.py --markdown designs/agent-baseline.md`; do not edit by hand (a test checks that every question is listed).

The baseline is the measure that matters for the MCP (design doc section 10): questions an agent should answer from the graph, each with the facts and the
citations the answer must contain. It runs without a language model. A question passes when the tool's answer (called through the MCP server's `tools/call`
path, so schemas, argument checks and redaction are in the loop) contains the expected nodes and edges, every expected edge carries file, line, producer,
evidence class and confidence (and a snippet for anything read from source), the cited line really exists in the fixture repository and holds the snippet,
and nothing that must stay hidden (vendor code, low-confidence edges) appears.

**Data.** `tests/baseline_repo.py` writes one small mono-repo `shop`: a database project (SQL Server objects, the repository of `tests/tsql_repo.py`), three
.NET projects, the iBATIS map and configuration the .NET code uses, and a vendor SQL file. The graph is built by the real adapters (project-build, tsql, xml,
codegraph) and the link stage: nothing is hand-written. (The first version of this baseline, before the Phase 5 adapter was merged, used a hand-written iBATIS layer
with the same questions; it was replaced by the real adapter's output.)

**Running.** `pytest tests/e2e/test_agent_baseline.py` (the .NET questions need codegraph and are skipped without it), or
`python tests/baseline/runner.py [--no-dotnet]`, which prints the score and exits 1 when a question fails.

## Questions

"""


def render_document(outcomes: list[Outcome]) -> str:
    def cell(x) -> str:
        return str(x).replace("|", "\\|").replace("\n", " ")
    rows = ["| ID | Area | Question | Tool and arguments | Expected answer |", "|---|---|---|---|---|"]
    for o in outcomes:
        q = o.q
        rows.append(f"| {q.id} | {q.area} | {cell(q.question)} | `{q.tool}` `{cell(json.dumps(q.args, sort_keys=True))}` | {cell(q.answer)} |")
    s = summary(outcomes)
    results = ["", "## Baseline result", "", "Run on the fixture above with codegraph 1.6.2. Passed / questions:", "", "| Area | Passed | Questions |", "|---|---|---|"]
    results += [f"| {a} | {p} | {n} |" for a, (p, n) in sorted(s["areas"].items())]
    results += [f"| **All** | **{s['total'][0]}** | **{s['total'][1]}** |", ""]
    results += ["Observations from writing the baseline (facts about the adapters, not about the MCP):", "",
                "- codegraph edges carry the snippet `<callee> [<resolution kind>]` (for example `OrderService.Place [qualified-name]`), a descriptor of the call, not the text of the line; the file and line are exact. The baseline checks that the callee appears on the cited line.",
                "- The tsql adapter's `DEPENDS_ON` snippets describe the dependency (`trigger on dbo.Orders`); the file and line are exact.",
                "- The tsql adapter records reads and writes at table level, never at column level, so `impact_of` on a column finds nothing unless the table is asked as well (the tool says so).",
                "- Solutions are attached to projects only: a node's solution is derived from the project that holds its file. iBATIS statements, whose XML map is not an item of any project, therefore group under *(no solution)* in `impact_of`.",
                "- The link stage (`linker-ibatis`) cites a line with a descriptor (`iBATIS statement \"Orders.SaveOrder\"`, `procedure statement`) rather than its text; the file and line are exact, and the baseline checks those.",
                "- The link stage gives a statement's `MAPS_TO` edge confidence 0.7 when it is found by pattern (`select * from dbo.OrderSummary`, regex evidence) and a `READS` edge 0.8, while a stored-procedure statement gets 0.95 from the configuration. With the default threshold of 0.8 the `MAPS_TO` link to the view is therefore hidden and the `READS` link shows; the questions IBATIS-02 and IBATIS-05 pin this.",
                "- `trace_path` shows one edge between two consecutive nodes when several relationships join them (a procedure that both reads and writes a table appears with its best edge); `explain_edge` and `neighbors` show them all.",
                ""]
    return DOC_HEAD + "\n".join(rows) + "\n" + "\n".join(results)


def main(argv=None) -> int:
    from baseline.questions import QUESTIONS
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", help="directory to build the fixture in (default: a temporary directory)")
    ap.add_argument("--no-dotnet", action="store_true", help="do not run codegraph; .NET questions are skipped")
    ap.add_argument("--markdown", help="also write the question list and the result as a Markdown document (designs/agent-baseline.md)")
    args = ap.parse_args(argv)
    ctx = tempfile.TemporaryDirectory() if not args.out else None
    try:
        fx = build_fixture(Path(args.out) if args.out else Path(ctx.name), with_dotnet=not args.no_dotnet)
        outcomes = run_questions(QueryEngine(GraphStore.from_output_dir(fx.out_dir)), QUESTIONS, fx.repo_root, fx.with_dotnet)
        print(render(outcomes))
        if args.markdown:
            Path(args.markdown).write_bytes(render_document(outcomes).encode("utf-8"))
        return 0 if all(o.passed or o.skipped for o in outcomes) else 1
    finally:
        if ctx:
            try:
                ctx.cleanup()
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
