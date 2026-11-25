"""The SQL path of the query library (design doc 4.3): read-only access, node and edge details, one-hop expansion, search, name resolution.

* The database is opened read-only (`mode=ro`, optionally `immutable=1` for a read-only share) and **per call**, then closed: a long-running
  server never holds the file open, so a rebuild can replace it (on Windows an open file cannot be replaced).
* Only SELECT statements are ever issued here; `PRAGMA query_only` is on as a second lock.
* Every function takes a `Session`, which carries the connection, the lookup tables and the resolved trust filter.
"""
from __future__ import annotations

import base64
import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .. import APPLICATION_ID, SCHEMA_VERSION
from .errors import DatabaseError, QueryError, Unresolved
from .trust import LIKELY_PREFIX, TrustFilter

DB_RELATIVE = ("db", "codegraph.sqlite")
CHUNK = 500
MAX_LIMIT = 500
DEFAULT_LIMIT = 100

NODE_SQL = ("SELECT n.id, n.key, l.name AS label, n.name, r.name AS repo, s.name AS solution, f.path AS file, n.line, "
            "o.name AS origin, p.name AS producer, n.props "
            "FROM nodes n JOIN labels l ON l.id = n.label_id JOIN origins o ON o.id = n.origin_id JOIN producers p ON p.id = n.producer_id "
            "LEFT JOIN repos r ON r.id = n.repo_id LEFT JOIN solutions s ON s.id = n.solution_id LEFT JOIN files f ON f.id = n.file_id")
EDGE_SQL = ("SELECT e.rowid AS edge_id, e.src, e.dst, t.name AS rel, c.name AS evidence_class, e.confidence, f.path AS file, e.line, e.snippet, "
            "p.name AS producer, m.name AS model, e.prompt_version "
            "FROM edges e JOIN rel_types t ON t.id = e.rel_id JOIN evidence_classes c ON c.id = e.evidence_class_id "
            "JOIN producers p ON p.id = e.producer_id LEFT JOIN files f ON f.id = e.file_id LEFT JOIN models m ON m.id = e.model_id")


# ---------------------------------------------------------------------------------------------------------------- opening
def db_path_for(out_dir: Path | str) -> Path:
    return Path(out_dir).joinpath(*DB_RELATIVE)


class GraphStore:
    """A built database file. Cheap to create; every `session()` opens and closes its own read-only connection."""

    def __init__(self, path: Path | str, immutable: bool = False):
        self.path = Path(path)
        self.immutable = immutable
        if not self.path.is_file():
            raise DatabaseError(f"no database at {self.path}; run `legacy-graph build` first")
        with self.session() as s:                         # fail early: wrong file, unsupported schema version
            self._first_hash = s.meta.get("content_hash")

    @classmethod
    def from_output_dir(cls, out_dir: Path | str, immutable: bool = False) -> "GraphStore":
        return cls(db_path_for(out_dir), immutable)

    def _connect(self) -> sqlite3.Connection:
        uri = self.path.resolve().as_uri() + "?mode=ro" + ("&immutable=1" if self.immutable else "")
        try:
            con = sqlite3.connect(uri, uri=True)
            app = con.execute("PRAGMA application_id").fetchone()[0]
            ver = con.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError as e:
            raise DatabaseError(f"{self.path} is not a readable legacy-graph database: {e}") from None
        if app != APPLICATION_ID:
            con.close()
            raise DatabaseError(f"{self.path} is not a legacy-graph database (application_id {app:#x})")
        if ver != SCHEMA_VERSION:
            con.close()
            raise DatabaseError(f"{self.path} has schema version {ver}; this tool supports version {SCHEMA_VERSION}")
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only=ON")
        return con

    @contextmanager
    def session(self, trust: TrustFilter | None = None) -> Iterator["Session"]:
        con = self._connect()
        try:
            yield Session(con, trust or TrustFilter())
        finally:
            con.close()

    @contextmanager
    def raw_connection(self) -> Iterator[sqlite3.Connection]:
        con = self._connect()
        try:
            yield con
        finally:
            con.close()


