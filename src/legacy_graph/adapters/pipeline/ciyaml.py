"""CI/CD YAML: GitHub Actions workflows and actions, Azure Pipelines (and their templates), GitLab CI, AppVeyor, Travis CI, CircleCI, Bitbucket Pipelines.

The file is read with PyYAML's `compose` (a safe loader that builds the node tree, positions included, and never constructs a Python object, so no tag in
the file can run anything). A YAML file is a pipeline only when it has the shape of one; `docker-compose.yml`, issue templates, `dependabot.yml` and the
like are counted and left alone. The walk finds, anywhere in a pipeline:

  command steps    `run`, `script`, `bash`, `powershell`, `pwsh`, `cmd`, `ps`, `sh`, `install`, `build_script`, `before_script` ... -> read as command lines (commands.py)
  `uses`           a local action or reusable workflow (`./.github/actions/x`) -> CALLS the pipeline; an action from another repository is counted
  `template`, `include`, `local`   Azure and GitLab templates in this repository -> CALLS the pipeline file
  `inputs`, `with` Azure task and GitHub action inputs that name files (`solution`, `projects`, `filePath`, `scriptPath`, `sqlFile`, ...) -> DEPENDS_ON / CALLS
  `working-directory`, `workingDirectory`   the base directory of the step's relative paths

The values of `env`, `variables`, `secrets`, `parameters` and `with` are never read into the output: only file names that resolve to repository files are.
"""
from __future__ import annotations

import posixpath
import re

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from ... import ids
from . import commands
from .emit import Emitter

MAX_DOCS = 20
MAX_NODES = 200_000
MAX_DEPTH = 80
COMMAND_KEYS = {"run", "script", "bash", "powershell", "pwsh", "cmd", "ps", "sh", "command", "before_script", "after_script", "install", "build_script", "test_script",
                "before_build", "after_build", "before_test", "after_test", "before_install", "after_install", "on_success", "on_failure", "on_finish", "deploy_script",
                "before_deploy", "after_deploy", "init", "before_package", "after_package"}
PATH_INPUT_KEYS = {"solution", "solutions", "project", "projects", "filepath", "scriptpath", "sqlfile", "sqlscript", "sqlfilepath", "dacpacfile", "dacpacfilepath",
                   "packagefile", "packagepath", "nugetconfigpath", "configfile", "configfilepath", "publishprofile", "script", "targetpath", "inputfile", "workingfolder"}
WORKDIR_KEYS = {"working-directory", "workingdirectory", "workingfolder"}
CI_FILES = re.compile(r"(?i)(^|/)(\.travis\.yml|\.?appveyor\.yml|\.gitlab-ci\.yml|bitbucket-pipelines\.yml|azure-pipelines[^/]*\.ya?ml|buildspec\.ya?ml|\.drone\.yml)$")


def compose(text: str) -> list[Node]:
    """The documents of a YAML text as node trees. Raises yaml.YAMLError / RecursionError / ValueError on bad input."""
    docs = []
    for doc in yaml.compose_all(text, Loader=yaml.SafeLoader):
        if doc is not None:
            docs.append(doc)
        if len(docs) >= MAX_DOCS:
            break
    return docs


def _keys(m: MappingNode) -> dict[str, Node]:
    out: dict[str, Node] = {}
    for k, v in m.value:
        if isinstance(k, ScalarNode):
            out.setdefault(str(k.value).lower(), v)
    return out


def _scalar(node: Node | None) -> str | None:
    return str(node.value) if isinstance(node, ScalarNode) else None


