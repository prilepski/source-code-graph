"""The documentation (README.md and docs/) must stay true: a documented subcommand, flag, configuration key, MCP tool or message that no longer exists fails here,
every subcommand, flag, key and tool that exists must be documented, the example files must load, and the relative links must resolve.

Everything is read with encoding="utf-8" (Windows would otherwise use its code page)."""
from __future__ import annotations

import ast
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from legacy_graph import cli, config
from legacy_graph.config import BUILTIN_ADAPTERS, ConfigError, parse_config
from legacy_graph.llmlink.settings import PROVIDERS, LlmCfg
from legacy_graph.mcp.tools import ORIGIN_PROPS, TOOLS, TRUST_PROPS
from legacy_graph.query.trust import DEFAULT_MIN_CONFIDENCE

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
SRC = ROOT / "src" / "legacy_graph"
README = ROOT / "README.md"
DOC_FILES = [README, *sorted(DOCS.glob("*.md"))]


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


ALL_DOCS = "\n".join(read(p) for p in DOC_FILES)
FENCE = re.compile(r"^```[^\n]*\n(.*?)^```[ \t]*$", re.S | re.M)


def fenced_blocks(text: str) -> list[tuple[str, str]]:
    """(language, body) of every fenced code block."""
    return [(m.group(0).split("\n", 1)[0][3:].strip(), m.group(1)) for m in FENCE.finditer(text)]


def inline_code(text: str) -> list[str]:
    return re.findall(r"`([^`\n]+)`", FENCE.sub("", text))


# ---------------------------------------------------------------------------------------------------------------- the command line
def subparsers_of(parser):
    for a in parser._actions:
        if a.__class__.__name__ == "_SubParsersAction":
            return a.choices
    return {}


def leaves(parser=None, path=()):
    """Every command path that runs something (a parser without sub-commands), with the option strings it accepts."""
    parser = parser or cli.build_parser()
    subs = subparsers_of(parser)
    if not subs:
        flags = {s for a in parser._actions for s in a.option_strings if s.startswith("--") and s != "--help"}
        yield path, flags
        return
    for name, sp in subs.items():
        yield from leaves(sp, (*path, name))


LEAVES = dict(leaves())
FLAG = re.compile(r"^\(?(--?[A-Za-z][\w-]*)(=.*)?\)?[,;.]?$")


def command_lines(text: str) -> list[str]:
    """Every documented invocation: lines of code blocks and inline code that start with `legacy-graph`, with backslash continuations joined."""
    out = []
    for lang, body in fenced_blocks(text):
        joined = re.sub(r"\\\n\s*", " ", body)
        for line in joined.splitlines():
            line = line.strip().removeprefix("$ ").strip()
            if line.startswith("legacy-graph ") or line.startswith("& legacy-graph "):
                out.append(line.removeprefix("& "))
    out += [c for c in inline_code(text) if c.startswith("legacy-graph ")]
    return out


def tokens_of(line: str) -> list[str]:
    line = re.split(r"\s(?:\||>>?|2>|&&|;|\|\|)\s", line)[0]
    line = re.sub(r"\)\s*$", "", line)
    try:
        return shlex.split(line)
    except ValueError:
        return line.split()


def resolve(tokens: list[str]) -> tuple[tuple[str, ...], list[str], list[str]]:
    """The command path a documented line names, its flags, and tokens that look like a sub-command but are not one."""
    parser, path, flags, rest = cli.build_parser(), [], [], []
    toks = tokens[1:]
    i = 0
    while i < len(toks):
        subs = subparsers_of(parser)
        if toks[i] in subs:
            path.append(toks[i])
            parser = subs[toks[i]]
            i += 1
        else:
            if "|" in toks[i] and set(toks[i].split("|")) <= set(subs):       # `extract|candidates|run`: a list of alternatives, each must exist
                i += 1
            break
    for t in toks[i:]:
        m = FLAG.match(t)
        if m:
            flags.append(m.group(1))
    if subparsers_of(parser) and i < len(toks) and not toks[i].startswith(("-", "(", ".", "[", "<", "…")):
        rest.append(toks[i])
    return tuple(path), flags, rest


def documented_commands():
    for p in DOC_FILES:
        for line in command_lines(read(p)):
            yield p.name, line


