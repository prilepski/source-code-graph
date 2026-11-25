"""Accuracy of the classic ASP / VB6 / COM graph, measured without an oracle (see designs/asp-vb6-accuracy.md).

    python asp_vb6_gold.py            (from tests/asp-vb6-eval, inside the project venv; fetches the corpora on first use)
    python asp_vb6_gold.py draw       writes the seeded samples to stdout as JSON items to be labelled
    python asp_vb6_gold.py show N     prints the source around sampled items, for reading

Pieces:
  audits    every edge of a kind is checked mechanically against the source line it cites, with regular expressions that do not share code
            with the adapter (a population audit, not a sample): includes, CreateObject literals, page references, and that the procedure the
            edge starts from is the one that encloses the cited line.
  recall    independent counts over the source (include directives, CreateObject literals, class definitions, procedure headers, direct SQL
            calls, literal redirects) against what the graph holds.
  sample    seeded samples of the name-based call, typed-receiver call, instantiation, page-reference and SQL claims on both corpora, each read
            in its source by the adjudicator (an AI assistant, not a human) and labelled TP or FP in gold/asp-vb6-gold.json.
  chains    synthetic chain lab (ASP page -> COM ProgID -> VB6 class -> procedure -> SQL object, generated from a fixed seed, expected results known by
            construction) run through the real pipeline, plus the hand-built fixture of tests/vbasp_repo.py. SYNTHETIC: it measures the machinery
            on the styles it was written to contain, not the real repository.
"""
from __future__ import annotations

import json
import posixpath
import random
import re
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "corpora"))
sys.path.insert(0, str(HERE.parent))
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("tsql_gold", HERE.parent / "tsql-eval" / "gold.py")
_tsql_gold = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_tsql_gold)
wilson = _tsql_gold.wilson

GOLD = HERE / "gold" / "asp-vb6-gold.json"
SEED = 20261124
KEEP_CONFIDENCE = 0.5
STRATA = {                                    # corpus -> {stratum: sample size}
    "qs": {"call_by_name": 30, "call_by_receiver": 25, "instantiates_class": 15, "page_reference": 10, "sql_record": 30, "call_by_name_declared_elsewhere": 15},
    "vb": {"call_by_name": 30, "call_by_receiver": 20, "instantiates_class": 10, "call_by_name_declared_elsewhere": 10, "call_global_member": 15},
}
CORPORA = {"qs": "classic_asp_vbscript", "vb": "vb6_com"}


def load_gold() -> dict:
    return json.loads(GOLD.read_text(encoding="utf-8"))


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


class Graph:
    """The adapter's output for one corpus (adapter only: nothing linked, so every claim is the adapter's own)."""

    def __init__(self, key: str, root: Path, out: Path):
        from legacy_graph.adapters.vbasp import adapter
        self.key, self.root = key, root
        self.stats = adapter.run(key, root, out)
        rd = lambda n: [json.loads(x) for x in (out / n).read_text(encoding="utf-8").splitlines()]
        self.nodes = {n["id"]: n for n in rd("nodes.jsonl")}
        self.edges = rd("edges.jsonl")
        self.unres = rd("unresolved.jsonl")
        self._text: dict[str, list[str]] = {}

    def lines(self, evidence_file: str) -> list[str]:
        if evidence_file not in self._text:
            self._text[evidence_file] = read_text(self.root / evidence_file.split("/", 1)[1]).split("\n")
        return self._text[evidence_file]

    def line(self, evidence_file: str, n: int) -> str:
        ls = self.lines(evidence_file)
        return ls[n - 1] if 0 < n <= len(ls) else ""


# ---- strata

def stratum_of(g: Graph, e: dict) -> str | None:
    rel, snippet = e["rel"], (e.get("evidence") or {}).get("snippet", "")
    if rel == "CALLS" and e["to"].startswith(("vbproc:", "vb6:", "vbs:")):
        if "(global member)" in snippet:
            return "call_global_member"
        return "call_by_receiver" if re.search(r"\w\.\w", snippet.split(" (")[0]) and "(member of" not in snippet and not snippet.startswith("call ") else "call_by_name"
    if rel == "INSTANTIATES" and e["to"].startswith(("vbs:", "vb6:")):
        return "instantiates_class"
    if rel in ("CALLS", "IMPORTS") and e["to"].startswith(("asp:", "aspinc:", "file:")):
        return "page_reference"
    return None


def population(g: Graph) -> dict[str, list[dict]]:
    pop: dict[str, list[dict]] = defaultdict(list)
    for e in g.edges:
        s = stratum_of(g, e)
        if s and e.get("evidence"):
            pop[s].append({"stratum": s, "rel": e["rel"], "from": e["from"], "to": e["to"], "file": e["evidence"]["file"], "line": e["evidence"]["line"],
                           "snippet": e["evidence"].get("snippet", ""), "confidence": e["confidence"]})
    for u in g.unres:
        if u["kind"].startswith("sql_"):
            pop["sql_record"].append({"stratum": "sql_record", "rel": u["kind"], "from": u["from"], "to": u["text"], "file": u["file"], "line": u.get("line"),
                                      "snippet": u.get("via", ""), "confidence": 0.8})
    # the weakest spot of name-based resolution: the called name is also declared as a variable somewhere else in the same file
    for it in pop["call_by_name"]:
        name = it["to"].rsplit(":", 1)[1].split(".")[-1]
        decl = re.compile(r"(?:^|[\s:])(?:dim|private|public|redim|static)\s+(?!(?:function|sub|property|declare|enum|type|const|event)\b)[^'\n(]*\b" + re.escape(name) + r"\b", re.I)
        if any(decl.search(line) for line in g.lines(it["file"])):
            pop["call_by_name_declared_elsewhere"].append({**it, "stratum": "call_by_name_declared_elsewhere"})
    for k in pop:
        pop[k].sort(key=lambda i: (i["from"], i["to"], i["file"], i["line"] or 0, i["rel"]))
    return pop