def system_of(path: str, root: Node) -> str | None:
    """Which CI system a YAML document belongs to, or None when it is not a pipeline."""
    if not isinstance(root, MappingNode):
        if isinstance(root, SequenceNode) and CI_FILES.search(path):
            return "azure-pipelines"
        return None
    k = _keys(root)
    low = path.lower()
    base = posixpath.basename(low)
    if ".github/workflows/" in low and "jobs" in k:
        return "github-actions"
    if base in ("action.yml", "action.yaml") and isinstance(k.get("runs"), MappingNode):
        return "github-action"
    if isinstance(k.get("jobs"), MappingNode) and ("on" in k or "true" in k):
        return "github-actions"
    if base in ("azure.yaml", "azure.yml") and ("hooks" in k or "services" in k):          # Azure Developer CLI: hooks that run scripts around provisioning and deployment
        return "azure-developer-cli"
    if base == "bitbucket-pipelines.yml" and "pipelines" in k:
        return "bitbucket-pipelines"
    if ".circleci/" in low and ("jobs" in k or "workflows" in k):
        return "circleci"
    if base in (".gitlab-ci.yml",) or (isinstance(k.get("stages"), SequenceNode) and any(isinstance(v, MappingNode) and "script" in _keys(v) for v in k.values())):
        return "gitlab-ci"
    if base in ("appveyor.yml", ".appveyor.yml") or any(x in k for x in ("build_script", "test_script", "before_build", "after_build")) and ("image" in k or "version" in k or "install" in k):
        return "appveyor"
    if base == ".travis.yml" or ("language" in k and any(x in k for x in ("script", "install", "before_install"))):
        return "travis-ci"
    if base == "buildspec.yml" and "phases" in k:
        return "aws-codebuild"
    steps = k.get("steps")
    jobs = k.get("jobs")
    if CI_FILES.search(path) and any(x in k for x in ("steps", "jobs", "stages", "extends", "trigger", "pool")):
        return "azure-pipelines"
    if isinstance(jobs, SequenceNode) and any(isinstance(j, MappingNode) and set(_keys(j)) & {"job", "deployment", "template"} for j in jobs.value):
        return "azure-pipelines"
    if isinstance(k.get("stages"), SequenceNode) and any(isinstance(s, MappingNode) and "stage" in _keys(s) for s in k["stages"].value):
        return "azure-pipelines"
    if isinstance(steps, SequenceNode) and steps.value and all(isinstance(s, MappingNode) for s in steps.value) and \
            any(set(_keys(s)) & {"script", "task", "bash", "powershell", "pwsh", "template", "checkout", "download", "publish"} for s in steps.value):
        return "azure-pipelines"
    if isinstance(k.get("extends"), MappingNode) and "template" in _keys(k["extends"]):
        return "azure-pipelines"
    return None