def test_there_are_documented_commands_to_check():
    assert len(list(documented_commands())) > 25                         # the scan itself must not silently find nothing


@pytest.mark.parametrize("page, line", sorted(set(documented_commands())))
def test_every_documented_command_and_flag_exists(page, line):
    path, flags, rest = resolve(tokens_of(line))
    if not path:
        assert set(flags) <= {"--version", "--help", "-h"} and flags, f"{page}: `{line}` does not start with a known subcommand"
        return
    assert not rest, f"{page}: `{line}`: {rest[0]!r} is not a subcommand of {' '.join(path)}"
    leaf_flags = {s for a in _parser_at(path)._actions for s in a.option_strings}
    for f in flags:
        assert f in leaf_flags | {"-h", "--help"}, f"{page}: `{line}`: {f} is not an option of `legacy-graph {' '.join(path)}`"


def _parser_at(path):
    p = cli.build_parser()
    for name in path:
        p = subparsers_of(p)[name]
    return p


# which page documents which command (a flag is documented when its page says it)
COMMAND_PAGE = {"build": "build.md", "validate-config": "configuration.md", "serve": "serve.md", "mcp": "mcp.md", "status": "scheduled-rebuilds.md", "llm": "llm.md"}


@pytest.mark.parametrize("path", sorted(LEAVES))
def test_every_subcommand_is_documented(path):
    page = read(DOCS / COMMAND_PAGE[path[0]])
    assert f"legacy-graph {' '.join(path)}" in page, f"`legacy-graph {' '.join(path)}` is not shown in docs/{COMMAND_PAGE[path[0]]}"
    assert f"legacy-graph {' '.join(path)}" in read(DOCS / "README.md") or path[0] == "llm"


@pytest.mark.parametrize("path", sorted(LEAVES))
def test_every_flag_is_documented(path):
    page = read(DOCS / COMMAND_PAGE[path[0]])
    for flag in sorted(LEAVES[path]):
        assert flag in page, f"{flag} of `legacy-graph {' '.join(path)}` is not mentioned in docs/{COMMAND_PAGE[path[0]]}"


def test_the_documented_subcommand_list_is_the_real_one():
    top = set(subparsers_of(cli.build_parser()))
    assert top == {"build", "validate-config", "status", "serve", "mcp", "llm"}
    for name in top:
        assert f"legacy-graph {name}" in read(DOCS / "README.md")


def test_the_real_commands_run_with_help():
    for path in {p[:1] for p in LEAVES} | set(LEAVES):
        r = subprocess.run([sys.executable, "-m", "legacy_graph", *path, "--help"], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and "usage:" in r.stdout, (path, r.stderr)


# ---------------------------------------------------------------------------------------------------------------- configuration keys
def _allowed(data: dict, where: str, tmp: Path) -> set[str]:
    """The keys a section of the configuration accepts, read from the loader's own 'unknown key' error."""
    with pytest.raises(ConfigError) as e:
        parse_config(data, tmp / "c.json")
    for line in e.value.errors:
        m = re.match(rf"{re.escape(where)}: unknown key 'zzz' \(allowed: (\[.*\])\)", line)
        if m:
            return set(ast.literal_eval(m.group(1)))
    raise AssertionError(f"no 'unknown key' error for {where}: {e.value.errors}")


def real_config_keys(tmp: Path) -> set[str]:
    (tmp / "repo").mkdir(exist_ok=True)
    base = {"version": 1, "output": {"dir": str(tmp / "o")}, "repositories": [{"name": "a", "path": str(tmp / "repo")}]}
    keys = set(_allowed({**base, "zzz": 1}, "$", tmp))
    keys |= {f"output.{k}" for k in _allowed({**base, "output": {**base["output"], "zzz": 1}}, "$.output", tmp)}
    keys |= {f"repositories.{k}" for k in _allowed({**base, "repositories": [{**base["repositories"][0], "zzz": 1}]}, "$.repositories[0]", tmp)}
    keys |= {f"adapters.{k}" for k in _allowed({**base, "adapters": [{"builtin": "tsql", "zzz": 1}]}, "$.adapters[0]", tmp)}
    keys |= {f"classification.{k}" for k in _allowed({**base, "classification": {"zzz": 1}}, "$.classification", tmp)}
    keys |= {f"classification.rules.{k}" for k in
             _allowed({**base, "classification": {"rules": [{"origin": "vendor", "path_glob": "x", "zzz": 1}]}}, "$.classification.rules[0]", tmp)}
    keys |= {f"llm.{k}" for k in _allowed({**base, "llm": {"zzz": 1}}, "$.llm", tmp)}
    return keys


def documented_config_rows() -> dict[str, str]:
    """Key -> the default column, from the first column of the tables of docs/configuration.md (a key is a backticked path like `output.dir` or `repositories[].name`)."""
    rows = {}
    for line in read(DOCS / "configuration.md").splitlines():
        m = re.match(r"^\|\s*`([a-z_]+(?:\[\])?(?:\.[a-z_]+(?:\[\])?)*)`\s*\|(.*)$", line)
        if m:
            cells = [c.strip() for c in m.group(2).split("|")[:-1]]
            rows[m.group(1).replace("[]", "")] = cells
    return rows


def test_every_configuration_key_is_documented_and_every_documented_key_exists(tmp_path):
    real, documented = real_config_keys(tmp_path), set(documented_config_rows())
    assert real - documented == set(), f"keys the loader accepts but docs/configuration.md does not document: {sorted(real - documented)}"
    assert documented - real == set(), f"keys docs/configuration.md documents that the loader does not accept: {sorted(documented - real)}"
    assert len(real) > 30


def _norm_default(v) -> str:
    if v is None:
        return "none"
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, (tuple, list)):
        return json.dumps(list(v))
    return str(v)