def draw(graphs: dict[str, Graph]) -> list[dict]:
    items = []
    for key, sizes in STRATA.items():
        pop = population(graphs[key])
        for stratum, n in sizes.items():
            rng = random.Random(f"{SEED}/{key}/{stratum}")
            for it in rng.sample(pop[stratum], min(n, len(pop[stratum]))):
                items.append({"corpus": key, **it, "label": None, "note": ""})
    return items


def item_key(i: dict) -> tuple:
    return (i["corpus"], i["stratum"], i["rel"], i["from"], i["to"], i["file"], i["line"])


# ---- mechanical audits (population, independent regular expressions)

_HEADER = re.compile(r"(?<![\w.])(?<!end )(?<!exit )(?:(?:public|private|friend|static)\s+)*(?:default\s+)?(function|sub|property\s+(?:get|let|set))\s+\[?(\w+)", re.I)
_END = re.compile(r"\bend\s+(?:function|sub|property)\b", re.I)


_JS_HEADER = re.compile(r"\s*\([^)]*\)\s*(?:\{|//)")


def _is_javascript(lines: list[str], no: int, end: int) -> bool:
    """A `function name(...)` of client-side JavaScript (the header ends at column `end` of line `no`): a brace or `//` follows the parameters,
    or the next non-blank line opens a brace."""
    raw = lines[no - 1]
    if _JS_HEADER.match(raw, end):
        return True
    rest = raw[end:]
    if not rest.strip() or rest.rstrip().endswith(")"):
        nxt = next((x for x in lines[no:no + 3] if x.strip()), "")
        return nxt.lstrip().startswith("{")
    return False


def enclosing_procedure(lines: list[str], target: int) -> tuple[str | None, bool]:
    """(name of the Sub/Function/Property whose body holds the 1-based line `target`, whether the line is ambiguous): a line-by-line scan with
    its own regular expressions. A line that itself holds a procedure header or an `End Sub` is ambiguous (code may sit on either side of it)."""
    cur: str | None = None
    lines = [re.sub(r'"[^"]*"', '""', x) for x in lines[:target + 3]]         # a header inside a string literal is not a header
    for no, raw in enumerate(lines[:target], 1):
        if raw.lstrip().startswith("'") or raw.lstrip().lower().startswith("rem "):
            continue
        headers = [m for m in _HEADER.finditer(raw) if not _is_javascript(lines, no, m.end())]
        ends = _END.search(raw)
        if no == target:
            return cur, bool(headers or ends)
        for m in headers:
            cur = m.group(2).casefold()
        if ends:
            cur = None
    return cur, False


def audit_attribution(g: Graph, pop: dict[str, list[dict]]) -> dict:
    """The procedure an edge or SQL record starts from is the one that encloses the cited line (or the file's own code, outside any procedure).
    Lines that hold a header or an End statement themselves are counted as ambiguous and left out."""
    bad, n, ambiguous = [], 0, 0
    for stratum, items in pop.items():
        for it in items:
            if not it["line"]:
                continue
            proc, amb = enclosing_procedure(g.lines(it["file"]), it["line"])
            if amb:
                ambiguous += 1
                continue
            n += 1
            frm = it["from"]
            ok = (proc is not None and frm.rsplit(":", 1)[1].split(".")[-1].casefold() == proc) if frm.startswith("vbproc:") else proc is None
            if not ok:
                bad.append({"stratum": stratum, "from": frm, "enclosing": proc, "where": f"{it['file']}:{it['line']}", "text": g.line(it["file"], it["line"]).strip()[:90]})
    return {"checked": n, "ambiguous_lines_skipped": ambiguous, "wrong": bad}


def audit_includes(g: Graph) -> dict:
    bad, n = [], 0
    for e in g.edges:
        if e["rel"] != "INCLUDES":
            continue
        n += 1
        ev = e["evidence"]
        text = g.line(ev["file"], ev["line"])
        tgt = e["to"].split(":", 1)[1].split("/", 1)[1].casefold()
        base = posixpath.dirname(ev["file"].split("/", 1)[1]).casefold()
        ok = False
        for m in re.finditer(r"#\s*include\s+(file|virtual)\s*=\s*[\"']?([^\"'>\s]+)", text, re.I):
            path = m.group(2).replace("\\", "/").casefold()
            if m.group(1).casefold() == "file":
                ok = ok or posixpath.normpath(posixpath.join(base, path)) == tgt
            else:
                ok = ok or tgt == path.lstrip("/") or tgt.endswith("/" + path.lstrip("/"))
        if not ok:
            bad.append({"edge": f"{e['from']} -> {e['to']}", "where": f"{ev['file']}:{ev['line']}", "text": text.strip()[:100]})
    return {"edges": n, "wrong": bad}