class Walker:
    def __init__(self, em: Emitter, path: str, lines: list[str], system: str):
        self.em, self.b = em, em.b
        self.path, self.lines, self.system = path, lines, system
        self.src = ids.pipeline_id(em.b.repo, path)
        self.budget = MAX_NODES
        self.seen: set[int] = set()
        self.dir = posixpath.dirname(path)

    def run(self, root: Node) -> None:
        # CI systems start in the repository root; the Azure Developer CLI runs its hooks from the directory of `azure.yaml`
        self.walk(root, [self.dir] if self.system == "azure-developer-cli" else [""], 0)

    def walk(self, node: Node, bases: list[str], depth: int) -> None:
        self.budget -= 1
        if self.budget <= 0 or depth > MAX_DEPTH or id(node) in self.seen:
            return
        self.seen.add(id(node))
        if isinstance(node, SequenceNode):
            for item in node.value:
                self.walk(item, bases, depth + 1)
        elif isinstance(node, MappingNode):
            keys = _keys(node)
            run_defaults = keys.get("defaults")                          # GitHub: `defaults: run: working-directory:` for every step below
            if isinstance(run_defaults, MappingNode) and isinstance(_keys(run_defaults).get("run"), MappingNode):
                dk = _keys(_keys(run_defaults)["run"])
                wd = _scalar(dk.get("working-directory"))
                if wd and not commands._VAR.search(wd) and not wd.startswith(("/", "~")):
                    bases = [posixpath.normpath(wd.replace("\\", "/")).strip("/.")]
            for wk in WORKDIR_KEYS:
                wd = _scalar(keys.get(wk))
                if wd and not commands._VAR.search(wd) and not wd.startswith(("/", "~")):
                    bases = [posixpath.normpath(wd.replace("\\", "/")).strip("/.")]
                    break
            for k, v in node.value:
                key = str(k.value).lower() if isinstance(k, ScalarNode) else ""
                if key in COMMAND_KEYS:
                    self.commands(v, bases)
                elif key == "uses":
                    self.uses(v, bases)
                elif key in ("template", "local") and isinstance(v, ScalarNode):
                    self.template(v, key)
                elif key == "include":
                    self.include(v)
                elif key in ("inputs", "with") and isinstance(v, MappingNode):
                    self.inputs(v, bases)
                elif key in ("env", "variables", "secrets", "parameters", "matrix", "defaults"):
                    continue                                    # configuration values are never read
                else:
                    self.walk(v, bases, depth + 1)

    # ------------------------------------------------------------------ command steps
    def commands(self, node: Node, bases: list[str]) -> None:
        if isinstance(node, ScalarNode):
            self.command_text(str(node.value), node, bases)
        elif isinstance(node, SequenceNode):
            for item in node.value:
                if isinstance(item, ScalarNode):
                    self.command_text(str(item.value), item, bases)
                else:
                    self.walk(item, bases, 1)
        elif isinstance(node, MappingNode):
            self.walk(node, bases, 1)

    def command_text(self, text: str, node: Node, bases: list[str]) -> None:
        if len(text) > 200_000:
            self.b.count("commands_too_long")
            return
        span = (node.start_mark.line + 1, max(node.end_mark.line + 1, node.start_mark.line + 1))
        for logical in _logical_lines(text.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
            self.b.count("command_lines")
            for ref in commands.extract(commands.preprocess(logical.strip(), "", "ps"), "any"):
                self.em.reference(self.src, "Pipeline", self.path, self.lines, span, ref, bases, 0.85, "regex")

    # ------------------------------------------------------------------ structured fields
    def uses(self, node: Node, bases: list[str]) -> None:
        v = _scalar(node)
        if v is None:
            return
        v = v.strip()
        line = node.start_mark.line + 1
        if not v.startswith("./"):
            self.b.count("uses_external")
            return
        target = v[2:]
        if posixpath.splitext(target)[1].lower() in (".yml", ".yaml"):
            self.em.structured(self.src, "Pipeline", self.path, line, "./" + target, "CALLS", [""], "uses")
            return
        for name in ("action.yml", "action.yaml"):
            hit = self.em.rs.exists(posixpath.join(posixpath.normpath(target), name))
            if hit:
                self.em.structured(self.src, "Pipeline", self.path, line, posixpath.join(target, name), "CALLS", [""], "uses")
                return
        self.b.count("refs_missing")
        self.b.unres(self.src, v, "missing_file", self.path, line)

    def template(self, node: ScalarNode, key: str) -> None:
        v = str(node.value).strip()
        line = node.start_mark.line + 1
        if not v or commands._VAR.search(v) and not v.startswith(commands.ROOT):
            self.b.count("unexpanded_variable")
            self.b.unres(self.src, v[:commands.MAX_TOKEN_LEN], "unexpanded_variable", self.path, line)
            return
        if "@" in v or self.system == "gitlab-ci" and key == "template" or v.startswith(("http://", "https://")):
            self.b.count("templates_external")
            return
        if posixpath.splitext(v)[1].lower() not in (".yml", ".yaml"):
            self.b.count("templates_not_yaml")
            return
        base = [self.dir] if not v.startswith("/") else [""]
        self.em.structured(self.src, "Pipeline", self.path, line, v.lstrip("/") if v.startswith("/") else v, "CALLS", base, "template")

    def include(self, node: Node) -> None:
        if isinstance(node, ScalarNode):
            self.template(node, "local")
        elif isinstance(node, SequenceNode):
            for item in node.value:
                if isinstance(item, ScalarNode):
                    self.template(item, "local")
                elif isinstance(item, MappingNode):
                    for k, v in item.value:
                        if isinstance(k, ScalarNode) and str(k.value).lower() in ("local", "template") and isinstance(v, ScalarNode):
                            self.template(v, str(k.value).lower())
        elif isinstance(node, MappingNode):
            for k, v in node.value:
                if isinstance(k, ScalarNode) and str(k.value).lower() == "local" and isinstance(v, ScalarNode):
                    self.template(v, "local")

    def inputs(self, node: MappingNode, bases: list[str]) -> None:
        for k, v in node.value:
            key = str(k.value).lower() if isinstance(k, ScalarNode) else ""
            if key in COMMAND_KEYS:
                self.commands(v, bases)
                continue
            if not isinstance(v, ScalarNode):
                continue
            listed = key in PATH_INPUT_KEYS
            for part in re.split(r"[\n;]+", str(v.value)):
                part = part.strip().lstrip("-!").strip()
                if not part or len(part) > commands.MAX_TOKEN_LEN or commands._SECRETISH.search(part) or "://" in part:
                    continue
                if not (commands.is_path_word(part.replace("*", "x").replace("?", "x")) or commands.is_variable_path(part)):
                    continue
                if commands.is_variable_path(part) and not commands.is_path_word(part) and not part.startswith(commands.ROOT):
                    if listed:
                        self.b.count("unexpanded_variable")
                        self.b.unres(self.src, part, "unexpanded_variable", self.path, v.start_mark.line + 1)
                    continue
                script = posixpath.splitext(part)[1].lower() in commands.SCRIPT_EXT
                self.em.structured(self.src, "Pipeline", self.path, v.start_mark.line + 1, part, "CALLS" if script and key in ("filepath", "scriptpath", "script") else "DEPENDS_ON",
                                   bases, "input", listed)
        for k, v in node.value:
            if not isinstance(v, ScalarNode):
                self.walk(v, bases, 2)


def _logical_lines(lines: list[str]) -> list[str]:
    """Join continued lines (`\\`, a trailing backtick, `^`) into one logical command line."""
    out, cur = [], ""
    for ln in lines:
        s = ln.rstrip()
        if s.endswith((" \\", "\t\\", "`", " ^")):                  # a lone trailing backslash is a Windows directory (`cd build\`), not a continuation
            cur += s[:-1] + " "
            continue
        out.append(cur + s)
        cur = ""
    if cur:
        out.append(cur)
    return out