def test_documented_defaults_are_the_real_defaults():
    rows = documented_config_rows()
    llm = LlmCfg()
    for key in [k for k in rows if k.startswith("llm.")]:
        field = key.split(".", 1)[1]
        if field not in LlmCfg.__dataclass_fields__:
            continue
        cells = rows[key]
        assert cells[0].strip("`") == _norm_default(getattr(llm, field)), f"{key}: documented default {cells[0]!r}"
    out = config.OutputCfg(Path("."))
    assert rows["output.include_snippets"][1].strip("`") == _norm_default(out.include_snippets)           # required, default, meaning
    assert rows["output.keep_intermediate"][1].strip("`") == _norm_default(out.keep_intermediate)
    assert rows["adapters.timeout_seconds"][1].strip("`") == str(config.AdapterCfg("x", ("y",)).timeout_seconds)
    assert rows["repositories.scopes"][1].strip("`") == _norm_default(config.RepoCfg("a", Path(".")).scopes)


def test_every_builtin_adapter_and_provider_is_documented():
    page = read(DOCS / "configuration.md")
    for name in BUILTIN_ADAPTERS:
        assert f"`{name}`" in page, name
    for p in PROVIDERS:
        assert f"`{p}`" in page and f"`{p}`" in read(DOCS / "llm.md"), p


def strip_jsonc(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))


def make_world(tmp: Path) -> Path:
    for d in ("repos/aqs", "repos/shared"):
        (tmp / d).mkdir(parents=True, exist_ok=True)
    return tmp


def test_the_example_configuration_files_load(tmp_path):
    make_world(tmp_path)
    plain = json.loads(read(DOCS / "examples" / "config.example.json"))
    annotated = json.loads(strip_jsonc(read(DOCS / "examples" / "config.annotated.jsonc")))
    assert plain == annotated                                           # the annotated file is the same configuration
    (tmp_path / "config.json").write_text(json.dumps(plain), encoding="utf-8")
    cfg = config.load_config(tmp_path / "config.json")
    assert [a.name for a in cfg.adapters] == ["project-build", "tsql", "xml", "codegraph", "vb6-asp", "web", "generators", "pipeline"]
    assert cli.main(["validate-config", "--config", str(tmp_path / "config.json")]) == cli.EXIT_OK
    # every key the loader accepts appears in the annotated file except `llm` (explained there in a comment) and `comment`/`scopes` (mentioned)
    text = read(DOCS / "examples" / "config.annotated.jsonc")
    for k in ("version", "output", "dir", "include_snippets", "keep_intermediate", "repositories", "name", "path", "ref", "scopes", "adapters", "builtin", "command",
              "timeout_seconds", "repos", "classification", "rules", "origin", "path_glob", "reason", "ignore_globs", "llm"):
        assert f'"{k}"' in text, k