def audit_createobject(g: Graph) -> dict:
    bad, n = [], 0
    for e in g.edges:
        if e["rel"] != "INSTANTIATES" or not e["to"].startswith("com:"):
            continue
        n += 1
        ev = e["evidence"]
        text = g.line(ev["file"], ev["line"]).casefold()
        pid = g.nodes[e["to"]]["props"]["name"].casefold()
        ok = (re.search(r"createobject\s*\(\s*\"" + re.escape(pid) + r"\"", text.replace('""', '"')) is not None
              or re.search(r"progid\s*=\s*[\"']?" + re.escape(pid), text) is not None
              or re.search(r"createobject\s*\(\s*\"[^\"]*\"\s*(?:&\s*\"[^\"]*\"\s*)+\)", text) is not None
              or pid in text.replace(" ", ""))
        if not ok:
            bad.append({"edge": f"{e['from']} -> {e['to']}", "where": f"{ev['file']}:{ev['line']}", "text": text.strip()[:100]})
    return {"edges": n, "wrong": bad}


def audit_page_references(g: Graph) -> dict:
    bad, n = [], 0
    for e in g.edges:
        sn = (e.get("evidence") or {}).get("snippet", "")
        if e["rel"] not in ("CALLS", "IMPORTS") or not re.match(r"(Response\.|Server\.|form action|script src)", sn):
            continue
        n += 1
        ev = e["evidence"]
        text = g.line(ev["file"], ev["line"]).casefold().replace("\\", "/")
        base = posixpath.basename(e["to"].split(":", 1)[1]).casefold()
        if base not in text:
            bad.append({"edge": f"{e['from']} -> {e['to']}", "where": f"{ev['file']}:{ev['line']}", "text": text.strip()[:100]})
    return {"edges": n, "wrong": bad}


def audit_exposes(g: Graph) -> dict:
    """Every EXPOSES edge: the class file says VB_Creatable and VB_Exposed are True, the project is an ActiveX DLL/EXE, the ProgID is Name.Class."""
    bad, n = [], 0
    for e in g.edges:
        if e["rel"] != "EXPOSES":
            continue
        n += 1
        node = g.nodes[e["from"]]
        proj = g.root / e["from"].split(":", 1)[1].split("/", 1)[1].rsplit(":", 1)[0]
        ptext = read_text(proj)
        pname = re.search(r'^Name="?([^"\n]*)"?', ptext, re.M).group(1)
        ptype = re.search(r"^Type=(\w+)", ptext, re.M).group(1)
        cls_file = g.root / node["file"].split("/", 1)[1]
        ctext = read_text(cls_file)
        ok = (re.search(r"Attribute VB_Creatable\s*=\s*True", ctext) and re.search(r"Attribute VB_Exposed\s*=\s*True", ctext) and ptype in ("OleDll", "OleExe")
              and node["props"]["progid"] == f"{pname}.{node['props']['name']}" and e["to"] == f"com:{node['props']['progid'].casefold()}")
        if not ok:
            bad.append({"edge": f"{e['from']} -> {e['to']}"})
    return {"edges": n, "wrong": bad}


# ---- independent recall

