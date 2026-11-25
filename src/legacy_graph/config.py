"""Build configuration (design doc section 4.2): source repositories, output directory, adapters, classification."""
from __future__ import annotations

import json
import os
import string
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .ids import REPO_NAME_RE
from .llmlink.settings import LlmCfg, parse_llm

CONFIG_VERSION = 1
ORIGINS = ("first-party", "vendor", "generated", "demo")
ADAPTER_PLACEHOLDERS = {"repo_name", "repo_path", "out_dir", "work_dir", "scope"}
# Adapters shipped with the package. They run as subprocesses like any other adapter (`python -I` so that nothing in the
# repository being read can shadow a module), and may read the classifier's file list for their repository.
BUILTIN_ADAPTERS = {
    "project-build": ["-I", "-m", "legacy_graph.adapters.project_build", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}",
                      "--out", "{out_dir}", "--files-from", "{work_dir}/classify/{repo_name}/nodes.jsonl"],
    # needs codegraph (python install.py --with-codegraph) and, for assembly names and cross-project checks, the project-build adapter first
    "codegraph": ["-I", "-m", "legacy_graph.adapters.codegraph", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}",
                  "--out", "{out_dir}", "--files-from", "{work_dir}/classify/{repo_name}/nodes.jsonl",
                  "--projects-from", "{work_dir}/adapters/project-build/{repo_name}"],
    "xml": ["-I", "-m", "legacy_graph.adapters.xmlfiles", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}",
            "--out", "{out_dir}", "--files-from", "{work_dir}/classify/{repo_name}/nodes.jsonl"],
    # classic ASP, VBScript, VB6 classes and modules; reads the project-build adapter's output when it ran first (for MEMBER_OF_PROJECT)
    "vb6-asp": ["-I", "-m", "legacy_graph.adapters.vbasp", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}",
                "--out", "{out_dir}", "--files-from", "{work_dir}/classify/{repo_name}/nodes.jsonl",
                "--projects-from", "{work_dir}/adapters/project-build/{repo_name}"],
    # web markup, generators and pipelines (Phase 8); `web` and `generators` read the project-build output for file membership when it ran before them
    "web": ["-I", "-m", "legacy_graph.adapters.web", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}",
            "--out", "{out_dir}", "--files-from", "{work_dir}/classify/{repo_name}/nodes.jsonl",
            "--projects-from", "{work_dir}/adapters/project-build/{repo_name}"],
    "generators": ["-I", "-m", "legacy_graph.adapters.generators", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}",
                   "--out", "{out_dir}", "--files-from", "{work_dir}/classify/{repo_name}/nodes.jsonl",
                   "--projects-from", "{work_dir}/adapters/project-build/{repo_name}"],
    "pipeline": ["-I", "-m", "legacy_graph.adapters.pipeline", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}",
                 "--out", "{out_dir}", "--files-from", "{work_dir}/classify/{repo_name}/nodes.jsonl",
                 "--projects-from", "{work_dir}/adapters/project-build/{repo_name}"],
    "tsql": ["-I", "-m", "legacy_graph.adapters.tsql", "--repo-name", "{repo_name}", "--repo-path", "{repo_path}",
             "--out", "{out_dir}", "--files-from", "{work_dir}/classify/{repo_name}/nodes.jsonl",
             "--cache-dir", "{work_dir}/cache/tsql"],
}


def builtin_command(name: str) -> list[str]:
    return [sys.executable.replace("{", "{{").replace("}", "}}"), *BUILTIN_ADAPTERS[name]]


_TOP_KEYS = {"version", "comment", "output", "repositories", "adapters", "classification", "llm"}