def doc_config_snippets():
    for p in DOC_FILES:
        for lang, body in fenced_blocks(read(p)):
            if lang == "json" and '"repositories"' in body and '"output"' in body:
                yield p.name, body


def test_configuration_examples_in_the_docs_are_valid(tmp_path):
    n = 0
    for page, body in doc_config_snippets():
        data = json.loads(body)
        for i, r in enumerate(data["repositories"]):
            (tmp_path / f"r{i}").mkdir(exist_ok=True)
            r["path"] = str(tmp_path / f"r{i}")
        data["output"]["dir"] = str(tmp_path / "out")
        parse_config(data, tmp_path / "c.json")                          # raises ConfigError with the problem if the example is wrong
        n += 1
    assert n >= 2


# ---------------------------------------------------------------------------------------------------------------- MCP tools and trust filters
def test_the_documented_tools_are_the_real_tools():
    page = read(DOCS / "mcp.md")
    section = page.split("## The 17 tools")[1].split("## Trust filters")[0]
    documented = re.findall(r"^\|[^|\n]*\|\s*`(\w+)`\s*\|", section, re.M)
    assert sorted(documented) == sorted(t.name for t in TOOLS)
    assert len(TOOLS) == 17 and "The 17 tools" in page and "17 read-only tools" in read(README)


def test_the_documented_trust_filters_are_the_real_ones():
    page = read(DOCS / "mcp.md")
    m = re.search(r"Tools that take all five filters: (.*?)\n", page)
    assert m
    assert set(re.findall(r"`(\w+)`", m.group(1))) == {t.name for t in TOOLS if t.trust}
    section = page.split("## Trust filters")[1].split("## While a rebuild runs")[0]
    rows = {m.group(1): m.group(2) for m in re.finditer(r"^\|\s*`(\w+)`\s*\|\s*(.+?)\s*\|", section, re.M)}
    assert set(rows) == set(TRUST_PROPS)
    assert float(rows["min_confidence"].strip("`")) == DEFAULT_MIN_CONFIDENCE
    assert rows["include_vendor"] == rows["include_likely"] == "`false`"
    assert "all except `llm`" in rows["evidence_classes"]
    assert set(ORIGIN_PROPS) == {"include_vendor", "origins"} and "`search_nodes` takes only `include_vendor` and `origins`" in page
    assert {t.name for t in TOOLS if not t.trust and not t.origin_only} == {"get_schema", "graph_stats", "list_scopes", "resolve_name", "read_sql"}


# ---------------------------------------------------------------------------------------------------------------- messages
def _source_text() -> str:
    """The code with backticks removed and implicitly concatenated string literals joined (a message is often written over several lines)."""
    text = "\n".join(read(p) for p in sorted(SRC.rglob("*.py"))) + "\n" + read(ROOT / "install.py")
    return re.sub(r'"\s*\n\s*f?"', "", text).replace("`", "")


def documented_messages() -> list[str]:
    """First-column inline code of the tables of docs/troubleshooting.md."""
    out = []
    for line in read(DOCS / "troubleshooting.md").splitlines():
        m = re.match(r"^\|\s*`(.+?)`\s*\|", line)
        if m and not m.group(1).startswith(("legacy-graph", "Message")):
            out.append(m.group(1))
    return out


def test_every_documented_message_still_exists_in_the_code():
    src = _source_text()
    msgs = documented_messages()
    assert len(msgs) > 60
    missing = []
    for msg in msgs:
        for piece in re.split(r"\.\.\.", re.sub(r"\$[\w.\[\]]*", "", msg).replace("`", "")):               # `$.output.dir:` is the path the code prefixes
            piece = piece.strip()
            if len(piece) >= 10 and piece not in src:
                missing.append(f"{msg!r}: {piece!r}")
    assert not missing, "docs/troubleshooting.md documents messages that are not in the code:\n  " + "\n  ".join(missing)


RAISED = {"ConfigError", "BuildError", "OutputError", "LoadError", "DatabaseError", "StatusError", "PipelineError", "AdjudicatorError", "ProviderNotConfigured", "LabelError", "LiveGateError", "BudgetExhausted",
          "FatalProviderError", "RequestNotAllowed", "ModelSelectionError", "TransportError"}