def recall_qs(g: Graph) -> dict:
    out: dict = {}
    files = sorted(g.root.rglob("*.asp"))
    text = {f: read_text(f) for f in files}
    rel = lambda f: g.key + "/" + f.relative_to(g.root).as_posix()
    # includes
    n_inc = sum(len(re.findall(r"<!--\s*#\s*include\s+(?:file|virtual)\s*=", t, re.I)) for t in text.values())
    out["include_directives"] = {"independent": n_inc, "adapter": g.stats["include_directives"]}
    # CreateObject literals outside comments
    rx = re.compile(r"""createobject\s*\(\s*"([^"]+)"\s*\)""", re.I)
    sites = {(rel(f), ln, m.group(1).casefold()) for f, t in text.items() for ln, line in enumerate(t.split("\n"), 1)
             if not line.lstrip().startswith("'") for m in rx.finditer(line)}
    have = {(r["file"], r.get("line"), r["text"].casefold()) for r in g.unres if r["kind"] == "com_instantiate"}
    out["createobject_literals"] = {"independent": len(sites), "found": len(sites & have), "missed": sorted(sites - have)[:10]}
    # `New cls_x` where cls_x is a class the pages define: one INSTANTIATES edge exists per (procedure, class), so sites are compared by that
    classes = {n["props"]["name"].casefold() for n in g.nodes.values() if n["label"] == "VbsClass"}
    newrx = re.compile(r"\bnew\s+(\w+)", re.I)
    new_sites = set()
    for f, t in text.items():
        lines = t.split("\n")
        for ln, line in enumerate(lines, 1):
            if line.lstrip().startswith("'"):
                continue
            code = re.sub(r'"[^"]*"', '""', line)                      # not inside a string
            for m in newrx.finditer(code):
                if m.group(1).casefold() in classes:
                    proc, amb = enclosing_procedure(lines, ln)
                    new_sites.add((rel(f), None if amb else proc, m.group(1).casefold()))
    have_new = {(e["evidence"]["file"], (e["from"].rsplit(":", 1)[1].split(".")[-1].casefold() if e["from"].startswith("vbproc:") else None), e["to"].rsplit(":", 1)[1].casefold())
                for e in g.edges if e["rel"] == "INSTANTIATES" and e["to"].startswith("vbs:")}
    have_new_files = {(f, c) for f, _p, c in have_new}
    exact = {s for s in new_sites if s in have_new}
    loose = {s for s in new_sites if (s[0], s[2]) in have_new_files}
    out["new_of_defined_classes"] = {"independent": len(new_sites), "found": len(exact), "found_by_file_and_class": len(loose), "missed": sorted(new_sites - loose, key=str)[:10]}
    # procedure headers: every Sub/Function/Property name, per file, outside client-side JavaScript
    header = re.compile(r"(?:^|<%|%>|:)[ \t]*(?:(?:public|private|friend)\s+)?(?:default\s+)?(?:function|sub|property\s+(?:get|let|set))\s+\[?(\w+)", re.I | re.M)
    want, got = set(), {(n["file"], n["props"]["name"].casefold()) for n in g.nodes.values() if n["label"] == "VbProcedure"}
    for f, t in text.items():
        lines = [re.sub(r'"[^"]*"', '""', x) for x in t.split("\n")]
        blanked = "\n".join(lines)
        for m in header.finditer(blanked):
            no = blanked.count("\n", 0, m.end()) + 1
            if _is_javascript(lines, no, m.end() - (blanked.rfind("\n", 0, m.end()) + 1)):
                continue
            want.add((rel(f), m.group(1).casefold()))
    out["procedure_headers"] = {"independent": len(want), "found": len(want & got), "missed": sorted(want - got)[:10]}
    # direct SQL calls: `x.execute("select ...` / `x.open "select ...` with the statement in the literal
    sink = re.compile(r"""\.(?:execute|open)\s*\(?\s*"\s*(?:select|insert|update|delete|exec)\b""", re.I)
    dyn = re.compile(r"""\b(?:from|join|into|update|table)\s*\[?"\s*&""", re.I)
    direct, dynamic = set(), set()
    for f, t in text.items():
        for ln, line in enumerate(t.split("\n"), 1):
            if not line.lstrip().startswith("'") and sink.search(line):
                (dynamic if dyn.search(line) else direct).add((rel(f), ln))
    have_sql = {(r["file"], r.get("line")) for r in g.unres if r["kind"].startswith("sql_")}
    out["direct_sql_calls"] = {"independent": len(direct) + len(dynamic), "found": len((direct | dynamic) & have_sql), "table_name_built_at_run_time": len(dynamic),
                               "missed": sorted(direct - have_sql)[:10]}
    # Response.Redirect / Server.Transfer with a literal target: one CALLS edge exists per (page, target), so compare pairs
    redir = re.compile(r"""(?:response\.redirect|server\.transfer|server\.execute)\s*\(?\s*"([^"?#]+)""", re.I)
    on_disk = {p.relative_to(g.root).as_posix().casefold(): p.relative_to(g.root).as_posix() for p in g.root.rglob("*") if p.is_file()}
    linked = {(e["from"], e["to"]) for e in g.edges if e["rel"] == "CALLS" and e["to"].startswith(("asp:", "aspinc:", "file:"))}
    pairs: dict[tuple, bool] = {}
    for f, t in text.items():
        src = f.relative_to(g.root).as_posix()
        for line in t.split("\n"):
            m = None if line.lstrip().startswith("'") else redir.search(line)
            if m:
                target = on_disk.get(posixpath.normpath(posixpath.join(posixpath.dirname(src), m.group(1).replace("\\", "/"))).casefold())
                pairs.setdefault((src, target), False)
    for (src, target) in pairs:
        if target:
            pairs[(src, target)] = any(a.split(":", 1)[1] == g.key + "/" + src and b.split(":", 1)[1] == g.key + "/" + target for a, b in
                                       {(x.replace("vbproc:", "asp:"), y) for x, y in linked} | linked) or any(
                b.split(":", 1)[1] == g.key + "/" + target and a.split(":", 1)[1].split(":")[0] == g.key + "/" + src for a, b in linked)
    exists = [k for k in pairs if k[1]]
    out["literal_redirects"] = {"page_target_pairs": len(pairs), "target_in_corpus": len(exists), "linked": sum(1 for k in exists if pairs[k]),
                                "target_not_in_corpus": len(pairs) - len(exists)}
    return out


def recall_vb(g: Graph) -> dict:
    out: dict = {}
    projects = {}
    for p in sorted(g.root.rglob("*.vbp")):
        t = read_text(p)
        name = re.search(r'^Name="?([^"\n]*)"?', t, re.M)
        typ = re.search(r"^Type=(\w+)", t, re.M)
        projects[p] = (name.group(1) if name else None, typ.group(1) if typ else None, re.findall(r"^(Class|Module)=([^;\n]+);\s*(.+)$", t, re.M))
    cls = mod = creatable = 0
    for p, (pname, ptype, members) in projects.items():
        low = {q.name.lower(): q for q in p.parent.rglob("*") if q.is_file()}
        for kind, _n, rel in members:
            f = p.parent / rel.strip().replace("\\", "/")
            f = f if f.is_file() else low.get(f.name.lower())
            if f is None:
                continue
            if kind == "Class":
                cls += 1
                t = read_text(f)
                if (re.search(r"Attribute VB_Exposed\s*=\s*True", t) and re.search(r"Attribute VB_Creatable\s*=\s*True", t) and ptype in ("OleDll", "OleExe")):
                    creatable += 1
            else:
                mod += 1
    out["project_members"] = {"independent_classes": cls, "independent_modules": mod, "adapter_classes": g.stats["vb6_classes"],
                              "adapter_modules": g.stats["vb6_modules"], "files_in_no_project": g.stats.get("vb6_files_without_project", 0)}
    out["creatable_progids"] = {"independent": creatable, "adapter": g.stats["vb6_progids_exposed"]}
    # procedure headers per class/module file
    header = re.compile(r"^[ \t]*(?:(?:public|private|friend|static)\s+)*(?:function|sub|property\s+(?:get|let|set))\s+\[?(\w+)", re.I | re.M)
    want = set()
    for f in sorted(g.root.rglob("*.cls")) + sorted(g.root.rglob("*.bas")):
        for m in header.finditer(read_text(f)):
            want.add((f.relative_to(g.root).as_posix(), m.group(1).casefold()))
    got = {(n["file"].split("/", 1)[1], n["props"]["name"].casefold()) for n in g.nodes.values() if n["label"] == "VbProcedure"}
    out["procedure_headers"] = {"independent": len(want), "found": len(want & got), "missed": sorted(want - got)[:10]}
    return out


