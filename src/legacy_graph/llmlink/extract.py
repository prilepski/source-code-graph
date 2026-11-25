"""Extraction (design doc 8.2 steps 1 and 2; 8.3 for the narrow intra-solution cases): read a BUILT database, read-only, and produce

  * an interface summary per solution: output assemblies, tables and views, procedures and functions, WSDL operations, COM ProgIDs, iBATIS
    statement ids, ASP pages and includes, configuration keys, public .NET types, plus the links between solutions (project references, shared
    databases) that candidate generation uses as corroboration;
  * the unresolved outbound references per solution, from the `unresolved` table: the kinds the linkers leave (`*_not_found`, `*_ambiguous`,
    `late_bound_createobject`, `unexpanded_include`, ...), each with file, line, a stable id and, ONLY when both `output.include_snippets` and
    `llm.include_snippets` allow it, a bounded redacted source snippet.

A node's solution is the one of the project that holds its file (File -MEMBER_OF_PROJECT-> Project, whose `solution` property comes from the
.sln or .vbg); nodes with none are grouped under "<repo>/(no solution)". Nothing here writes to the database and nothing leaves the machine.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ..query.db import GraphStore
from ..query.redact import redact_text
from .model import INTRA_KINDS, NO_SOLUTION, family_of, ref_id
from .settings import LlmCfg

SUMMARY_CATEGORIES = {
    "tables": ("Table", "View"), "procedures": ("StoredProcedure", "Function"), "services": ("Service", "ServiceOperation"),
    "com_progids": ("Vb6Class",), "ibatis_ids": ("IbatisStatement",), "asp_pages": ("AspPage", "AspInclude"),
    "config_keys": ("ConfigSetting",), "types": ("DotnetType", "JsClass"),
}
ENTRY_PROPS = ("progid", "typename", "fqn", "namespace", "database", "schema", "visibility", "kind")
MAX_OCCURRENCES = 5
LINE_CAP = 240


def sol_key(repo: str | None, solution: str | None) -> str:
    return f"{repo or '?'}/{solution or NO_SOLUTION}"


@dataclass
class Extraction:
    db_hash: str
    solutions: dict[str, dict] = field(default_factory=dict)         # key -> {"repo", "name", "projects", "assemblies", <categories>, "counts"}
    links: dict[str, dict] = field(default_factory=dict)             # "solution_references": {key: [keys]}, "solution_databases": {key: [names]}
    references: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    def summaries_json(self) -> dict:
        return {"schema": "legacy-graph.llm-summaries/1", "db_content_hash": self.db_hash, "solutions": self.solutions, "links": self.links}


def _props(raw: str | None) -> dict:
    try:
        v = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def _snippet(repo_root: Path | None, file: str | None, line: int | None, cfg: LlmCfg) -> str | None:
    """Source lines around the reference, bounded and redacted. None when the file cannot be read safely (outside the repository, binary, missing)."""
    if repo_root is None or not file or "/" not in file or not line:
        return None
    rel = file.split("/", 1)[1]
    try:
        root = repo_root.resolve()
        path = (root / rel).resolve()
        path.relative_to(root)                                  # never read outside the repository
        data = path.read_bytes()[:2_000_000]
    except (OSError, ValueError):
        return None
    if b"\x00" in data[:4096]:
        return None
    lines = data.decode("utf-8", "replace").splitlines()
    lo, hi = max(0, line - 1 - cfg.snippet_context_lines), min(len(lines), line + cfg.snippet_context_lines)
    chunk = "\n".join(l.rstrip()[:LINE_CAP] for l in lines[lo:hi])
    return redact_text(chunk)[:cfg.snippet_max_chars]


def extract(db_path: Path, cfg: LlmCfg, repo_paths: dict[str, Path] | None = None, snippets_allowed: bool = False) -> Extraction:
    """Read the database at `db_path` (opened read-only) and return the summaries and references. `snippets_allowed` is output.include_snippets;
    a snippet is attached only when it and `cfg.include_snippets` are both true."""
    store = GraphStore(db_path)
    with store.raw_connection() as con:
        con.row_factory = sqlite3.Row
        db_hash = (con.execute("SELECT value FROM meta WHERE key='content_hash'").fetchone() or [""])[0]
        nodes = {r["key"]: r for r in con.execute("SELECT * FROM v_nodes ORDER BY key")}
        rel_edges: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for r in con.execute("SELECT src_key, rel, dst_key FROM v_edges_named WHERE rel IN "
                             "('MEMBER_OF_PROJECT','PART_OF_SOLUTION','REFERENCES_PROJECT','REFERENCES_ASSEMBLY','BUILDS','EXPOSES') "
                             "AND evidence_class != 'llm' ORDER BY src_key, rel, dst_key"):
            rel_edges[r["rel"]].append((r["src_key"], r["dst_key"]))
        unresolved = list(con.execute(
            "SELECT n.key AS src, u.ref_text AS text, u.kind AS kind, f.path AS file, u.line AS line, p.name AS producer "
            "FROM unresolved u LEFT JOIN nodes n ON n.id = u.src LEFT JOIN files f ON f.id = u.file_id LEFT JOIN producers p ON p.id = u.producer_id "
            "ORDER BY u.id"))

    # ---- solutions: project -> solution group; node -> solution groups
    project_sol: dict[str, str] = {}
    for key, r in nodes.items():
        if r["label"] == "Project":
            project_sol[key] = sol_key(r["repo"], _props(r["props"]).get("solution"))
    node_projects: dict[str, set[str]] = defaultdict(set)
    for src, dst in rel_edges["MEMBER_OF_PROJECT"]:
        if dst in project_sol:
            node_projects[src].add(dst)
    sol_nodes: dict[str, set[str]] = {}

    def solutions_of(key: str) -> list[str]:
        row = nodes[key]
        if row["label"] == "Project":
            return [project_sol[key]]
        projs = set(node_projects.get(key, ()))
        if row["file"]:
            projs |= node_projects.get(f"file:{row['file']}", set())
        sols = sorted({project_sol[p] for p in projs})
        return sols or [sol_key(row["repo"], None)]
    cache: dict[str, list[str]] = {k: solutions_of(k) for k in nodes}

    out = Extraction(db_hash)
    solutions: dict[str, dict] = {}

    def solution(k: str) -> dict:
        if k not in solutions:
            repo, name = k.split("/", 1)
            solutions[k] = {"repo": repo, "name": name, "projects": [], "assemblies": [], "counts": {}, **{c: [] for c in SUMMARY_CATEGORIES}}
        return solutions[k]

    for key, sol in sorted(project_sol.items()):
        solution(sol)["projects"].append({"id": key, "name": nodes[key]["name"], "file": nodes[key]["file"]})
    builds: dict[str, set[str]] = defaultdict(set)          # assembly -> projects that build it
    for src, dst in rel_edges["BUILDS"]:
        builds[dst].add(src)
    for asm, projs in sorted(builds.items()):
        for p in sorted(projs):
            if p in project_sol and asm in nodes:
                solution(project_sol[p])["assemblies"].append({"id": asm, "name": nodes[asm]["name"], "project": p})
    exposes = defaultdict(set)                              # ComComponent -> classes that expose it
    for src, dst in rel_edges["EXPOSES"]:
        exposes[dst].add(src)

    entries = 0
    cat_of = {label: cat for cat, labels in SUMMARY_CATEGORIES.items() for label in labels}
    for key, r in nodes.items():
        cat = cat_of.get(r["label"])
        if cat is None or (r["origin"] == "vendor" and not cfg.include_vendor):
            continue
        props = _props(r["props"])
        if cat == "types" and props.get("visibility") in ("private", "internal", "protected", "protected internal", "private protected"):
            continue
        if cat == "com_progids" and not (props.get("progid") or props.get("typename")):
            continue
        item = {"id": key, "label": r["label"], "name": r["name"], "file": r["file"], "line": r["line"],
                "props": {k: props[k] for k in ENTRY_PROPS if k in props and isinstance(props[k], (str, int, bool))}}
        for s in cache[key]:
            solution(s)[cat].append(item)
        entries += 1
    # shared databases and references between solutions: the corroboration signals of candidate generation
    sol_dbs: dict[str, set[str]] = defaultdict(set)
    for src, dst in rel_edges["PART_OF_SOLUTION"]:
        if src in nodes and dst in nodes and nodes[src]["label"] == "Database":
            sol_dbs[sol_key(nodes[dst]["repo"], nodes[dst]["name"])].add(nodes[src]["name"].casefold())
    for key, r in nodes.items():
        if r["label"] in ("Table", "View", "StoredProcedure", "Function"):
            parts = key.split(":", 1)[1].split(".")
            if len(parts) >= 3 and parts[0] not in ("_", ""):
                for s in cache[key]:
                    sol_dbs[s].add(parts[0].casefold())
    asm_sol = {a["id"]: s for s, d in solutions.items() for a in d["assemblies"]}
    sol_refs: dict[str, set[str]] = defaultdict(set)
    for rel in ("REFERENCES_PROJECT", "REFERENCES_ASSEMBLY"):
        for src, dst in rel_edges[rel]:
            a, b = project_sol.get(src), project_sol.get(dst) or asm_sol.get(dst)
            if a and b and a != b:
                sol_refs[a].add(b)
    out.links = {"solution_references": {k: sorted(v) for k, v in sorted(sol_refs.items())},
                 "solution_databases": {k: sorted(v) for k, v in sorted(sol_dbs.items())}}

    # ---- references
    stats = Counter()
    merged: dict[str, dict] = {}
    for row in unresolved:
        kind, text, src = row["kind"] or "", (row["text"] or "").strip(), row["src"]
        fam = family_of(kind)
        if fam is None:
            stats[f"skipped_kind:{kind or '?'}"] += 1
            continue
        if src is None or src not in nodes or not text:
            stats["skipped_no_source_or_text"] += 1
            continue
        s = nodes[src]
        if s["origin"] == "vendor" and not cfg.include_vendor:
            stats["skipped_vendor_source"] += 1
            continue
        rid = ref_id(src, kind, text)
        occ = {"file": row["file"], "line": row["line"]}
        if rid in merged:
            if occ not in merged[rid]["occurrences"] and len(merged[rid]["occurrences"]) < MAX_OCCURRENCES:
                merged[rid]["occurrences"].append(occ)
            continue
        sols = cache[src]
        merged[rid] = {"id": rid, "kind": kind, "family": fam.name, "text": text, "from": src, "from_label": s["label"], "from_name": s["name"],
                       "solution": sols[0], "solutions": sols, "repo": s["repo"], "scope": "any" if kind in INTRA_KINDS else "cross",
                       "occurrences": [occ], "producer": row["producer"]}
    refs = sorted(merged.values(), key=lambda r: (r["solution"], r["kind"], r["from"], r["text"], r["id"]))
    snippets_on = bool(snippets_allowed and cfg.include_snippets)
    for r in refs:
        r["occurrences"].sort(key=lambda o: (o["file"] or "", o["line"] or 0))
        r["file"], r["line"] = r["occurrences"][0]["file"], r["occurrences"][0]["line"]
        if snippets_on:
            r["snippet"] = _snippet((repo_paths or {}).get(r["repo"]), r["file"], r["line"], cfg)
        stats[f"kind:{r['kind']}"] += 1
    out.references = refs
    for k, d in solutions.items():
        d["counts"] = {c: len(d[c]) for c in ("projects", "assemblies", *SUMMARY_CATEGORIES)}
    out.solutions = {k: solutions[k] for k in sorted(solutions)}
    out.stats = {"solutions": len(solutions), "interface_entries": entries, "references": len(refs), "snippets_attached": sum(1 for r in refs if r.get("snippet")),
                 "snippets_allowed": snippets_on, **dict(sorted(stats.items()))}
    return out