@dataclass(frozen=True)
class Lookups:
    labels: dict[str, int]
    rels: dict[str, int]
    evidence: dict[str, int]
    origins: dict[str, int]
    producers: dict[str, int]

    @staticmethod
    def load(con: sqlite3.Connection) -> "Lookups":
        def t(name: str) -> dict[str, int]:
            return {r[0]: r[1] for r in con.execute(f"SELECT name, id FROM {name} ORDER BY id")}
        return Lookups(t("labels"), t("rel_types"), t("evidence_classes"), t("origins"), t("producers"))


@dataclass(frozen=True)
class ResolvedTrust:
    """A TrustFilter turned into ids for this database."""
    spec: TrustFilter
    ev_ids: tuple[int, ...]
    origin_ids: tuple[int, ...]
    blocked_rel_ids: tuple[int, ...]
    applied: dict

    @property
    def min_confidence(self) -> float:
        return self.spec.min_confidence

    def edge_sql(self, alias: str = "e") -> str:
        parts = [f"{alias}.confidence >= {self.spec.min_confidence!r}",
                 f"{alias}.evidence_class_id IN ({','.join(map(str, self.ev_ids))})"]
        if self.blocked_rel_ids:
            parts.append(f"{alias}.rel_id NOT IN ({','.join(map(str, self.blocked_rel_ids))})")
        return " AND ".join(parts)

    def node_sql(self, alias: str = "n") -> str:
        return f"{alias}.origin_id IN ({','.join(map(str, self.origin_ids))})"