def _longest_literal(node: ast.AST) -> str:
    best = ""
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            for line in n.value.split("\n"):
                if len(line.strip()) > len(best):
                    best = line.strip()
    return best


def _messages_in_code() -> list[tuple[str, str]]:
    """(file, longest literal piece) of what the command line can print: error classes raised, configuration problems appended to `errs`, stderr prints of the command modules."""
    found = []
    for rel in ("config.py", "output.py", "orchestrator.py", "loader.py", "status.py", "cli.py", "query/db.py", "llmlink/settings.py", "llmlink/cli.py", "llmlink/pipeline.py",
                "llmlink/adjudicate.py", "llmlink/calibrate.py", "llmlink/loading.py", "llmlink/providers.py", "llmlink/modelsel.py", "llmlink/transport.py",
                "llmlink/urlcheck.py", "viewer/assets.py", "viewer/mcpconfig.py", "adapters/codegraph/adapter.py"):
        tree = ast.parse(read(SRC / rel))
        for n in ast.walk(tree):
            msg = None
            if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) and getattr(n.exc.func, "id", getattr(n.exc.func, "attr", "")) in RAISED and n.exc.args:
                msg = _longest_literal(n.exc.args[0])
            elif isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "append" and getattr(n.func.value, "id", "") == "errs" and n.args:
                msg = _longest_literal(n.args[0])
            elif isinstance(n, ast.Call) and getattr(n.func, "id", "") == "print" and any(k.arg == "file" for k in n.keywords) and n.args:
                msg = _longest_literal(n.args[0])
            if msg and len(msg) >= 12:
                found.append((rel, msg))
    return found


# Messages that need no documentation of their own: internal consistency guards, the install-time messages of a packaging mistake, and lines that restate another one.
EXEMPT = ("the packaged viewer files are missing", "so mcp/mcp.json is not written into it")


def test_every_message_the_command_line_can_print_is_documented():
    docs = re.sub(r"\s+", " ", read(DOCS / "troubleshooting.md")).replace("`", "")
    missing = []
    for rel, msg in _messages_in_code():
        if any(e in msg for e in EXEMPT):
            continue
        piece = re.sub(r"\s+", " ", msg).replace("`", "")
        if piece not in docs:
            missing.append(f"{rel}: {msg}")
    assert not missing, "not in docs/troubleshooting.md:\n  " + "\n  ".join(missing)


# ---------------------------------------------------------------------------------------------------------------- links
def slug(heading: str) -> str:
    h = heading.strip().lower().replace("`", "")
    h = re.sub(r"[^\w\s-]", "", h)
    return re.sub(r"\s", "-", h)


