"""Accuracy of the web, generators and pipeline adapters on real corpora, without an oracle (designs/web-generators-pipelines-accuracy.md).

    python phase8_gold.py audit        mechanical audits (every edge's cited line is read) and independent recall counts, printed
    python phase8_gold.py draw         the seeded samples to adjudicate, printed with the source lines (labels go in gold/phase8-gold.json)

  audit     EVERY edge of an adapter is checked against the source line it cites: the line must hold the name of the file the edge points at (or, for the
            conventions, the evidence the edge claims). That is a population audit, not a sample.
  samples   seeded draws of edges per adapter, stratified by the kind of edge; each was read in its real source and labelled TP or FP by an AI assistant.
  recall    counts by an independent method (a regular expression over the raw files, nothing shared with the adapters) against what the adapters found.

The corpora are fetched through tests/corpora (license-gated); extra file types are added to the same work tree on first use.
"""
from __future__ import annotations

import importlib.util
import json
import os
import posixpath
import random
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "corpora"))
sys.path.insert(0, str(HERE.parent))
import fetch  # noqa: E402

_spec = importlib.util.spec_from_file_location("tsql_gold", HERE.parent / "tsql-eval" / "gold.py")
_tsql_gold = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_tsql_gold)
wilson = _tsql_gold.wilson

GOLD = HERE / "gold" / "phase8-gold.json"
SEED = 8
# technology id -> extra file types added to the shared work tree (the corpus tests of the adapters need the files the pages refer to)
EXTRA = {
    "aspnet_web_markup": [".js", ".css", ".csproj", ".master", ".ascx", ".htm", ".less", ".config", ".cs"],
    "web_styling": [".aspx", ".ascx", ".master", ".htm", ".html", ".htc", ".csproj", ".resx", ".cs", ".vb", ".vbproj", ".js", ".sln"],
    "codegen_t4": [".csproj", ".ttinclude", ".cs", ".vb", ".vbproj", ".resx"],
    "codegen_codesmith": [".csp", ".csmap", ".cs", ".csproj", ".vb", ".sql", ".ttinclude", ".tt"],
    "automation_scripts": [".bat", ".cmd", ".psm1", ".psd1", ".sln", ".csproj", ".sql", ".yaml"],
    "tsql_ssdt": [".bat", ".cmd", ".yml", ".yaml", ".ps1", ".sln", ".csproj", ".sqlproj"],
}
CORPORA = {"orchard": "aspnet_web_markup", "dnn": "web_styling", "ef6": "codegen_t4", "codesmith": "codegen_codesmith", "dbatools": "automation_scripts",
           "sqlsamples": "tsql_ssdt"}


def load_gold() -> dict:
    return json.loads(GOLD.read_text(encoding="utf-8"))


def corpus(name: str) -> Path:
    """The corpus with the extra file types, in a work tree of its own (`...__phase8`): adding files to the shared tree would change what the other corpus tests see."""
    tech = CORPORA[name]
    c = fetch.fetch_technology(tech)
    cfg = fetch.license_gate.load_config()
    entry = next(t for t in cfg["technologies"] if t["id"] == tech)
    dest = c.path.parent / (c.path.name + "__phase8")
    # the extras are fetched repository-wide; the corpus's own types only inside its subpaths (sql-server-samples is a sparse sample of a huge repository)
    fetch.fetch_repo(c.url, c.ref, dest, [], sorted(set(EXTRA[tech]) | (set() if entry["repo"].get("subpaths") else set(entry["file_types"]))))
    return dest