# ---- sample scoring

def score_sample(gold: dict, graphs: dict[str, Graph]) -> dict:
    pops = {k: {(i["corpus"] if "corpus" in i else k, i["stratum"], i["rel"], i["from"], i["to"], i["file"], i["line"]): i for items in population(g).values() for i in items}
            for k, g in graphs.items()}
    have = {}
    for k, p in pops.items():
        for key, i in p.items():
            have[(k, *key[1:])] = i
    per: dict[str, Counter] = defaultdict(Counter)
    missing, fps, unlabelled = [], [], []
    for it in gold["items"]:
        key = item_key(it)
        got = have.get(key)
        if got is None or got["confidence"] < KEEP_CONFIDENCE:
            missing.append(key)
            continue
        if it["label"] not in ("TP", "FP"):
            unlabelled.append(key)
            continue
        per[(it["corpus"], it["stratum"])][it["label"]] += 1
        if it["label"] == "FP":
            fps.append({"item": key, "note": it.get("note", "")})
    tp = sum(c["TP"] for c in per.values())
    n = sum(sum(c.values()) for c in per.values())
    by = {f"{k[0]}/{k[1]}": {"tp": c["TP"], "n": sum(c.values()), "ci95": wilson(c["TP"], sum(c.values()))} for k, c in sorted(per.items())}
    return {"n": n, "tp": tp, "ci95": wilson(tp, n) if n else (0, 0), "by_stratum": by, "false_positives": fps, "missing": missing, "unlabelled": unlabelled}


# ---- chain lab (synthetic)

STYLES_ASP = ["server_createobject", "createobject_call", "with_block", "versioned_progid", "missing_member", "late_bound", "other_page_shadow"]
STYLES_SQL = ["exec_literal", "variable_appended", "command_sp", "open_multiline", "helper_private", "dynamic_name", "bracketed_names"]