class Session:
    def __init__(self, con: sqlite3.Connection, trust: TrustFilter):
        self.con = con
        self.lk = Lookups.load(con)
        self.meta = {r[0]: r[1] for r in con.execute("SELECT key, value FROM meta")}
        trust.validate(self.lk.evidence, self.lk.origins)
        self.trust = ResolvedTrust(
            trust, tuple(self.lk.evidence[x] for x in trust.allowed_evidence(self.lk.evidence)),
            tuple(self.lk.origins[x] for x in trust.allowed_origins(self.lk.origins)),
            tuple(i for n, i in sorted(self.lk.rels.items()) if not trust.rel_allowed(n)),
            trust.applied(self.lk.evidence, self.lk.origins))
        self._label_names = {i: n for n, i in self.lk.labels.items()}
        self.fts_failed = False                # set when the full-text index could not be used and a LIKE scan stood in

    @property
    def content_hash(self) -> str:
        return self.meta.get("content_hash", "")

    def rel_ids(self, rels: Iterable[str] | None, *, strict: bool = True) -> list[int] | None:
        """Relationship names to ids. Unknown names are an error when `strict` (user input), ignored otherwise (built-in sets)."""
        if rels is None:
            return None
        out, bad = [], []
        for r in rels:
            if r in self.lk.rels:
                out.append(self.lk.rels[r])
            else:
                bad.append(r)
        if bad and strict:
            raise QueryError(f"unknown relationship type {bad}; known types: {sorted(self.lk.rels)}")
        return sorted(set(out))

    # ---------------------------------------------------------------------------------------------------- details
    def nodes_by_ids(self, ids: Iterable[int]) -> dict[int, sqlite3.Row]:
        out: dict[int, sqlite3.Row] = {}
        ids = sorted(set(ids))
        for i in range(0, len(ids), CHUNK):
            part = ids[i:i + CHUNK]
            for r in self.con.execute(f"{NODE_SQL} WHERE n.id IN ({','.join('?' * len(part))})", part):
                out[r["id"]] = r
        return out

    def edges_by_ids(self, ids: Iterable[int]) -> dict[int, sqlite3.Row]:
        out: dict[int, sqlite3.Row] = {}
        ids = sorted(set(ids))
        for i in range(0, len(ids), CHUNK):
            part = ids[i:i + CHUNK]
            for r in self.con.execute(f"{EDGE_SQL} WHERE e.rowid IN ({','.join('?' * len(part))})", part):
                out[r["edge_id"]] = r
        return out

    def node_by_key(self, key: str) -> sqlite3.Row | None:
        return self.con.execute(f"{NODE_SQL} WHERE n.key = ?", (key,)).fetchone()

    # ---------------------------------------------------------------------------------------------------- one hop
    def one_hop(self, node_id: int, direction: str, rel_ids: Sequence[int] | None, limit: int, offset: int = 0,
                use_trust: bool = True) -> list[sqlite3.Row]:
        """Edges leaving ('out') or entering ('in') a node, trust-filtered, in a fixed order: (relationship, other node key, edge id).
        Returns at most `limit` rows."""
        mine, other = ("src", "dst") if direction == "out" else ("dst", "src")
        where = [f"e.{mine} = ?"]
        if use_trust:
            where += [self.trust.edge_sql("e"), self.trust.node_sql("o")]
        if rel_ids is not None:
            where.append(f"e.rel_id IN ({','.join(map(str, rel_ids))})")
        sql = (f"SELECT e.rowid AS edge_id, e.src, e.dst, e.confidence FROM edges e JOIN nodes o ON o.id = e.{other} WHERE {' AND '.join(where)} "
               f"ORDER BY e.rel_id, o.key, e.rowid LIMIT ? OFFSET ?")
        return self.con.execute(sql, (node_id, limit, offset)).fetchall()

    def neighbour_summary(self, node_id: int) -> list[dict]:
        """Counts of edges per (direction, relationship) under the trust filter, plus how many are hidden by it."""
        out = []
        for direction, mine in (("out", "src"), ("in", "dst")):
            total = dict(self.con.execute(f"SELECT rel_id, COUNT(*) FROM edges WHERE {mine} = ? GROUP BY rel_id", (node_id,)).fetchall())
            other = "dst" if mine == "src" else "src"
            shown = dict(self.con.execute(
                f"SELECT e.rel_id, COUNT(*) FROM edges e JOIN nodes o ON o.id = e.{other} WHERE e.{mine} = ? AND {self.trust.edge_sql('e')} "
                f"AND {self.trust.node_sql('o')} GROUP BY e.rel_id", (node_id,)).fetchall())
            names = {i: n for n, i in self.lk.rels.items()}
            for rid in sorted(total):
                out.append({"direction": direction, "rel": names[rid], "count": shown.get(rid, 0), "hidden_by_filters": total[rid] - shown.get(rid, 0)})
        return out

    # ---------------------------------------------------------------------------------------------------- scopes
    def scopes_for(self, rows: dict[int, sqlite3.Row]) -> dict[int, tuple[str | None, str | None]]:
        """(solution name, project key) for nodes: the node's own solution, else the one of the project it is a member of
        (directly, or through the file it is defined in)."""
        member = self.lk.rels.get("MEMBER_OF_PROJECT")
        out: dict[int, tuple[str | None, str | None]] = {i: (r["solution"], r["key"] if r["label"] == "Project" else None) for i, r in rows.items()}
        if member is None:
            return out
        want = sorted(i for i, (sol, proj) in out.items() if proj is None)
        proj_of: dict[int, int] = {}
        for i in range(0, len(want), CHUNK):
            part = want[i:i + CHUNK]
            for r in self.con.execute(f"SELECT src, MIN(dst) FROM edges WHERE rel_id = ? AND src IN ({','.join('?' * len(part))}) GROUP BY src", [member, *part]):
                proj_of[r[0]] = r[1]
        via_file = {i: "file:" + rows[i]["file"] for i in want if i not in proj_of and rows[i]["file"]}
        file_nodes: dict[str, int] = {}
        keys = sorted(set(via_file.values()))
        for i in range(0, len(keys), CHUNK):
            part = keys[i:i + CHUNK]
            for r in self.con.execute(f"SELECT key, id FROM nodes WHERE key IN ({','.join('?' * len(part))})", part):
                file_nodes[r[0]] = r[1]
        fids = sorted(set(file_nodes.values()))
        proj_of_file: dict[int, int] = {}
        for i in range(0, len(fids), CHUNK):
            part = fids[i:i + CHUNK]
            for r in self.con.execute(f"SELECT src, MIN(dst) FROM edges WHERE rel_id = ? AND src IN ({','.join('?' * len(part))}) GROUP BY src", [member, *part]):
                proj_of_file[r[0]] = r[1]
        for i, key in via_file.items():
            fid = file_nodes.get(key)
            if fid in proj_of_file:
                proj_of[i] = proj_of_file[fid]
        projects = self.nodes_by_ids(proj_of.values())
        for i, pid in proj_of.items():
            p = projects.get(pid)
            if p is not None:
                out[i] = (out[i][0] or p["solution"], p["key"])
        return out

    # ---------------------------------------------------------------------------------------------------- search
    def search(self, query: str, label: str | None, repo: str | None, solution: str | None, origin_ids: Sequence[int] | None,
               limit: int, offset: int, mode: str) -> tuple[list[int], str]:
        """Node ids matching `query`, ranked. mode "fts" is full-text on name and key (the last word is a prefix); mode "like" is a
        case-insensitive substring match on the name. Returns (ids, mode actually used)."""
        where, args = [], []
        if label is not None:
            if label not in self.lk.labels:
                raise QueryError(f"unknown label {label!r}; known labels: {sorted(self.lk.labels)}")
            where.append("n.label_id = ?")
            args.append(self.lk.labels[label])
        if repo is not None:
            where.append("n.repo_id = (SELECT id FROM repos WHERE name = ?)")
            args.append(repo)
        if solution is not None:
            where.append("n.solution_id = (SELECT id FROM solutions WHERE name = ?)")
            args.append(solution)
        ids = origin_ids if origin_ids is not None else self.trust.origin_ids
        where.append(f"n.origin_id IN ({','.join(map(str, ids))})")
        extra = "".join(f" AND {w}" for w in where)
        tokens = fts_tokens(query)
        if mode == "fts" and tokens:
            match = " ".join(f'"{t}"' for t in tokens[:-1]) + (" " if len(tokens) > 1 else "") + f'"{tokens[-1]}"*'
            try:
                rows = self.con.execute(
                    f"SELECT n.id FROM nodes_fts f JOIN nodes n ON n.id = f.rowid WHERE nodes_fts MATCH ?{extra} "
                    f"ORDER BY bm25(nodes_fts, 10.0, 1.0), n.key LIMIT ? OFFSET ?", [match, *args, limit, offset]).fetchall()
                return [r[0] for r in rows], "fts"
            except sqlite3.OperationalError:       # no usable FTS5 index on this SQLite build or database: degrade to a substring scan
                self.fts_failed = True
        needle = query.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self.con.execute(
            f"SELECT n.id FROM nodes n WHERE lower(n.name) LIKE ? ESCAPE '\\'{extra} ORDER BY n.key LIMIT ? OFFSET ?",
            [f"%{needle}%", *args, limit, offset]).fetchall()
        return [r[0] for r in rows], "like"

    # ---------------------------------------------------------------------------------------------------- resolution
    def resolve(self, text: str, label: str | None = None, limit: int = 20) -> tuple[str, list[sqlite3.Row], str]:
        """Resolve a name or canonical ID to nodes. Returns (status, candidates, method) with status "exact" (one node),
        "ambiguous" (several, none preferred) or "none". Matching tiers, the best non-empty tier wins:
          0. the canonical ID itself;
          1. the ID ignoring case (also strips [brackets] and quotes);
          2. an ID ending in the text at a boundary (`.`, `:`, `/`) ignoring a method signature, or a node whose name equals the text.
        Several nodes in the winning tier are never reduced to one: the caller gets the candidates."""
        text = (text or "").strip()
        if not text:
            raise QueryError("empty name")
        label_id = None
        if label is not None:
            if label not in self.lk.labels:
                raise QueryError(f"unknown label {label!r}; known labels: {sorted(self.lk.labels)}")
            label_id = self.lk.labels[label]
        hit = self.con.execute(f"{NODE_SQL} WHERE n.key = ?", (text,)).fetchone()
        if hit is not None and (label is None or hit["label"] == label):
            return "exact", [hit], "canonical id"
        norm = re.sub(r"[\[\]\"`]", "", text).casefold()
        tokens = fts_tokens(norm)
        if not tokens:
            return "none", [], "no searchable characters"
        match = '"' + " ".join(tokens) + '"'
        extra, args = (" AND n.label_id = ?", [label_id]) if label_id is not None else ("", [])
        try:
            rows = self.con.execute(f"{NODE_SQL} JOIN nodes_fts ft ON ft.rowid = n.id WHERE nodes_fts MATCH ?{extra} ORDER BY n.key LIMIT 2000",
                                    [match, *args]).fetchall()
        except sqlite3.OperationalError:           # no usable FTS5 index: scan ids and names for the text instead (candidates are verified below)
            self.fts_failed = True
            like = "%" + norm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            rows = self.con.execute(f"{NODE_SQL} WHERE (lower(n.key) LIKE ? ESCAPE '\\' OR lower(n.name) LIKE ? ESCAPE '\\'){extra} ORDER BY n.key LIMIT 2000",
                                    [like, like, *args]).fetchall()
        tiers: dict[int, list[sqlite3.Row]] = {1: [], 2: []}
        for r in rows:
            key = r["key"].casefold()
            bare = re.sub(r"\(.*\)$", "", key)
            if key == norm or bare == norm:
                tiers[1].append(r)
            elif _ends_at_boundary(key, norm) or _ends_at_boundary(bare, norm) or r["name"].casefold() == norm:
                tiers[2].append(r)
        for tier, method in ((1, "id, ignoring case"), (2, "name or id suffix")):
            if tiers[tier]:
                found = tiers[tier]
                return ("exact" if len(found) == 1 else "ambiguous"), found[:limit], method
        return "none", [], "no match"

    def resolve_one(self, text: str, label: str | None = None, labels: Sequence[str] | None = None) -> sqlite3.Row:
        status, cands, method = self.resolve(text, label)
        if labels is not None and status != "none":
            ok = [c for c in cands if c["label"] in labels]
            if len(ok) != len(cands):
                status, cands = ("exact" if len(ok) == 1 else "ambiguous" if ok else "none"), ok
        if status == "exact":
            return cands[0]
        notes = [f"{len(cands)} nodes match {text!r}; pass one of the ids" if status == "ambiguous"
                 else f"nothing matches {text!r}" + (f" with label in {list(labels)}" if labels else "")]
        raise Unresolved("ambiguous" if status == "ambiguous" else "not_found", text, [node_summary(c) for c in cands], notes)