def headings(p: Path) -> set[str]:
    text = FENCE.sub("", read(p))
    return {slug(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+?)\s*#*$", text, re.M)}


def links_of(p: Path):
    text = re.sub(r"`[^`\n]*`", "", FENCE.sub("", read(p)))
    for m in re.finditer(r"\[[^\]\n]*\]\(([^)\s]+)\)", text):
        yield m.group(1)


@pytest.mark.parametrize("page", DOC_FILES, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_relative_links_resolve(page):
    bad = []
    for target in links_of(page):
        if re.match(r"^[a-z][a-z0-9+.-]*:", target):                     # http:, https:, mailto:
            continue
        path, _, frag = target.partition("#")
        dest = (page.parent / path).resolve() if path else page
        if not dest.exists():
            bad.append(f"{target}: {dest} does not exist")
        elif frag and dest.suffix == ".md" and slug(frag) not in headings(dest):
            bad.append(f"{target}: no heading '{frag}' in {dest.name}")
    assert not bad, f"{page.name}:\n  " + "\n  ".join(bad)


def test_the_docs_are_linked_from_the_readme_and_the_index():
    index = read(DOCS / "README.md")
    for p in DOCS.glob("*.md"):
        if p.name != "README.md":
            assert f"]({p.name}" in index or f"]({p.name})" in index, f"docs/{p.name} is not linked from docs/README.md"
    assert "docs/README.md" in read(README)


def test_the_documentation_files_are_not_empty_and_have_no_leftover_markers():
    for p in DOC_FILES:
        text = read(p)
        assert len(text) > 300, p
        assert not re.search(r"\b(TODO|FIXME|XXX)\b", text), p


# ---------------------------------------------------------------------------------------------------------------- the example files
def test_the_github_actions_example_is_an_example_and_a_valid_workflow():
    import yaml
    p = DOCS / "examples" / "github-actions-nightly.yml"
    assert not (ROOT / ".github" / "workflows" / p.name).exists()          # kept out of .github/workflows on purpose
    wf = yaml.safe_load(read(p))
    assert wf["name"] and "schedule" in wf[True if True in wf else "on"] and "rebuild" in wf["jobs"]
    run_lines = "\n".join(s["run"] for s in wf["jobs"]["rebuild"]["steps"] if "run" in s)
    assert "legacy-graph build --config" in run_lines and "legacy-graph status --out" in run_lines


@pytest.mark.parametrize("name", ["nightly-rebuild.sh", "nightly-rebuild.ps1", "crontab.example", "register-nightly-task.ps1", "github-actions-nightly.yml"])
def test_example_scripts_only_use_commands_that_exist(name):
    text = read(DOCS / "examples" / name)
    n = 0
    for line in text.splitlines():
        for pat in (r"\$LG ", r"& \$LegacyGraph ", r"\blegacy-graph "):
            for m in re.finditer(pat, line):
                tail = line[m.end():]
                tail = re.split(r"\s(?:\||>>?|2>|&&)\s|\s2>", tail)[0]
                path, flags, rest = resolve(["legacy-graph", *tokens_of(tail)])
                if not path:
                    continue
                n += 1
                legal = {s for a in _parser_at(path)._actions for s in a.option_strings}
                assert not rest and set(flags) <= legal | {"-h", "--help"}, (name, line)
    if name in ("nightly-rebuild.sh", "nightly-rebuild.ps1", "github-actions-nightly.yml"):
        assert n >= 2, name


@pytest.mark.skipif(sys.platform == "win32", reason="the shell script needs a POSIX shell")
def test_the_nightly_shell_script_works(tmp_path):
    """Build, rebuild unchanged (downstream skipped), rebuild after a change (downstream runs), a failing build (exit 1, previous graph kept), a held lock."""
    import os
    repo = tmp_path / "repo"
    (repo / "db").mkdir(parents=True)
    (repo / "db" / "orders.sql").write_text("CREATE TABLE dbo.Orders (Id INT)\n", encoding="utf-8")
    cfg = {"version": 1, "output": {"dir": "out"}, "repositories": [{"name": "shop", "path": "repo"}], "adapters": [{"builtin": "tsql"}]}
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    script = DOCS / "examples" / "nightly-rebuild.sh"
    env = {**os.environ, "LEGACY_GRAPH": f"{sys.executable} -m legacy_graph", "LOCKDIR": str(tmp_path / "lock")}

    def run(*extra):
        return subprocess.run(["sh", str(script), str(tmp_path / "config.json"), *extra], capture_output=True, text=True, env=env, timeout=240)

    first = run("echo", "DOWNSTREAM")
    assert first.returncode == 0 and "the graph changed: none ->" in first.stdout and "DOWNSTREAM" in first.stdout.splitlines()[-1], first.stderr
    second = run("echo", "DOWNSTREAM")
    assert second.returncode == 0 and "did not change" in second.stdout and "DOWNSTREAM" not in second.stdout.replace("downstream", ""), second.stdout
    (repo / "db" / "more.sql").write_text("CREATE TABLE dbo.More (Id INT)\n", encoding="utf-8")
    third = run("echo", "DOWNSTREAM")
    assert third.returncode == 0 and "the graph changed:" in third.stdout and "DOWNSTREAM" in third.stdout.splitlines()[-1]
    db = tmp_path / "out" / "db" / "codegraph.sqlite"
    before = db.read_bytes()
    cfg["adapters"] = [{"name": "broken", "command": [sys.executable, "-c", "import sys; sys.exit(3)"]}]
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    failed = run("echo", "DOWNSTREAM")
    assert failed.returncode == 1 and "DOWNSTREAM" not in failed.stdout and db.read_bytes() == before
    (tmp_path / "lock").mkdir()
    busy = run()
    assert busy.returncode == 0 and "another nightly rebuild is running" in busy.stderr