def chain_lab_files(n: int, seed: int) -> tuple[dict[str, str], list[dict]]:
    """n synthetic chains. Returns (files, expectations): for every chain, whether the page -> class -> SQL object chain must resolve."""
    rng = random.Random(seed)
    files: dict[str, str] = {}
    expect: list[dict] = []
    schema = []
    for i in range(n):
        asp, sqls = STYLES_ASP[i % len(STYLES_ASP)], STYLES_SQL[rng.randrange(len(STYLES_SQL))]
        lib, cls = f"Lab{i % 5}", f"Svc{i}"
        table, proc = f"T{i}", f"usp_P{i}"
        schema.append(f"CREATE TABLE dbo.{table} (Id int PRIMARY KEY);\nGO\nCREATE PROCEDURE dbo.{proc} @id int AS UPDATE dbo.{table} SET Id = @id;\nGO\n")
        # the VB6 side
        if sqls == "exec_literal":
            body, kind, target = f'    m_cn.Execute "UPDATE dbo.{table} SET Id = " & id', "WRITES", f"sqltable:_.dbo.{table.lower()}"
        elif sqls == "variable_appended":
            body = f'    Dim s As String\n    s = "SELECT Id FROM dbo.{table} "\n    s = s & " WHERE Id = " & id\n    Set rs = m_cn.Execute(s)'
            kind, target = "READS", f"sqltable:_.dbo.{table.lower()}"
        elif sqls == "command_sp":
            body = f'    With cmd\n        .CommandType = adCmdStoredProc\n        .CommandText = "dbo.{proc}"\n        .Execute\n    End With'
            kind, target = "EXECUTES", f"sqlproc:_.dbo.{proc.lower()}"
        elif sqls == "open_multiline":
            body = f'    rs.Open "SELECT Id " & vbCrLf & _\n            "  FROM dbo.{table}", m_cn'
            kind, target = "READS", f"sqltable:_.dbo.{table.lower()}"
        elif sqls == "helper_private":
            body, kind, target = f"    Helper id", "WRITES", f"sqltable:_.dbo.{table.lower()}"
        elif sqls == "dynamic_name":
            body, kind, target = f'    m_cn.Execute "DELETE FROM " & tbl & " WHERE Id = " & id', None, None
        else:
            body = f'    m_cn.Execute "DELETE FROM [dbo].[{table}] WHERE [Id] = " & id'
            kind, target = "WRITES", f"sqltable:_.dbo.{table.lower()}"
        helper = (f'\nPrivate Sub Helper(ByVal id As Long)\n    m_cn.Execute "DELETE FROM dbo.{table} WHERE Id = " & id\nEnd Sub\n'
                  if sqls == "helper_private" else "")
        files[f"vb/{lib}.vbp"] = files.get(f"vb/{lib}.vbp", f'Type=OleDll\nName="{lib}"\n') + f"Class={cls}; {cls}.cls\n"
        files[f"vb/{cls}.cls"] = (f'VERSION 1.0 CLASS\nBEGIN\n  MultiUse = -1\nEND\nAttribute VB_Name = "{cls}"\nAttribute VB_Creatable = True\nAttribute VB_Exposed = True\n'
                                  f"Private m_cn As ADODB.Connection\nPrivate cmd As ADODB.Command\n\nPublic Sub Run(ByVal id As Long)\n{body}\nEnd Sub\n{helper}")
        # the ASP side
        pid = f"{lib}.{cls}" + (".1" if asp == "versioned_progid" else "")
        calls = {"server_createobject": f'Set o = Server.CreateObject("{pid}")\no.Run 1', "createobject_call": f'Dim o\nSet o = CreateObject("{pid}")\nCall o.Run(1)',
                 "with_block": f'With Server.CreateObject("{pid}")\n  .Run 1\nEnd With', "versioned_progid": f'Set o = Server.CreateObject("{pid}")\no.Run 1',
                 "missing_member": f'Set o = Server.CreateObject("{pid}")\no.Nothing 1', "late_bound": f'prog = "{lib}." & "{cls}"\nSet o = Server.CreateObject(prog)\no.Run 1',
                 "other_page_shadow": f'Set o = Server.CreateObject("{pid}")\nSet o = Server.CreateObject("Other.Thing")\no.Run 1'}[asp]
        files[f"web/page{i}.asp"] = f"<%@ Language=VBScript %>\n<%\n{calls}\n%>\n"
        resolves_class = asp not in ("late_bound",)
        resolves_method = asp in ("server_createobject", "createobject_call", "with_block", "versioned_progid")
        expect.append({"i": i, "page": f"asp:lab/web/page{i}.asp", "class": f"vb6:lab/vb/{lib}.vbp:{cls}", "method": f"vbproc:lab/vb/{lib}.vbp:{cls}.Run",
                       "asp_style": asp, "sql_style": sqls, "resolves_class": resolves_class, "resolves_method": resolves_method,
                       "sql": [kind, target] if target else None, "chain": bool(resolves_method and target)})
    files["db/schema.sql"] = "".join(schema)
    return files, expect


def run_chain_lab(tmp: Path, n: int = 42) -> dict:
    from legacy_graph import config, loader, orchestrator
    import vbasp_repo
    files, expect = chain_lab_files(n, SEED)
    repo = vbasp_repo.write_repo(tmp / "src" / "lab", files)
    cfgp = tmp / "config.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out"), "keep_intermediate": True}, "repositories": [{"name": "lab", "path": str(repo)}],
                                "adapters": [{"builtin": "project-build"}, {"builtin": "tsql"}, {"builtin": "vb6-asp"}]}), encoding="utf-8")
    res = orchestrator.run_build(config.load_config(cfgp))
    con = loader.open_readonly(res.layout.db)
    try:
        evidence = {(r[0], r[1], r[2]): (r[3], r[4], r[5]) for r in con.execute("SELECT rel, src_key, dst_key, file, line, confidence FROM v_edges_named")}
        edges = set(evidence)
        unresolved = Counter(r[0] for r in con.execute("SELECT kind FROM unresolved"))
    finally:
        con.close()
    outcome = {"chains": len(expect), "expected_to_resolve": 0, "resolved": 0, "wrong": [], "refused_as_documented": 0, "refused_but_should_resolve": []}
    for x in expect:
        got_class = ("INSTANTIATES", x["page"], x["class"]) in edges
        got_method = ("CALLS", x["page"], x["method"]) in edges
        class_only = ("CALLS", x["page"], x["class"]) in edges
        if x["resolves_class"] != got_class:
            (outcome["wrong"] if got_class else outcome["refused_but_should_resolve"]).append(f"{x['i']}:{x['asp_style']}:class")
        if x["resolves_method"] and not got_method:
            outcome["refused_but_should_resolve"].append(f"{x['i']}:{x['asp_style']}:method")
        if got_method and not x["resolves_method"]:
            outcome["wrong"].append(f"{x['i']}:{x['asp_style']}:method")
        if x["asp_style"] == "missing_member" and not class_only:
            outcome["refused_but_should_resolve"].append(f"{x['i']}:{x['asp_style']}:class_fallback")
        sql_ok = True
        if x["sql"]:
            sql_ok = (x["sql"][0], x["method"], x["sql"][1]) in edges or (x["sql"][0], x["method"].replace(".Run", ".Helper"), x["sql"][1]) in edges
        else:
            sql_ok = not any(r == x["method"] and rel in ("READS", "WRITES", "EXECUTES") for rel, r, _t in edges)
        if not sql_ok:
            outcome["wrong" if not x["sql"] else "refused_but_should_resolve"].append(f"{x['i']}:{x['sql_style']}:sql")
        if x["chain"]:
            outcome["expected_to_resolve"] += 1
            if got_method and sql_ok:
                outcome["resolved"] += 1
        else:
            outcome["refused_as_documented"] += 1
    outcome["_expect"], outcome["_evidence"] = expect, evidence
    outcome["unresolved_kinds"] = dict(sorted(unresolved.items()))
    outcome["rejected"] = len(res.assembled.rejections)
    del res
    return outcome