def _ends_at_boundary(key: str, text: str) -> bool:
    if not key.endswith(text):
        return False
    i = len(key) - len(text)
    return i == 0 or key[i - 1] in ":./"


def fts_tokens(text: str) -> list[str]:
    """Words the way FTS5's unicode61 tokenizer sees them (letters and digits; everything else separates)."""
    return re.findall(r"[^\W_]+", text)


# ------------------------------------------------------------------------------------------------------ serialisation
def node_summary(r: sqlite3.Row, detail: bool = False) -> dict:
    d = {"id": r["key"], "label": r["label"], "name": r["name"], "repo": r["repo"], "solution": r["solution"],
         "file": r["file"], "line": r["line"], "origin": r["origin"], "producer": r["producer"]}
    if detail:
        d["props"] = json.loads(r["props"]) if r["props"] else {}
    return d


def edge_dict(r: sqlite3.Row, keys: dict[int, str]) -> dict:
    d = {"edge_id": r["edge_id"], "src": keys[r["src"]], "rel": r["rel"], "dst": keys[r["dst"]], "evidence_class": r["evidence_class"],
         "confidence": r["confidence"], "file": r["file"], "line": r["line"], "snippet": r["snippet"], "producer": r["producer"]}
    if r["model"] or r["prompt_version"]:
        d["model"], d["prompt_version"] = r["model"], r["prompt_version"]
    return d


# ------------------------------------------------------------------------------------------------------ pagination
def clamp_limit(limit, default: int = DEFAULT_LIMIT, maximum: int = MAX_LIMIT) -> int:
    if limit is None:
        return default
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise QueryError(f"limit must be a positive integer, got {limit!r}")
    return min(limit, maximum)


def encode_cursor(offset: int, content_hash: str, extra: str = "") -> str:
    raw = json.dumps({"o": offset, "h": content_hash[:16], "x": extra}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str | None, content_hash: str) -> tuple[int, str]:
    if not cursor:
        return 0, ""
    try:
        raw = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        offset, h, extra = int(raw["o"]), raw["h"], str(raw.get("x", ""))
    except Exception:
        raise QueryError("invalid cursor") from None
    if offset < 0 or h != content_hash[:16]:
        raise QueryError("the cursor does not belong to this database version (it was rebuilt); repeat the query without a cursor")
    return offset, extra


__all__ = ["GraphStore", "Session", "Lookups", "ResolvedTrust", "node_summary", "edge_dict", "db_path_for", "LIKELY_PREFIX",
           "clamp_limit", "encode_cursor", "decode_cursor", "fts_tokens", "MAX_LIMIT", "DEFAULT_LIMIT", "CHUNK"]