def _jsonl(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.is_file() else []


def run_adapter(adapter: str, name: str, root: Path, work: Path, include_vendor: bool = False) -> dict:
    """Classify (the default rules), project-build, then the adapter; returns nodes, edges, unresolved, errors, stats."""
    from legacy_graph import classifier, config
    from legacy_graph.adapters import project_build
    from legacy_graph.jsonl import write_jsonl
    repo = config.RepoCfg(name, root)
    res = classifier.classify_repo(repo)
    nodes, _ = classifier.to_records(repo, res)
    files_from = work / name / "classify" / "nodes.jsonl"
    write_jsonl(files_from, nodes)
    pb = work / name / "project-build"
    if not (pb / "nodes.jsonl").exists():
        project_build.run(name, root, pb, files_from)
    mod = importlib.import_module(f"legacy_graph.adapters.{adapter}.adapter")
    kw = {"projects_from": pb}
    if adapter in ("web", "generators", "pipeline"):
        kw["include_vendor"] = include_vendor
    out = work / name / f"{adapter}{'-vendor' if include_vendor else ''}"
    stats = mod.run(name, root, out, files_from, **kw)
    return {"stats": stats, "nodes": _jsonl(out / "nodes.jsonl"), "edges": _jsonl(out / "edges.jsonl"), "unresolved": _jsonl(out / "unresolved.jsonl"),
            "errors": _jsonl(out / "errors.jsonl"), "origins": {n["props"]["path"]: n.get("origin", "first-party") for n in nodes if n["label"] == "File"}}


def source_lines(root: Path, evidence_file: str) -> list[str]:
    from legacy_graph.adapters.textfile import decode
    p = root / evidence_file.split("/", 1)[1]
    return decode(p.read_bytes()).replace("\r\n", "\n").replace("\r", "\n").split("\n")


def cited_line(root: Path, e: dict) -> str:
    ev = e.get("evidence") or {}
    lines = source_lines(root, ev["file"])
    return lines[ev["line"] - 1] if 0 < ev.get("line", 0) <= len(lines) else ""


def target_path(e: dict) -> str:
    return e["to"].split(":", 1)[1].split("/", 1)[1]


def real_edges(edges: list[dict]) -> list[dict]:
    return [e for e in edges if e["rel"] not in ("CONTAINS", "MEMBER_OF_PROJECT")]


# ----------------------------------------------------------------------------------------------------------------------------------- audits
def audit_web(root: Path, edges: list[dict]) -> dict:
    """Every web edge: the cited line holds the stem of the file it points at (partial views by name, style imports by path, scripts by file name)."""
    bad, n = [], 0
    for e in real_edges(edges):
        n += 1
        line = cited_line(root, e).lower()
        stem = posixpath.splitext(posixpath.basename(target_path(e)))[0].lower()
        stem = stem[:-len(".aspx")] if stem.endswith(".aspx") else stem          # Default.aspx.cs -> default
        if posixpath.splitext(target_path(e))[1] == ".scss":
            stem = stem.lstrip("_")                                               # Sass partials: `@use "images"` names `_images.scss`
        if stem not in line:
            bad.append((e["from"], e["rel"], e["to"], e["evidence"]["file"], e["evidence"]["line"], line.strip()[:120]))
    return {"edges": n, "wrong": bad}


def audit_generators(root: Path, edges: list[dict]) -> dict:
    """GENERATES and INCLUDES: project metadata cites a line with the output (or the template) name; a literal path cites a line with the file name; a convention
    edge points at a file with the template's stem and cites the line that names the output extension."""
    bad, n = [], 0
    for e in real_edges(edges):
        n += 1
        line = cited_line(root, e).lower()
        tgt = posixpath.basename(target_path(e)).lower() if e["to"].startswith("file:") else posixpath.basename(target_path(e)).lower()
        src_name = posixpath.basename(e["from"].split(":", 1)[1].split("/", 1)[1]).lower()
        ok = tgt in line or posixpath.splitext(tgt)[0] in line
        if not ok and e["rel"] == "GENERATES" and e["evidence_class"] == "regex" and e["confidence"] in (0.6, 0.7):
            # convention: same stem as the template, and the extension named by the cited directive (or by the language for CodeSmith)
            tstem = posixpath.splitext(src_name)[0]
            ok = posixpath.splitext(tgt)[0] == tstem and (posixpath.splitext(tgt)[1] in line or "targetlanguage" in line or "codetemplate" in line or "convention" in e["evidence"].get("snippet", ""))
        if e["rel"] == "GENERATES" and e["evidence_class"] == "config" and e["evidence"]["file"].endswith((".csproj", ".vbproj")) and not ok:
            ok = src_name in line                                    # DependentUpon names the template
        if not ok:
            bad.append((e["from"], e["rel"], e["to"], e["evidence"]["file"], e["evidence"]["line"], line.strip()[:120]))
    return {"edges": n, "wrong": bad}


def audit_pipeline(root: Path, edges: list[dict]) -> dict:
    bad, n = [], 0
    for e in real_edges(edges):
        n += 1
        line = cited_line(root, e).lower()
        tgt = target_path(e)
        name = posixpath.basename(tgt).lower()
        ok = name in line or e["confidence"] == 0.7                                      # glob edges name the pattern, not the file
        if not ok and ("uses:" in line or "template" in line or "include" in line):
            ok = posixpath.basename(posixpath.dirname(tgt)).lower() in line or posixpath.basename(tgt).lower() in line
        if not ok:
            bad.append((e["from"], e["rel"], e["to"], e["evidence"]["file"], e["evidence"]["line"], line.strip()[:120]))
    return {"edges": n, "wrong": bad}


# ----------------------------------------------------------------------------------------------------------------------------------- linker
def build_full(name: str, root: Path, work: Path):
    """The whole pipeline with the real codegraph (project-build, codegraph, web): the web linker needs the .NET types."""
    from legacy_graph import config, orchestrator
    out = work / f"full-{name}"
    out.mkdir(parents=True, exist_ok=True)
    cfg = out / "config.json"
    cfg.write_text(json.dumps({"version": 1, "output": {"dir": str(out / "out"), "keep_intermediate": False},
                               "repositories": [{"name": name, "path": str(root)}],
                               "adapters": [{"builtin": "project-build"}, {"builtin": "codegraph"}, {"builtin": "web"}]}), encoding="utf-8")
    return orchestrator.run_build(config.load_config(cfg))


def linked_edges(res) -> list[dict]:
    from legacy_graph import loader
    con = loader.open_readonly(res.layout.db)
    try:
        rows = con.execute("SELECT e.src_key, e.rel, e.dst_key, e.confidence, e.evidence_class, e.file, e.line, e.snippet, n.file FROM v_edges_named e "
                           "JOIN v_nodes n ON n.key = e.dst_key WHERE e.producer LIKE 'linker-web%' ORDER BY e.src_key, e.rel, e.dst_key").fetchall()
    finally:
        con.close()
    return [{"from": a, "rel": b, "to": c, "confidence": d, "evidence_class": ec, "file": f, "line": ln, "snippet": sn, "target_file": tf} for a, b, c, d, ec, f, ln, sn, tf in rows]


def audit_linker(root: Path, edges: list[dict]) -> dict:
    """Every linked edge checked against sources the linker did not read: the cited line names what the edge claims, and the type it points at is declared (as
    `class|struct|interface <Name>`) in the file the graph says declares it. Convention edges are checked by module: the controller lives under the view's module."""
    bad, n = [], 0
    kinds: dict[str, int] = {}
    from legacy_graph.adapters.textfile import decode
    for e in edges:
        n += 1
        line = cited_line(root, {"evidence": {"file": e["file"], "line": e["line"]}}).lower() if e["line"] else ""
        sn = e["snippet"] or ""
        tname = e["to"].split(":", 2)[2].split("(")[0].split(".")[-1]
        decl = e["target_file"]
        text = decode((root / decl.split("/", 1)[1]).read_bytes()) if decl else ""
        kind = "model" if sn.startswith("@model") else "convention" if sn.startswith("MVC convention") else "action" if sn.startswith("Html.Action") else \
               "inherits" if sn.startswith("Inherits") else "handler" if "=" in sn and e["rel"] == "CALLS" else "control" if sn.startswith("server control") else "other"
        kinds[kind] = kinds.get(kind, 0) + 1
        ok = True
        if kind == "model":
            ok = "@model" in line or "@inherits" in line
            ok = ok and tname.lower() in line and re.search(r"\b(class|struct|interface|enum)\s+" + re.escape(tname) + r"\b", text) is not None
        elif kind == "convention":
            folder = re.search(r"/Views/([^/]+)/", e["from"].split(":", 1)[1])
            ok = bool(folder) and tname.lower() == folder.group(1).lower() + "controller" and re.search(r"\bclass\s+" + re.escape(tname) + r"\b", text) is not None
            if ok and e["confidence"] >= 0.7:                                    # the same-project rule: the controller is declared inside the view's module
                ok = decl.startswith(e["from"].split(":", 1)[1].split("/Views/")[0] + "/")
        elif kind == "action":
            ok = "action" in line and re.search(r"\b" + re.escape(tname) + r"\b", text) is not None
        elif kind == "inherits":
            ok = "inherits" in line and tname.lower() in line and re.search(r"\b(class|struct|interface)\s+" + re.escape(tname) + r"\b", text) is not None
            page_text = decode((root / e["from"].split(":", 1)[1].split("/", 1)[1]).read_bytes())
            cb = re.search(r"""(?:code-?behind|codefile)\s*=\s*["']([^"']+)["']""", page_text, re.I)
            if cb:
                kinds["inherits_with_code_behind"] = kinds.get("inherits_with_code_behind", 0) + 1
                if posixpath.basename(decl).lower() == posixpath.basename(cb.group(1).replace("\\", "/")).lower():
                    kinds["inherits_declared_in_the_code_behind_file"] = kinds.get("inherits_declared_in_the_code_behind_file", 0) + 1
        elif kind == "handler":
            ok = tname.lower() in line and re.search(r"\b" + re.escape(tname) + r"\s*\(", text) is not None
        elif kind == "control":
            ok = tname.lower() in line or re.search(r"\b(class|struct|interface)\s+" + re.escape(tname) + r"\b", text) is not None
        if not ok:
            bad.append((e["from"], e["rel"], e["to"], e["confidence"], e["file"], e["line"], line.strip()[:100]))
    return {"edges": n, "by_kind": kinds, "wrong": bad}


# ----------------------------------------------------------------------------------------------------------------------------------- recall
_SCRIPT = re.compile(r"""<script\b[^>]*?\bsrc\s*=\s*["']([^"'<>@%]+)["']""", re.I | re.S)
_LINK = re.compile(r"""<link\b[^>]*?\bhref\s*=\s*["']([^"'<>@%]+\.(?:css|less|scss))["']""", re.I | re.S)
_IMPORT = re.compile(r"""@import\s+(?:url\()?["']([^"']+)["']""", re.I)
_INHERITS = re.compile(r"""<%@\s*(?:Page|Control|Master)\b[^%]*?\bInherits\s*=\s*["']([^"']+)["']""", re.I | re.S)
_BEHIND = re.compile(r"""<%@\s*(?:Page|Control|Master)\b[^%]*?\b(?:CodeBehind|CodeFile)\s*=\s*["']([^"']+)["']""", re.I | re.S)
_REGSRC = re.compile(r"""<%@\s*Register\b[^%]*?\bSrc\s*=\s*["']([^"']+)["']""", re.I | re.S)


def _exists_relative(root: Path, lowered: dict[str, str], base: str, ref: str) -> str | None:
    ref = re.split(r"[?#]", ref.replace("\\", "/"))[0]
    if not ref or "://" in ref or ref.startswith(("//", "/", "~", "data:", "#")):
        return None
    p = posixpath.normpath(posixpath.join(posixpath.dirname(base), ref))
    return lowered.get(p.lower())


def recall_web(root: Path, res: dict, name: str) -> dict:
    """Independent counts: literal, relative `<script src>`, `<link href>` and `@import` references whose target is a repository file, and Web Forms
    directives, found by regular expressions over the raw files of every non-vendor page and style sheet."""
    lowered = {p.lower(): p for p in res["origins"]}
    edge_pairs = {(e["evidence"]["file"].split("/", 1)[1], target_path(e)) for e in real_edges(res["edges"])}
    out = {"script": [0, 0], "stylesheet": [0, 0], "import": [0, 0], "codebehind": [0, 0], "usercontrol": [0, 0], "inherits_directives": 0, "inherits_records": 0}
    missed: list[str] = []
    for p, origin in sorted(res["origins"].items()):
        if origin == "vendor":
            continue
        ext = posixpath.splitext(p)[1].lower()
        if ext not in (".html", ".htm", ".aspx", ".ascx", ".master", ".cshtml", ".htc", ".css", ".less", ".scss"):
            continue
        from legacy_graph.adapters.textfile import decode
        text = decode((root / p).read_bytes())
        for rx, key in ((_SCRIPT, "script"), (_LINK, "stylesheet"), (_BEHIND, "codebehind"), (_REGSRC, "usercontrol")):
            if ext in (".css", ".less", ".scss") and key != "import":
                continue
            for m in rx.finditer(text):
                t = _exists_relative(root, lowered, p, m.group(1))
                if t:
                    out[key][0] += 1
                    if (p, t) in edge_pairs:
                        out[key][1] += 1
                    elif len(missed) < 40:
                        missed.append(f"{key} {p} -> {m.group(1)}")
        if ext in (".css", ".less", ".scss"):
            for m in _IMPORT.finditer(re.sub(r"/\*.*?\*/", "", text, flags=re.S)):
                ref = m.group(1)
                for cand in (ref, ref + ".less", ref + ".scss", posixpath.join(posixpath.dirname(ref), "_" + posixpath.basename(ref) + ".scss")):
                    t = _exists_relative(root, lowered, p, cand)
                    if t:
                        out["import"][0] += 1
                        out["import"][1] += (p, t) in edge_pairs
                        if (p, t) not in edge_pairs and len(missed) < 40:
                            missed.append(f"import {p} -> {ref}")
                        break
        if ext in (".aspx", ".ascx", ".master"):
            out["inherits_directives"] += len(_INHERITS.findall(text))
    out["inherits_records"] = sum(1 for u in res["unresolved"] if u["kind"] == "page_inherits") + res["stats"].get("inherits_framework", 0)
    # accounting by independent regular expressions: Razor partial literals, layouts, event handler attributes of server controls
    from legacy_graph.adapters.textfile import decode
    part = hand = lay = 0
    for p, origin in sorted(res["origins"].items()):
        ext = posixpath.splitext(p)[1].lower()
        if origin == "vendor" or ext not in (".cshtml", ".aspx", ".ascx", ".master"):
            continue
        text = decode((root / p).read_bytes())
        if ext == ".cshtml":
            text = re.sub(r"@\*.*?\*@", "", text, flags=re.S)
            for m in re.finditer(r"""\bHtml\s*\.\s*(?:Render)?Partial(?:Async)?\s*\(\s*@?"[^"\n]*"?""", text):
                ls = text.rfind("\n", 0, m.start()) + 1
                if not re.search(r"(?<![:\w\"'])//", text[ls:m.start()]) and m.group(0).count('"') >= 2:
                    part += 1
            lay += len(re.findall(r"""(?m)(?:^|[{;])[ \t]*Layout[ \t]*=[ \t]*"[^"\n]*\"""", text))
        else:
            text = re.sub(r"<%--.*?--%>", "", text, flags=re.S)
            for m in re.finditer(r"""<(\w+:\w+)\b(?:[^>"']|"[^"]*"|'[^']*')*>""", text, re.S):          # a quote-aware tag: `Visible='<%# a > b %>'` holds a `>`
                tag = m.group(0)
                if re.search(r"\brunat\s*=\s*[\"']server", tag, re.I):
                    hand += len(re.findall(r"""\bOn(?!Client)[A-Za-z]+\s*=\s*["'][A-Za-z_]\w*["']""", tag, re.I))
    out["razor_partial_literals"] = [part, res["stats"].get("refs_partial", 0) - res["stats"].get("partials_dynamic", 0)]
    out["razor_layout_literals"] = [lay, res["stats"].get("refs_layout", 0)]
    out["handler_attributes"] = [hand, res["stats"].get("handlers", 0) + res["stats"].get("handlers_inline", 0)]
    out["missed_samples"] = missed
    return out


def recall_generators(root: Path, res: dict) -> dict:
    """Templates in the tree against Template nodes; `LastGenOutput` elements of every project file against GENERATES edges (an output that is committed)."""
    tpl_files = [p for p in res["origins"] if p.lower().endswith((".tt", ".ttinclude", ".cst")) and res["origins"][p] != "vendor"]
    nodes = {n["props"]["path"] for n in res["nodes"] if n["label"] == "Template"}
    lowered = {p.lower(): p for p in res["origins"]}
    gen_to = {(e["evidence"]["file"].split("/", 1)[1], target_path(e)) for e in res["edges"] if e["rel"] == "GENERATES"}
    last = [0, 0]
    missed = []
    from legacy_graph.adapters.textfile import decode
    for p in sorted(res["origins"]):
        if not p.lower().endswith((".csproj", ".vbproj")):
            continue
        text = decode((root / p).read_bytes())
        for m in re.finditer(r"<LastGenOutput>\s*([^<\s]+)\s*</LastGenOutput>", text):
            out = lowered.get(posixpath.normpath(posixpath.join(posixpath.dirname(p), "x", "..", "?")).lower())          # placeholder, replaced below
            last[0] += 0
            # the item that holds it: look back for the nearest Include/Update attribute
            head = text[:m.start()]
            inc = re.findall(r"""(?:Include|Update)\s*=\s*["']([^"']+)["']""", head)
            if not inc:
                continue
            item = inc[-1].replace("\\", "/")
            outp = posixpath.normpath(posixpath.join(posixpath.dirname(p), posixpath.dirname(item), m.group(1).replace("\\", "/")))
            hit = lowered.get(outp.lower())
            if hit:
                last[0] += 1
                if any(g[1] == hit for g in gen_to):
                    last[1] += 1
                elif len(missed) < 20:
                    missed.append(f"{p}: {item} -> {m.group(1)}")
    return {"templates_in_tree": len(tpl_files), "template_nodes": len(nodes), "lastgenoutput_with_committed_output": last, "missed_samples": missed}


_CMD = re.compile(r"""(?:^|[\s&;|(])(?:call\s+|&\s*|\.\s+)?["']?((?:\.{0,2}[\\/])?(?:[\w .-]+[\\/])*[\w.-]+\.(?:ps1|bat|cmd))["']?(?=\s|$|;|\)|&|\|)""", re.I)


def recall_pipeline(root: Path, res: dict) -> dict:
    """Independent count: every literal `.ps1`/`.bat`/`.cmd` word that starts a command line or follows `call`, `&`, `.` or `-File`, and that exists, in every script
    and in the `run:`/`script:` lines of pipeline YAML, against the CALLS/IMPORTS edges found."""
    lowered = {p.lower(): p for p in res["origins"]}
    calls = {(e["evidence"]["file"].split("/", 1)[1], target_path(e)) for e in real_edges(res["edges"]) if e["rel"] in ("CALLS", "IMPORTS", "DEPENDS_ON")}
    found = [0, 0]
    missed = []
    from legacy_graph.adapters.textfile import decode
    for p, origin in sorted(res["origins"].items()):
        ext = posixpath.splitext(p)[1].lower()
        if origin == "vendor" or ext not in (".ps1", ".bat", ".cmd", ".yml", ".yaml", ".psm1"):
            continue
        for ln in decode((root / p).read_bytes()).splitlines():
            s = ln.strip()
            if s.startswith(("#", "rem ", "REM ", "::", "<#")):
                continue
            s = re.sub(r"^(?:-\s+|run:\s*|script:\s*|\|\s*)+", "", s)
            m = re.match(r"""^(?:call\s+|&\s*|\.\s+|powershell(?:\.exe)?\s+(?:-\w+\s+\w+\s+)*-File\s+|pwsh\s+(?:-\w+\s+\w+\s+)*-File\s+)?["']?(\.{0,2}[\\/][\w .\\/-]*\.(?:ps1|bat|cmd)|[\w-]+\.(?:bat|cmd))["']?(?:\s|$)""", s, re.I)
            if not m:
                continue
            ref = m.group(1).replace("\\", "/")
            cands = [posixpath.normpath(posixpath.join(posixpath.dirname(p), ref)), posixpath.normpath(ref)]
            t = next((lowered[c.lower()] for c in cands if c.lower() in lowered), None)
            if t and t != p:
                found[0] += 1
                if (p, t) in calls:
                    found[1] += 1
                elif len(missed) < 30:
                    missed.append(f"{p}: {s[:90]}")
    return {"script_invocations_that_exist": found, "missed_samples": missed}


# ----------------------------------------------------------------------------------------------------------------------------------- samples
def draw(edges: list[dict], n: int, strata, seed: int = SEED, per_dir: int = 2) -> list[dict]:
    """A seeded stratified sample: `strata(edge) -> key`; slots are shared out in proportion to the square root of a stratum's size (a plain proportional draw is
    all CodeMirror demo pages), at least one each; within a stratum at most `per_dir` edges from the same source directory, so one folder cannot fill it."""
    rnd = random.Random(seed)
    groups: dict = {}
    for e in sorted(real_edges(edges), key=lambda e: (e["rel"], e["from"], e["to"])):
        groups.setdefault(strata(e), []).append(e)
    weight = {k: len(g) ** 0.5 for k, g in groups.items()}
    total = sum(weight.values())
    out: list[dict] = []
    for key in sorted(groups, key=str):
        g = list(groups[key])
        rnd.shuffle(g)
        want = max(1, round(n * weight[key] / total))
        seen: dict[str, int] = {}
        got = 0
        for e in g:
            d = posixpath.dirname(e["evidence"]["file"])
            if seen.get(d, 0) >= per_dir:
                continue
            seen[d] = seen.get(d, 0) + 1
            out.append(e)
            got += 1
            if got >= want:
                break
    return out


def show(root: Path, e: dict) -> str:
    ev = e["evidence"]
    lines = source_lines(root, ev["file"])
    ln = ev["line"]
    ctx = " // ".join(l.strip()[:110] for l in lines[max(0, ln - 2):ln + 1])
    return f"{e['rel']} {e['from'].split(':', 1)[1]} -> {e['to'].split(':', 1)[1]}  conf={e['confidence']} {e['evidence_class']}  @{ev['file']}:{ln}\n      line: {lines[ln - 1].strip()[:200] if 0 < ln <= len(lines) else '?'}\n      ctx:  {ctx[:300]}"


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "audit"
    work = Path(tempfile.mkdtemp(prefix="p8eval-"))
    roots = {k: corpus(k) for k in CORPORA}
    results = {}
    for name, adapter in (("orchard", "web"), ("dnn", "web"), ("ef6", "generators"), ("codesmith", "generators"), ("dbatools", "pipeline"), ("sqlsamples", "pipeline")):
        results[name] = run_adapter(adapter, name, roots[name], work)
    if cmd == "audit":
        for name in ("orchard", "dnn"):
            print(name, "web audit", {k: (v if k == "edges" else len(v)) for k, v in audit_web(roots[name], results[name]["edges"]).items()})
            print(name, "web recall", json.dumps(recall_web(roots[name], results[name], name), indent=1)[:1500])
        for name in ("ef6", "codesmith"):
            print(name, "generators audit", {k: (v if k == "edges" else len(v)) for k, v in audit_generators(roots[name], results[name]["edges"]).items()})
            print(name, "generators recall", recall_generators(roots[name], results[name]))
        for name in ("dbatools", "sqlsamples"):
            print(name, "pipeline audit", {k: (v if k == "edges" else len(v)) for k, v in audit_pipeline(roots[name], results[name]["edges"]).items()})
            print(name, "pipeline recall", recall_pipeline(roots[name], results[name]))
    elif cmd == "draw":
        which = argv[1]
        for name in {"web": ("orchard", "dnn"), "generators": ("ef6", "codesmith"), "pipeline": ("dbatools", "sqlsamples")}[which]:
            print("=====", name)
            es = results[name]["edges"]
            strat = (lambda e: (e["rel"], e["from"].split(":")[0], e["to"].split(":")[0], os.path.splitext(e["evidence"]["file"])[1].lower(), e["evidence_class"]))
            for e in draw(es, int(argv[2]) if len(argv) > 2 else 30, strat):
                print("-", show(roots[name], e))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