class ConfigError(ValueError):
    """Raised with every problem found, one per line, each prefixed by its JSON path."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("invalid configuration:\n  " + "\n  ".join(errors))


@dataclass(frozen=True)
class RepoCfg:
    name: str
    path: Path
    ref: str | None = None
    scopes: tuple[str, ...] = ("all",)


@dataclass(frozen=True)
class OutputCfg:
    dir: Path
    include_snippets: bool = True
    keep_intermediate: bool = False


@dataclass(frozen=True)
class AdapterCfg:
    name: str
    command: tuple[str, ...]
    timeout_seconds: int = 3600
    repos: tuple[str, ...] | None = None       # None = every repository


@dataclass(frozen=True)
class ClassifyCfg:
    rules: tuple[dict, ...] = ()               # user rules: {"origin": ..., "path_glob": ..., "reason": ...}
    ignore_globs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    path: Path
    repositories: tuple[RepoCfg, ...]
    output: OutputCfg
    adapters: tuple[AdapterCfg, ...] = ()
    classification: ClassifyCfg = field(default_factory=ClassifyCfg)
    llm: LlmCfg = field(default_factory=LlmCfg)                  # optional section, off by default (Phase 9, stage 1: no model is ever called)

    def repo(self, name: str) -> RepoCfg:
        return next(r for r in self.repositories if r.name == name)


def expand_path(value: str, base: Path) -> Path:
    """Expand `~` and `${ENV}` / `$ENV`; resolve relative paths against `base` (the config file's folder)."""
    p = Path(os.path.expandvars(os.path.expanduser(value)))
    if not p.is_absolute():
        p = base / p
    return Path(os.path.normpath(p))


def _unknown(d: dict, allowed: set[str], where: str, errs: list[str]) -> None:
    for k in sorted(set(d) - allowed):
        errs.append(f"{where}: unknown key '{k}' (allowed: {sorted(allowed)})")


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def parse_config(data: object, path: Path) -> Config:
    errs: list[str] = []
    base = path.parent
    if not isinstance(data, dict):
        raise ConfigError(["$: the configuration must be a JSON object"])
    _unknown(data, _TOP_KEYS, "$", errs)
    if data.get("version") != CONFIG_VERSION:
        errs.append(f"$.version: must be {CONFIG_VERSION}, got {data.get('version')!r}")

    # ---- output
    out_raw = data.get("output")
    output = None
    if not isinstance(out_raw, dict):
        errs.append("$.output: required object with a 'dir'")
    else:
        _unknown(out_raw, {"dir", "include_snippets", "keep_intermediate"}, "$.output", errs)
        d = out_raw.get("dir")
        if not isinstance(d, str) or not d.strip():
            errs.append("$.output.dir: required, a path (absolute, or relative to the config file)")
        else:
            flags = {}
            for k, default in (("include_snippets", True), ("keep_intermediate", False)):
                v = out_raw.get(k, default)
                if not isinstance(v, bool):
                    errs.append(f"$.output.{k}: must be true or false")
                flags[k] = v if isinstance(v, bool) else default
            output = OutputCfg(expand_path(d, base), **flags)

    # ---- repositories
    repos: list[RepoCfg] = []
    rr = data.get("repositories")
    if not isinstance(rr, list) or not rr:
        errs.append("$.repositories: required, a non-empty list")
    else:
        seen_names, seen_paths = set(), {}
        for i, r in enumerate(rr):
            w = f"$.repositories[{i}]"
            if not isinstance(r, dict):
                errs.append(f"{w}: must be an object")
                continue
            _unknown(r, {"name", "path", "ref", "scopes"}, w, errs)
            name, p = r.get("name"), r.get("path")
            if not isinstance(name, str) or not REPO_NAME_RE.match(name):
                errs.append(f"{w}.name: required; lowercase letters, digits, '_' and '-' (start with a letter or digit)")
                name = None
            elif name in seen_names:
                errs.append(f"{w}.name: duplicate repository name '{name}'")
            else:
                seen_names.add(name)
            rp = None
            if not isinstance(p, str) or not p.strip():
                errs.append(f"{w}.path: required")
            else:
                rp = expand_path(p, base)
                if not rp.is_dir():
                    errs.append(f"{w}.path: not a directory: {rp}")
                    rp = None
                elif rp.resolve() in seen_paths:
                    errs.append(f"{w}.path: same directory as repository '{seen_paths[rp.resolve()]}'")
                else:
                    seen_paths[rp.resolve()] = name
            ref = r.get("ref")
            if ref is not None and not isinstance(ref, str):
                errs.append(f"{w}.ref: must be a string")
                ref = None
            scopes = r.get("scopes", ["all"])
            if not isinstance(scopes, list) or not scopes or not all(isinstance(s, str) and s for s in scopes):
                errs.append(f"{w}.scopes: must be a non-empty list of strings")
                scopes = ["all"]
            if name and rp:
                repos.append(RepoCfg(name, rp, ref, tuple(scopes)))

    if output:
        for r in repos:
            if _is_within(r.path, output.dir):          # also true when the paths are equal
                errs.append(f"$.output.dir: repository '{r.name}' is inside the output directory ({output.dir}); "
                            "the output directory may be inside a repository, not the other way round")

    # ---- adapters
    adapters: list[AdapterCfg] = []
    ar = data.get("adapters", [])
    if not isinstance(ar, list):
        errs.append("$.adapters: must be a list")
        ar = []
    names = {r.name for r in repos}
    seen_ad = set()
    for i, a in enumerate(ar):
        w = f"$.adapters[{i}]"
        if not isinstance(a, dict):
            errs.append(f"{w}: must be an object")
            continue
        _unknown(a, {"name", "command", "builtin", "timeout_seconds", "repos"}, w, errs)
        n, cmd = a.get("name"), a.get("command")
        builtin = a.get("builtin")
        if builtin is not None:
            if cmd is not None:
                errs.append(f"{w}: give either 'builtin' or 'command', not both")
            elif builtin not in BUILTIN_ADAPTERS:
                errs.append(f"{w}.builtin: unknown adapter {builtin!r} (available: {sorted(BUILTIN_ADAPTERS)})")
            else:
                cmd = builtin_command(builtin)
                n = n if n is not None else builtin
        if not isinstance(n, str) or not REPO_NAME_RE.match(n):
            errs.append(f"{w}.name: required; lowercase letters, digits, '_' and '-'")
        elif n in seen_ad:
            errs.append(f"{w}.name: duplicate adapter name '{n}'")
        else:
            seen_ad.add(n)
        if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) and c for c in cmd):
            errs.append(f"{w}.command: required, a non-empty list of strings (no shell)")
            cmd = None
        else:
            for c in cmd:
                try:
                    fields = {f for _, f, _, _ in string.Formatter().parse(c) if f}
                except ValueError as e:
                    errs.append(f"{w}.command: bad placeholder syntax in {c!r}: {e}")
                    continue
                bad = fields - ADAPTER_PLACEHOLDERS
                if bad:
                    errs.append(f"{w}.command: unknown placeholder(s) {sorted(bad)} (allowed: {sorted(ADAPTER_PLACEHOLDERS)})")
        t = a.get("timeout_seconds", 3600)
        if isinstance(t, bool) or not isinstance(t, int) or t < 1:
            errs.append(f"{w}.timeout_seconds: must be a positive integer")
            t = 3600
        only = a.get("repos")
        if only is not None:
            if not isinstance(only, list) or not all(isinstance(x, str) for x in only):
                errs.append(f"{w}.repos: must be a list of repository names")
                only = None
            else:
                for x in only:
                    if x not in names:
                        errs.append(f"{w}.repos: unknown repository '{x}'")
        if isinstance(n, str) and cmd:
            adapters.append(AdapterCfg(n, tuple(cmd), t, tuple(only) if only is not None else None))

    # ---- classification
    cl = data.get("classification", {})
    rules, ignore = [], []
    if not isinstance(cl, dict):
        errs.append("$.classification: must be an object")
    else:
        _unknown(cl, {"rules", "ignore_globs"}, "$.classification", errs)
        for i, rule in enumerate(cl.get("rules", [])):
            w = f"$.classification.rules[{i}]"
            if not isinstance(rule, dict) or rule.get("origin") not in ORIGINS or not isinstance(rule.get("path_glob"), str):
                errs.append(f"{w}: needs 'origin' (one of {list(ORIGINS)}) and 'path_glob' (string)")
            else:
                _unknown(rule, {"origin", "path_glob", "reason"}, w, errs)
                rules.append(dict(rule))
        ig = cl.get("ignore_globs", [])
        if not isinstance(ig, list) or not all(isinstance(g, str) for g in ig):
            errs.append("$.classification.ignore_globs: must be a list of strings")
        else:
            ignore = list(ig)

    llm = parse_llm(data.get("llm"), errs)

    if errs:
        raise ConfigError(errs)
    assert output is not None
    return Config(path, tuple(repos), output, tuple(adapters), ClassifyCfg(tuple(rules), tuple(ignore)), llm)


def load_config(path: Path | str) -> Config:
    p = Path(path).resolve()
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ConfigError([f"$: configuration file not found: {p}"]) from None
    except json.JSONDecodeError as e:
        raise ConfigError([f"$: {p.name} is not valid JSON: {e.msg} (line {e.lineno}, column {e.colno})"]) from None
    return parse_config(data, p)
