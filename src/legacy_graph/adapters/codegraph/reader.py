"""Read codegraph's SQLite database (`<project>/.codegraph/codegraph.db`) read-only into plain data.

Only the columns this adapter uses are read, so a new codegraph column cannot break it; a missing table or column raises
`CodegraphDbError` with a message naming it (an incompatible codegraph version should fail loudly, not map nothing).
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path


class CodegraphDbError(RuntimeError):
    pass


@dataclass
class CgNode:
    id: str
    kind: str
    name: str
    qualified_name: str
    file_path: str
    language: str
    start_line: int
    end_line: int
    signature: str | None
    visibility: str | None
    is_static: bool
    is_abstract: bool
    is_async: bool
    return_type: str | None
    type_parameters: int          # number of generic type parameters


@dataclass
class CgEdge:
    source: str
    target: str
    kind: str
    line: int | None
    confidence: float | None
    resolved_by: str | None
    synthesized_by: str | None
    ref_name: str | None


@dataclass
class CgUnresolved:
    from_node: str
    name: str
    kind: str
    line: int
    file_path: str
    language: str
    status: str


@dataclass
class CgFile:
    path: str
    language: str
    size: int
    generated: bool
    errors: list[str] = field(default_factory=list)


@dataclass
class CgData:
    nodes: dict[str, CgNode] = field(default_factory=dict)
    edges: list[CgEdge] = field(default_factory=list)
    unresolved: list[CgUnresolved] = field(default_factory=list)
    files: dict[str, CgFile] = field(default_factory=dict)
    meta: dict[str, str] = field(default_factory=dict)
    contains: dict[str, str] = field(default_factory=dict)        # child node id -> parent node id (kind "contains")


def _count_params(raw: str | None) -> int:
    if not raw:
        return 0
    try:
        v = json.loads(raw)
    except ValueError:
        return 0
    return len(v) if isinstance(v, list) else 0


def _meta(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        v = json.loads(raw)
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def read_db(path: Path) -> CgData:
    uri = f"file:{Path(path).as_posix()}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as e:
        raise CodegraphDbError(f"cannot open {path}: {e}") from None
    d = CgData()
    try:
        try:
            for r in con.execute("SELECT key, value FROM project_metadata"):
                d.meta[r[0]] = r[1]
            for r in con.execute("SELECT id, kind, name, qualified_name, file_path, language, start_line, end_line, signature, visibility, "
                                 "is_static, is_abstract, is_async, return_type, type_parameters FROM nodes"):
                d.nodes[r[0]] = CgNode(r[0], r[1], r[2], r[3], r[4], r[5], r[6] or 1, r[7] or r[6] or 1, r[8], r[9], bool(r[10]), bool(r[11]),
                                       bool(r[12]), r[13], _count_params(r[14]))
            for r in con.execute("SELECT source, target, kind, line, metadata FROM edges"):
                if r[2] == "contains":
                    d.contains[r[1]] = r[0]
                    continue
                m = _meta(r[4])
                conf = m.get("confidence")
                d.edges.append(CgEdge(r[0], r[1], r[2], r[3], float(conf) if isinstance(conf, (int, float)) else None,
                                      m.get("resolvedBy"), m.get("synthesizedBy"), m.get("refName")))
            for r in con.execute("SELECT from_node_id, reference_name, reference_kind, line, file_path, language, status FROM unresolved_refs"):
                d.unresolved.append(CgUnresolved(*r))
            for r in con.execute("SELECT path, language, size, generated, errors FROM files"):
                errs = []
                try:
                    v = json.loads(r[4]) if r[4] else []
                    errs = [str(x)[:200] for x in v] if isinstance(v, list) else []
                except ValueError:
                    pass
                d.files[r[0]] = CgFile(r[0], r[1], r[2], bool(r[3]), errs)
        except sqlite3.Error as e:
            raise CodegraphDbError(f"{path} does not look like a codegraph database this adapter understands "
                                   f"(codegraph {d.meta.get('indexed_with_version', '?')}): {e}") from None
    finally:
        con.close()
    return d