def lab_chains(lab: dict, n: int = 12) -> list[dict]:
    """Seeded sample of the synthetic chains that resolved: page -> ProgID -> class -> procedure -> SQL object, hop by hop with evidence."""
    ev, expect = lab["_evidence"], lab["_expect"]
    pool = [x for x in expect if x["chain"]]
    out = []
    for x in random.Random(f"{SEED}/lab").sample(pool, min(n, len(pool))):
        hops = [("INSTANTIATES", x["page"], x["class"]), ("CALLS", x["page"], x["method"]), (x["sql"][0], x["method"], x["sql"][1])]
        if x["sql_style"] == "helper_private":
            helper = x["method"].replace(".Run", ".Helper")
            hops = hops[:2] + [("CALLS", x["method"], helper), (x["sql"][0], helper, x["sql"][1])]
        out.append({"source": "synthetic chain lab (generated, not corpus evidence)", "asp_style": x["asp_style"], "sql_style": x["sql_style"],
                    "hops": [{"rel": r, "from": a, "to": b, "file": ev[(r, a, b)][0], "line": ev[(r, a, b)][1]} for r, a, b in hops if (r, a, b) in ev]})
    return out


def qs_chains(g: Graph, n: int = 10) -> list[dict]:
    """Real chains in QuickerSite: a page calls the ADO wrapper class `cls_Database.Execute` with an SQL string on line L (the SQL record of that
    line), the wrapper gets its connection from `getConn`, which creates the system COM component ADODB.Connection."""
    execute = next(i for i in g.nodes if i.endswith("database.asp:cls_Database.Execute"))
    getconn = next(i for i in g.nodes if i.endswith("database.asp:cls_Database.getConn"))
    edge = {(e["rel"], e["from"], e["to"]): e for e in g.edges}
    hop2, hop3 = edge[("CALLS", execute, getconn)], edge[("INSTANTIATES", getconn, "com:adodb.connection")]
    sql_at = {(r["from"], r["line"]): r for r in g.unres if r["kind"].startswith("sql_")}
    pool = []
    for e in g.edges:
        if e["rel"] == "CALLS" and e["to"] == execute and e["from"].startswith(("asp:", "aspinc:")):
            r = sql_at.get((e["from"], e["evidence"]["line"]))
            if r:
                pool.append((e, r))
    pool.sort(key=lambda t: (t[0]["from"], t[0]["evidence"]["line"]))
    out = []
    for e, r in random.Random(f"{SEED}/qs-chains").sample(pool, min(n, len(pool))):
        hops = [{"rel": "CALLS", "from": e["from"], "to": execute, "file": e["evidence"]["file"], "line": e["evidence"]["line"]},
                {"rel": "CALLS", "from": execute, "to": getconn, "file": hop2["evidence"]["file"], "line": hop2["evidence"]["line"]},
                {"rel": "INSTANTIATES", "from": getconn, "to": "com:adodb.connection", "file": hop3["evidence"]["file"], "line": hop3["evidence"]["line"]},
                {"rel": r["kind"], "from": e["from"], "to": r["text"], "file": r["file"], "line": r["line"]}]
        out.append({"source": "QuickerSite (real code; the COM component is the system ADODB.Connection, the class is a VBScript class)", "hops": hops})
    return out


def score_chains(gold: dict, graphs: dict[str, Graph], lab: dict) -> dict:
    """Every hop of every labelled chain is still in the rebuilt graphs (with the same evidence line); labels are the adjudicator's."""
    have_qs: dict[tuple, set] = defaultdict(set)                    # a unit can name the same table on several lines
    for e in graphs["qs"].edges:
        if e.get("evidence"):
            have_qs[(e["rel"], e["from"], e["to"])].add(e["evidence"]["line"])
    for r in graphs["qs"].unres:
        if r["kind"].startswith("sql_"):
            have_qs[(r["kind"], r["from"], r["text"])].add(r["line"])
    ev = lab["_evidence"]
    broken, tp = [], 0
    for c in gold.get("chains", []):
        lab_chain = c["source"].startswith("synthetic")
        for h in c["hops"]:
            key = (h["rel"], h["from"], h["to"])
            lines = {ev[key][1]} if lab_chain and key in ev else have_qs.get(key, set())
            if h["line"] not in lines:
                broken.append(key)
        tp += c.get("label") == "TP"
    return {"chains": len(gold.get("chains", [])), "tp": tp, "broken_hops": broken,
            "synthetic": sum(1 for c in gold.get("chains", []) if c["source"].startswith("synthetic"))}


