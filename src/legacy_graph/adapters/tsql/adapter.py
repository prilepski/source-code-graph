"""The tsql adapter: read every .sql file, resolve names against the objects the repository defines, emit nodes and edges.

    python -I -m legacy_graph.adapters.tsql --repo-name N --repo-path DIR --out DIR [--files-from nodes.jsonl]
        [--cache-dir DIR] [--parser auto|off] [--cap-kb 200] [--workers N] [--ext .sql]

What is emitted (design doc section 6): Table, View, StoredProcedure, Function, Trigger, Column and Database nodes; HAS_COLUMN,
FOREIGN_KEY_TO, CONTAINS, READS, WRITES, EXECUTES, DEPENDS_ON (trigger -> table, system-versioning history table, objects used by
a table definition) and INCLUDES (SQLCMD `:r`) edges. References are table level. A reference whose target is not defined in the
repository is never turned into an edge: it is counted (system objects) or written to unresolved.jsonl, for a later cross-repository
linker. Statistics (parse rate, fallback rate, dynamic SQL, resolution) go to stats.json next to the JSONL files.

The database of a file comes from the SSDT project that lists it (project name), else a `USE` in the script, else `_`.
Objects of different databases never merge, and a name without a database part is looked up in the file's own database.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ... import ids
from ...cache import ContentCache
from ...jsonl import write_jsonl
from ..pathindex import PathIndex
from ..textfile import decode
from . import ENGINE_VERSION, fluff, merge
from .facts import LABELS, FileFacts
from .preprocess import split_script
from .scanner import scan_script
from .sqlproj import SqlProject, read_sql_projects
from .sysobjects import is_system

PRODUCER = f"tsql@{ENGINE_VERSION}"
DEFAULT_CAP_KB = 200
UNKNOWN_DB = "_"


# ---------------------------------------------------------------- per-file analysis (runs in worker processes)
def analyze(task: tuple) -> dict:
    path, abs_path, sha, variables, use_parser, cap_bytes, cache_dir = task
    t0 = time.perf_counter()
    try:
        raw = Path(abs_path).read_bytes()
    except OSError as e:
        return {"path": path, "error": f"cannot read: {e.strerror or e}"}
    cache = ContentCache(Path(cache_dir)) if cache_dir else None
    key = None
    if cache:
        key = ContentCache.key("tsql", ENGINE_VERSION, str(use_parser and fluff.version()), str(cap_bytes),
                               sha or hashlib.sha256(raw).hexdigest(), json.dumps(variables, sort_keys=True))
        if (hit := cache.get(key)) is not None:
            try:
                d = json.loads(zlib.decompress(hit))
                d["path"], d["from_cache"] = path, True
                return d
            except (ValueError, KeyError, TypeError, zlib.error):
                pass                                                  # a damaged entry is recomputed
    text = decode(raw)
    script = split_script(text)
    facts = scan_script(path, text, script, variables)
    facts.size = len(raw)
    merge.apply_parser(facts, script, text, use_parser, cap_bytes)
    facts.seconds = time.perf_counter() - t0
    d = facts.to_dict()
    if cache and key:
        cache.put(key, zlib.compress(json.dumps({**d, "path": "", "seconds": 0.0}, separators=(",", ":")).encode("utf-8"), 3))
    return d


# ---------------------------------------------------------------- resolution
@dataclass
class Entry:
    kind: str                       # table | view | proc | func | trigger | other
    node_id: str | None
    db: str
    schema: str
    name: str
    file: str
    line: int
    other: str | None = None
    columns: set[str] = field(default_factory=set)
    synonym_for: tuple | None = None


def _fold(s: str) -> str:
    return s.casefold()


def norm_parts(parts: tuple[str, ...], ctx_db: str) -> tuple[str, str, str, str | None]:
    """(status, db, schema, name) from 1..4 name parts; status is "ok", "linked_server" or "empty"."""
    ps = list(parts)
    if not ps or not ps[-1]:
        return "empty", "", "", ""
    if len(ps) >= 4:
        return "linked_server", "", "", ps[-1]
    name = ps[-1]
    schema = ps[-2] if len(ps) >= 2 and ps[-2] else "dbo"
    db = ps[-3] if len(ps) == 3 and ps[-3] else ctx_db
    return "ok", _fold(db), _fold(schema), name


class Index:
    def __init__(self):
        self.defs: dict[tuple[str, str, str], Entry] = {}
        self.by_name: dict[tuple[str, str], list[Entry]] = {}
        self.by_schema_name: dict[tuple[str, str], list[Entry]] = {}
        self.dbs: set[str] = set()
        self.duplicates: list[tuple[Entry, str, int]] = []

    def add(self, e: Entry) -> bool:
        key = (e.db, _fold(e.schema), _fold(e.name))
        if key in self.defs:
            self.duplicates.append((self.defs[key], e.file, e.line))
            return False
        self.defs[key] = e
        self.by_name.setdefault((e.db, _fold(e.name)), []).append(e)
        self.by_schema_name.setdefault((_fold(e.schema), _fold(e.name)), []).append(e)
        self.dbs.add(e.db)
        return True

    def resolve(self, parts: tuple[str, ...], ctx_db: str, depth: int = 0, from_use: bool = False) -> tuple[str, Entry | None]:
        """status: node | other | system | external | linked_server | missing | empty.
        `from_use`: the context database came from a `USE` statement, so objects of scripts that name no database at all (the
        unknown database `_`) may belong to it: they are tried when nothing is found in the named database."""
        status, db, schema, name = norm_parts(parts, ctx_db)
        if status != "ok":
            return status, None
        explicit_db = len(parts) == 3 and bool(parts[0])
        e = self.defs.get((db, schema, _fold(name)))
        if e is None and len(parts) == 1:                              # one part: the only schema that has this name in the database
            cands = self.by_name.get((db, _fold(name)), [])
            if len(cands) == 1:
                e = cands[0]
        if e is None and from_use and not explicit_db and ctx_db != UNKNOWN_DB:
            e = self.defs.get((UNKNOWN_DB, schema, _fold(name)))
        if e is None and ctx_db == UNKNOWN_DB and not explicit_db:     # a loose script: unique match anywhere in the repository
            cands = self.by_schema_name.get((schema, _fold(name)), [])
            if len(cands) == 1:
                e = cands[0]
        if e is not None:
            if e.kind == "other":
                if e.other == "synonym" and e.synonym_for and depth < 3:
                    return self.resolve(e.synonym_for, e.db, depth + 1)
                return "other", e
            return "node", e
        if is_system(parts):
            return "system", None
        if explicit_db and db not in self.dbs:
            return "external", None
        return "missing", None


# ---------------------------------------------------------------- emission
class Emitter:
    def __init__(self, repo: str, origins: dict[str, str]):
        self.repo, self.origins = repo, origins
        self.nodes: dict[str, dict] = {}
        self.edges: dict[tuple, dict] = {}
        self.unresolved: dict[tuple, dict] = {}
        self.errors: list[dict] = []

    def q(self, path: str) -> str:
        return f"{self.repo}/{path}"

    def node(self, nid: str, label: str, name: str, props: dict, path: str | None = None, line: int | None = None) -> None:
        if nid in self.nodes:
            return
        rec = {"type": "node", "id": nid, "label": label, "props": {"name": name, **props}, "producer": PRODUCER}
        if path:
            rec["file"] = self.q(path)
            origin = self.origins.get(path)
            if origin and origin != "first-party":
                rec["origin"] = origin
        if line:
            rec["line"] = line
        self.nodes[nid] = rec

    def edge(self, rel: str, src: str, dst: str, cls: str, conf: float, path: str, line: int | None, snippet: str = "") -> None:
        key = (src, rel, dst)
        old = self.edges.get(key)
        if old is not None and (old["confidence"], old["evidence_class"] == "parser") >= (conf, cls == "parser"):
            return
        ev = {"file": self.q(path)}
        if line:
            ev["line"] = line
        if snippet:
            ev["snippet"] = snippet
        self.edges[key] = {"type": "edge", "rel": rel, "from": src, "to": dst, "evidence": ev, "evidence_class": cls,
                           "confidence": round(conf, 3), "producer": PRODUCER}

    def unres(self, src: str, text: str, kind: str, path: str, line: int | None) -> None:
        key = (src, text.casefold(), kind)
        if key not in self.unresolved:
            rec = {"from": src, "text": text, "kind": kind, "file": self.q(path), "producer": PRODUCER}
            if line:
                rec["line"] = line
            self.unresolved[key] = rec

    def error(self, path: str, message: str, line: int | None = None) -> None:
        rec = {"producer": PRODUCER, "file": self.q(path), "message": message}
        if line:
            rec["line"] = line
        self.errors.append(rec)


def sql_key(kind: str, db: str, schema: str, name: str) -> str:
    return ids.sql_id(kind, f"[{schema}].[{name}]", db)


def build(repo: str, facts: dict[str, FileFacts], file_db: dict[str, str], origins: dict[str, str], index: PathIndex,
          file_vars: dict[str, dict[str, str]], stats: dict, members: set[str] | None = None) -> Emitter:
    em = Emitter(repo, origins)
    ix = Index()
    def_entries: dict[tuple[str, int], Entry | None] = {}

    # pass 1: every definition; files an SSDT project lists win over unlisted ones, then path order
    members = members or set()
    for path in sorted(facts, key=lambda p: (p not in members, p)):
        f = facts[path]
        for di, d in enumerate(f.definitions):
            db = _fold(d.use_db or file_db.get(path) or UNKNOWN_DB)
            if len(d.parts) == 3 and d.parts[0]:
                db = _fold(d.parts[0])
            schema = d.parts[-2] if len(d.parts) >= 2 and d.parts[-2] else "dbo"
            name = d.parts[-1]
            if not name:
                def_entries[(path, di)] = None
                continue
            if d.kind == "other" and d.other != "synonym":
                stats["other_definitions"] += 1          # schemas, roles, sequences, types, ...: not graph objects, not name targets
                def_entries[(path, di)] = None
                continue
            node_id = sql_key(d.kind, db, schema, name) if d.kind != "other" else None
            e = Entry(d.kind, node_id, db, schema, name, path, d.line, d.other, {c.name.casefold() for c in d.columns}, d.synonym_for)
            if ix.add(e):
                def_entries[(path, di)] = e
            else:
                def_entries[(path, di)] = None
                stats["duplicate_definitions"] += 1
    for first, path, line in ix.duplicates:
        em.error(path, f"{first.kind} {first.schema}.{first.name} is already defined in {first.file}:{first.line}; this definition is ignored", line)
    stats["definitions"] = dict(Counter(e.kind if e.kind != "other" else f"other:{e.other}" for e in ix.defs.values()))

    # pass 2: nodes and structural edges
    for path in sorted(facts):
        f = facts[path]
        conf = merge.structure_confidence(f.clean_lex)
        for di, d in enumerate(f.definitions):
            e = def_entries.get((path, di))
            if e is None or e.node_id is None:
                continue
            props = {"schema": e.schema, "database": e.db if e.db != UNKNOWN_DB else None}
            props = {k: v for k, v in props.items() if v is not None}
            props.update({k: v for k, v in d.props.items() if k != "parameters" or v})
            if d.trigger_table:
                props["trigger_table"] = ".".join(d.trigger_table)
            em.node(e.node_id, LABELS[d.kind], e.name, props, path, d.line)
            if e.db != UNKNOWN_DB:
                dbid = ids.sql_id("db", f"[{e.db}]")
                em.node(dbid, "Database", e.db, {})
                em.edge("CONTAINS", dbid, e.node_id, "structural", 1.0, path, d.line)
            if d.kind == "table":
                seen = set()
                for c in d.columns:
                    if c.name.casefold() in seen:
                        continue
                    seen.add(c.name.casefold())
                    cid = ids.sql_id("col", f"[{e.schema}].[{e.name}].[{c.name}]", e.db)
                    cprops = {"data_type": c.data_type, "nullable": c.nullable, "identity": c.identity or None,
                              "computed": c.computed or None, "primary_key": c.primary_key or None}
                    em.node(cid, "Column", c.name, {k: v for k, v in cprops.items() if v is not None}, path, d.line)
                    em.edge("HAS_COLUMN", e.node_id, cid, "parser", conf, path, d.line)
            if d.kind == "trigger" and d.trigger_table:
                st, t = ix.resolve(d.trigger_table, e.db)
                if st == "node" and t.kind == "table":
                    em.edge("DEPENDS_ON", e.node_id, t.node_id, "parser", conf, path, d.line, f"trigger on {'.'.join(d.trigger_table)}")
                elif st in ("missing", "external"):
                    em.unres(e.node_id, ".".join(d.trigger_table), "sql_object_not_found", path, d.line)
            if d.kind == "table" and d.history_table:
                st, t = ix.resolve(d.history_table, e.db)
                if st == "node" and t.kind == "table":
                    em.edge("DEPENDS_ON", e.node_id, t.node_id, "parser", conf, path, d.line, f"HISTORY_TABLE = {'.'.join(d.history_table)}")
            for fk in d.foreign_keys:
                _foreign_key(em, ix, e, fk, path, conf)
        for table, fk in f.alter_foreign_keys:
            st, src = ix.resolve(table, _fold(file_db.get(path) or UNKNOWN_DB))
            if st == "node" and src.kind == "table":
                _foreign_key(em, ix, src, fk, path, conf)

    # pass 3: references and includes
    for path in sorted(facts):
        f = facts[path]
        pdb = _fold(file_db.get(path) or UNKNOWN_DB)
        for r in f.refs:
            stats["references"]["total"] += 1
            ctx = _fold(r.use_db) if r.use_db else pdb
            if r.kind == "seq":
                stats["references"]["sequence"] += 1
                continue
            owner = def_entries.get((path, r.owner)) if r.owner is not None else None
            if r.owner is not None and owner is None:
                stats["references"]["owner_duplicate_or_unnamed"] += 1
                continue
            src_id = owner.node_id if owner is not None else ids.file_id(repo, path)
            if r.unresolved_var:
                em.unres(src_id, ".".join(r.parts), "unexpanded_variable", path, r.line)
                stats["references"]["unresolved"]["unexpanded_variable"] += 1
                continue
            status, t = ix.resolve(r.parts, ctx, from_use=bool(r.use_db))
            if status == "node":
                pass
            elif status == "other" or status == "system":
                stats["references"][status] += 1
                continue
            elif r.maybe_alias and len(r.parts) == 1:
                stats["references"]["alias_or_cte"] += 1
                continue
            else:
                kind = {"missing": "sql_object_not_found", "external": "cross_database_not_in_repository",
                        "linked_server": "linked_server", "empty": "sql_object_not_found"}[status]
                em.unres(src_id, ".".join(p for p in r.parts), kind, path, r.line)
                stats["references"]["unresolved"][kind] += 1
                continue
            stats["references"]["resolved"] += 1
            if t.kind in ("proc", "func", "trigger"):
                rel = "EXECUTES"
            elif owner is not None and owner.kind == "table":
                rel = "DEPENDS_ON"
            else:
                rel = "WRITES" if r.kind == "write" else "READS"
            if owner is not None and owner.kind == "table":
                rel = "DEPENDS_ON"
            if src_id == t.node_id and rel != "EXECUTES":
                continue
            parse = f.batches[r.batch].parse if r.batch < len(f.batches) else "unavailable"
            cls, conf = merge.evidence(r, parse, f.clean_lex)
            stats["evidence"][f"{cls}/{r.engine}"] += 1
            em.edge(rel, src_id, t.node_id, cls, conf, path, r.line, r.snippet)
        for target, line in f.includes:
            text = target
            if "$(" in text:
                import re
                vars_ = file_vars.get(path, {})
                text = re.sub(r"\$\((\w+)\)", lambda m: vars_.get(m.group(1), m.group(0)), text)
            base = str(PurePosixPath(path).parent)
            found, problem = index.resolve("" if base == "." else base, text)
            fid = ids.file_id(repo, path)
            if found:
                for t in found:
                    em.edge("INCLUDES", fid, ids.file_id(repo, t), "parser", 1.0, path, line, f":r {target}")
                    stats["includes"]["resolved"] += 1
            else:
                kind = {"missing": "missing_include", "variable": "unexpanded_variable", "outside": "outside_repository"}.get(problem or "missing", "missing_include")
                em.unres(fid, target, kind, path, line)
                stats["includes"]["unresolved"] += 1
    return em


def _foreign_key(em: Emitter, ix: Index, src: Entry, fk, path: str, conf: float) -> None:
    st, dst = ix.resolve(fk.ref, src.db)
    if st != "node" or dst.kind != "table":
        if st in ("missing", "external"):
            em.unres(src.node_id, ".".join(fk.ref), "sql_object_not_found", path, fk.line)
        return
    em.edge("FOREIGN_KEY_TO", src.node_id, dst.node_id, "parser", conf, path, fk.line,
            f"FOREIGN KEY ({', '.join(fk.columns)}) REFERENCES {'.'.join(fk.ref)} ({', '.join(fk.ref_columns)})")
    if fk.ref_columns and len(fk.ref_columns) == len(fk.columns):
        for c, rc in zip(fk.columns, fk.ref_columns):
            if c.casefold() in src.columns and rc.casefold() in dst.columns:
                a = ids.sql_id("col", f"[{src.schema}].[{src.name}].[{c}]", src.db)
                b = ids.sql_id("col", f"[{dst.schema}].[{dst.name}].[{rc}]", dst.db)
                em.edge("FOREIGN_KEY_TO", a, b, "parser", conf, path, fk.line, fk.name or "")


# ---------------------------------------------------------------- driver
def load_files(files_from: Path | None, repo_path: Path, exts: tuple[str, ...]) -> tuple[PathIndex, dict[str, str], dict[str, str]]:
    """(index of all repository files, origins, sha256 by path)."""
    origins: dict[str, str] = {}
    shas: dict[str, str] = {}
    if files_from is not None:
        with open(files_from, encoding="utf-8") as fh:
            for line in fh:
                rec = json.loads(line)
                if rec.get("label") == "File":
                    p = rec["props"]["path"]
                    origins[p] = rec.get("origin", "first-party")
                    if rec["props"].get("sha256"):
                        shas[p] = rec["props"]["sha256"]
        return PathIndex(origins), origins, shas
    paths = []
    for cur, dirs, files in os.walk(repo_path, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in (".git", ".svn", ".hg", ".vs"))
        for fn in files:
            ap = Path(cur) / fn
            if not ap.is_symlink():
                paths.append(ap.relative_to(repo_path).as_posix())
    return PathIndex(paths), origins, shas


def run(repo: str, repo_path: Path, out: Path, files_from: Path | None = None, cache_dir: Path | None = None,
        parser: str = "auto", cap_kb: int = DEFAULT_CAP_KB, workers: int | None = None, exts: tuple[str, ...] = (".sql",)) -> dict:
    t0 = time.perf_counter()
    index, origins, shas = load_files(files_from, repo_path, exts)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[tuple[str, str]] = []
    projects = read_sql_projects(repo_path, index, errors)
    file_db: dict[str, str] = {}
    file_vars: dict[str, dict[str, str]] = {}
    ambiguous = 0
    for sp in projects:
        for m in sp.members:
            if m in file_db:
                ambiguous += 1
                continue
            file_db[m] = sp.database
            file_vars[m] = dict(sp.variables)
    sql_files = [p for p in index.paths() if p.lower().endswith(exts)]
    by_dir = {str(PurePosixPath(sp.path).parent): sp for sp in projects}
    by_dir = {("" if k == "." else k): v for k, v in by_dir.items()}
    assigned_by_dir = 0
    for p in sql_files:
        if p in file_db:
            continue
        d = str(PurePosixPath(p).parent)
        d = "" if d == "." else d
        while True:                                                   # nearest enclosing directory that holds an SSDT project
            if d in by_dir:
                file_db[p] = by_dir[d].database
                file_vars[p] = dict(by_dir[d].variables)
                assigned_by_dir += 1
                break
            if not d:
                break
            d = d.rpartition("/")[0]
    use_parser = parser != "off" and fluff.available()
    cap = cap_kb * 1024
    tasks = [(p, str(repo_path / p), shas.get(p, ""), file_vars.get(p, {}), use_parser, cap, str(cache_dir) if cache_dir else "")
             for p in sql_files]
    t1 = time.perf_counter()
    nworkers = workers if workers is not None else min(os.cpu_count() or 1, 8)
    results: list[dict] = []
    if nworkers <= 1 or len(tasks) < 24:
        results = [analyze(t) for t in tasks]
    else:
        big_first = sorted(tasks, key=lambda t: -(Path(t[1]).stat().st_size if Path(t[1]).exists() else 0))
        with ProcessPoolExecutor(nworkers) as ex:
            results = list(ex.map(analyze, big_first, chunksize=max(1, len(tasks) // (nworkers * 8))))
    facts: dict[str, FileFacts] = {}
    read_errors = []
    for d in results:
        if "error" in d:
            read_errors.append((d["path"], d["error"]))
        else:
            facts[d["path"]] = FileFacts.from_dict(d)
    t2 = time.perf_counter()

    stats: dict = {"adapter": PRODUCER, "references": {"total": 0, "resolved": 0, "system": 0, "other": 0, "alias_or_cte": 0, "sequence": 0,
                                                       "owner_duplicate_or_unnamed": 0, "unresolved": Counter()},
                   "evidence": Counter(), "includes": Counter(), "duplicate_definitions": 0,
                   "other_definitions": 0}
    members = {m for sp in projects for m in sp.members}
    em = build(repo, facts, file_db, origins, index, {p: {**file_vars.get(p, {}), **f.variables} for p, f in facts.items()}, stats, members)
    for p, msg in errors + read_errors:
        em.error(p, msg)
    batches = Counter(b.parse for f in facts.values() for b in f.batches)
    parse_files = Counter()
    for f in facts.values():
        states = {b.parse for b in f.batches}
        parse_files["no_batches" if not states else "ok" if states == {"ok"} else "degraded" if "degraded" in states else sorted(states)[0]] += 1
        for b in f.batches:
            if b.parse == "degraded":
                em.error(f.path, f"sqlfluff could not fully parse this batch ({b.note}); the token scanner's results are used", b.start_line)
        if not f.clean_lex:
            em.error(f.path, "the file ends inside an unterminated comment or string; results may be incomplete")
    total_bytes = sum(f.size for f in facts.values())
    fallback_files = sum(1 for f in facts.values() if any(b.parse != "ok" for b in f.batches))
    stats.update({
        "files": len(facts), "bytes": total_bytes, "sqlprojects": len(projects),
        "files_with_database": sum(1 for p in facts if p in file_db), "files_without_database": sum(1 for p in facts if p not in file_db),
        "files_in_several_projects": ambiguous, "files_assigned_to_project_by_directory": assigned_by_dir,
        "parser": {"requested": parser, "available": fluff.available(), "used": use_parser, "version": fluff.version(), "cap_kb": cap_kb},
        "batches": dict(batches), "files_by_parse": dict(parse_files),
        "fallback_rate": round(fallback_files / len(facts), 4) if facts else 0.0,
        "dynamic_sql": {"sites": sum(f.dynamic_sites for f in facts.values()), "parsed_literal_sites": sum(f.dynamic_literal_sites for f in facts.values()),
                        "objects": sum(1 for f in facts.values() for d in f.definitions if d.props.get("dynamic_sql"))},
        "unreadable_files": len(read_errors), "sqlcmd_includes": sum(len(f.includes) for f in facts.values()),
        "cache": {"hits": sum(1 for f in facts.values() if f.from_cache), "misses": sum(1 for f in facts.values() if not f.from_cache)},
        "seconds": {"prepare": round(t1 - t0, 3), "analyze": round(t2 - t1, 3), "resolve_and_write": round(time.perf_counter() - t2, 3)},
        "nodes": len(em.nodes), "edges": len(em.edges), "unresolved": len(em.unresolved), "errors": len(em.errors),
    })
    stats["references"]["unresolved"] = dict(stats["references"]["unresolved"])
    stats["evidence_sites"] = dict(sorted(stats.pop("evidence").items()))
    stats["edges_by_evidence"] = dict(sorted(Counter(f"{e['rel']}/{e['evidence_class']}" for e in em.edges.values()).items()))
    stats["includes"] = dict(stats["includes"])
    write_jsonl(out / "nodes.jsonl", sorted(em.nodes.values(), key=lambda n: n["id"]))
    write_jsonl(out / "edges.jsonl", sorted(em.edges.values(), key=lambda e: (e["rel"], e["from"], e["to"])))
    write_jsonl(out / "errors.jsonl", sorted(em.errors, key=lambda e: (e["file"], e.get("line", 0), e["message"])))
    write_jsonl(out / "unresolved.jsonl", sorted(em.unresolved.values(), key=lambda r: (r["from"], r["text"].casefold(), r["kind"])))
    (out / "stats.json").write_text(json.dumps(stats, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tsql")
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files-from")
    ap.add_argument("--cache-dir")
    ap.add_argument("--parser", choices=("auto", "off"), default="auto")
    ap.add_argument("--cap-kb", type=int, default=DEFAULT_CAP_KB)
    ap.add_argument("--workers", type=int)
    ap.add_argument("--ext", action="append")
    a = ap.parse_args(argv)
    out = Path(a.out).resolve()
    repo_path = Path(a.repo_path).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.chdir(out)          # the working directory is on sys.path of spawned worker processes: it must not be the repository
    ff = Path(a.files_from) if a.files_from and Path(a.files_from).is_file() else None
    try:
        stats = run(a.repo_name, repo_path, out, ff, Path(a.cache_dir) if a.cache_dir else None, a.parser, a.cap_kb, a.workers,
                    tuple(e.lower() for e in a.ext) if a.ext else (".sql",))
    except (OSError, ids.IdError, json.JSONDecodeError) as e:
        print(f"tsql: {e}", file=sys.stderr)
        return 2
    r = stats["references"]
    print(f"tsql {a.repo_name}: {stats['files']} files, {stats['nodes']} nodes, {stats['edges']} edges, "
          f"{r['resolved']}/{r['total']} references resolved, {stats['unresolved']} unresolved, "
          f"parser {'sqlfluff ' + str(stats['parser']['version']) if stats['parser']['used'] else 'off'}, fallback {stats['fallback_rate']:.0%}")
    return 0