def member_call_recall(g: Graph, patterns: tuple[str, ...]) -> dict:
    """A LOWER BOUND for the recall of calls through typed receivers. Take the member names that exactly one class defines (and no global procedure
    has, longer than 3 letters); every `.name` in the source outside comments and strings is then probably a use of that class's member. Count
    (file, procedure, name) sites and how many have a CALLS edge from that procedure to a member of that name. The bound is low because the same
    names also occur on objects the graph cannot type (`rs.close`, `x.count`, `Response.Redirect`), on the result of another call (`a.b.c`), and
    in the global-namespace idioms the reader does not follow."""
    owners: dict[str, set] = defaultdict(set)
    global_names = set()
    for n in g.nodes.values():
        if n["label"] != "VbProcedure":
            continue
        name = n["props"]["name"].casefold()
        if n["props"].get("class"):
            owners[name].add(g.nodes[n["props"]["owner"]]["file"] + ":" + g.nodes[n["props"]["owner"]]["props"]["name"])
        else:
            global_names.add(name)
    unique = {name for name, o in owners.items() if name not in global_names and len(o) == 1 and len(name) > 3}
    have: dict[tuple, set] = defaultdict(set)
    for e in g.edges:
        if e["rel"] == "CALLS" and e["to"].startswith("vbproc:") and e.get("evidence"):
            unit = e["from"].rsplit(":", 1)[1].split(".")[-1].casefold() if e["from"].startswith("vbproc:") else None
            have[(e["evidence"]["file"], unit)].add(e["to"].rsplit(".", 1)[-1].casefold())
    total = found = 0
    for f in [p for pat in patterns for p in sorted(g.root.rglob(pat))]:
        rel = g.key + "/" + f.relative_to(g.root).as_posix()
        lines = read_text(f).split("\n")
        seen = set()
        for ln, raw in enumerate(lines, 1):
            if raw.lstrip().startswith("'"):
                continue
            for m in re.finditer(r"\.\s*(\w+)", re.sub(r'"[^"]*"', '""', raw)):
                name = m.group(1).casefold()
                if name not in unique:
                    continue
                proc, amb = enclosing_procedure(lines, ln)
                if amb or (rel, proc, name) in seen:
                    continue
                seen.add((rel, proc, name))
                total += 1
                found += name in have.get((rel, proc), set())
    return {"member_names_unique_to_one_class": len(unique), "sites": total, "found": found, "ratio": round(found / max(1, total), 3)}


def run() -> dict:
    import fetch
    out: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        graphs = {k: Graph(k, fetch.fetch_technology(tech).path, tmp / k) for k, tech in CORPORA.items()}
        gold = load_gold() if GOLD.exists() else {"items": []}
        pops = {k: population(g) for k, g in graphs.items()}
        out["population"] = {k: {s: len(v) for s, v in p.items()} for k, p in pops.items()}
        out["audits"] = {
            "qs": {"attribution": audit_attribution(graphs["qs"], pops["qs"]), "includes": audit_includes(graphs["qs"]), "createobject": audit_createobject(graphs["qs"]),
                   "page_references": audit_page_references(graphs["qs"])},
            "vb": {"attribution": audit_attribution(graphs["vb"], pops["vb"]), "exposes": audit_exposes(graphs["vb"])}}
        out["recall"] = {"qs": recall_qs(graphs["qs"]), "vb": recall_vb(graphs["vb"])}
        out["recall"]["qs"]["member_calls_lower_bound"] = member_call_recall(graphs["qs"], ("*.asp",))
        out["recall"]["vb"]["member_calls_lower_bound"] = member_call_recall(graphs["vb"], ("*.cls", "*.bas"))
        out["sample"] = score_sample(gold, graphs)
        with tempfile.TemporaryDirectory() as t2:
            lab = run_chain_lab(Path(t2))
        out["chains"] = score_chains(gold, graphs, lab)
        out["chain_lab"] = {k: v for k, v in lab.items() if not k.startswith("_")}
    return out


def draw_cli() -> None:
    import fetch
    with tempfile.TemporaryDirectory() as tmp:
        graphs = {k: Graph(k, fetch.fetch_technology(tech).path, Path(tmp) / k) for k, tech in CORPORA.items()}
        print(json.dumps(draw(graphs), indent=1))


def show_cli(corpus: str | None = None, first: int = 0, last: int = 10**9) -> None:
    import fetch
    gold = load_gold()
    with tempfile.TemporaryDirectory() as tmp:
        graphs = {k: Graph(k, fetch.fetch_technology(tech).path, Path(tmp) / k) for k, tech in CORPORA.items()}
        for n, it in enumerate(gold["items"]):
            if n < first or n >= last or (corpus and it["corpus"] != corpus):
                continue
            g = graphs[it["corpus"]]
            name = it["to"].rsplit(":", 1)[-1].split(".")[-1].casefold()
            seen = "" if name in g.line(it["file"], it["line"]).casefold() else "   !! name not on the cited line"
            print(f"#{n} [{it['corpus']}/{it['stratum']}] {it['rel']}  {it['from'].split(':', 1)[1]}  ->  {it['to'].split(':', 1)[-1]}  [{it['confidence']}]  ({it['snippet'][:60]}){seen}")
            for ln in range(max(1, it["line"] - 1), it["line"] + 2):
                mark = ">>" if ln == it["line"] else "  "
                print(f"   {mark}{ln}: {g.line(it['file'], ln).strip()[:200]}")
            tgt = g.nodes.get(it["to"])
            if tgt and tgt.get("file") and tgt.get("line"):
                print(f"   def {tgt['file']}:{tgt['line']}: {g.line(tgt['file'], tgt['line']).strip()[:120]}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "draw":
        draw_cli()
    elif len(sys.argv) > 1 and sys.argv[1] == "show":
        a = sys.argv[2:]
        show_cli(None, int(a[0]) if a else 0, int(a[1]) if len(a) > 1 else 10**9)
    else:
        print(json.dumps(run(), indent=1, default=str))
