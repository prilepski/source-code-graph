"""Constants and small shared pieces: versions, reference families, ids, canonical JSON, atomic file writes.

Nothing here talks to a model or to the network.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

PROMPT_VERSION = "xsol-link-1"                 # bump on ANY change to the request fields, the response schema or the instructions (it is part of every cache key)
REQUEST_SCHEMA = "legacy-graph.llm-request/1"
RESPONSE_SCHEMA = "legacy-graph.llm-response/1"
TEMPERATURE = 0                                # recorded with every request; an adapter for a real provider must send exactly this
NO_SOLUTION = "(no solution)"
CHOICE_NONE, CHOICE_AMBIGUOUS = "none", "ambiguous"
PRODUCER_AUTO = "llm-linker@1"                 # edge producer: a verdict at or above the threshold
PRODUCER_REVIEWED = "llm-review@1"             # edge producer: a decision a reviewer approved
MAX_EVIDENCE_CHARS, MAX_REASON_CHARS = 300, 500

BUCKETS = ("low_confidence", "uncalibrated", "ambiguous", "none", "error", "ungrounded")     # uncalibrated: a candidate pick by a model other than llm.threshold_model


@dataclass(frozen=True)
class Family:
    """A group of unresolved kinds that point at the same sort of target."""
    name: str
    labels: tuple[str, ...]          # labels a candidate may have
    rel: str                         # LIKELY_CALLS or LIKELY_DEPENDS_ON


FAMILIES: dict[str, Family] = {f.name: f for f in (
    Family("sql", ("Table", "View", "StoredProcedure", "Function"), "LIKELY_CALLS"),
    Family("com", ("Vb6Class",), "LIKELY_CALLS"),
    Family("ibatis", ("IbatisStatement",), "LIKELY_CALLS"),
    Family("type", ("DotnetType", "JsClass", "Vb6Class"), "LIKELY_DEPENDS_ON"),
    Family("include", ("AspInclude", "AspPage", "ScriptFile"), "LIKELY_DEPENDS_ON"),
)}

# The unresolved kinds the linkers and adapters leave behind (see linkers/*.py), by family. A kind that is not listed is counted and reported
# as skipped, never silently dropped. INTRA_KINDS may also have a candidate in the reference's own solution: the narrow section 8.3 cases (late-bound CreateObject, includes built
# from variables) and the references the deterministic linkers found several targets for.
KIND_FAMILY: dict[str, str] = {
    "sql_object_not_found": "sql", "sql_object_ambiguous": "sql", "sql_not_found": "sql", "sql_ambiguous": "sql",
    "cross_database_not_in_repository": "sql", "linked_server": "sql",
    "progid_not_found": "com", "progid_ambiguous": "com", "late_bound_createobject": "com",
    "ibatis_call_ambiguous": "ibatis", "ibatis_statement_not_found": "ibatis",
    "type_not_found": "type", "type_ambiguous": "type", "not_supported_by_project_references": "type",
    "unresolved_extends": "type", "unresolved_implements": "type", "unresolved_instantiates": "type",
    "missing_include": "include", "include_ambiguous": "include", "unexpanded_include": "include",
}
INTRA_KINDS = frozenset({"late_bound_createobject", "unexpanded_include", "missing_include", "include_ambiguous", "progid_ambiguous",
                         "sql_object_ambiguous", "sql_ambiguous", "ibatis_call_ambiguous", "type_ambiguous"})


def family_of(kind: str) -> Family | None:
    name = KIND_FAMILY.get(kind)
    return FAMILIES[name] if name else None


def canonical(obj) -> str:
    """Canonical JSON: sorted keys, no spaces, UTF-8 characters kept. The basis of every hash here."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha(*parts: str, n: int = 64) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()[:n]


def ref_id(src: str, kind: str, text: str) -> str:
    """The stable id of a reference: the source node, the unresolved kind and the text as written. No line number, so a decision survives edits
    elsewhere in the file."""
    return "r_" + sha(src, kind, text.strip(), n=16)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` (bytes: the line endings are exactly ours on every platform) and move it into place. Creates the folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_jsonl_atomic(path: Path, records) -> int:
    lines = [canonical(r) for r in records]
    atomic_write_bytes(path, ("".join(x + "\n" for x in lines)).encode("utf-8"))
    return len(lines)


def read_jsonl_list(path: Path) -> list[dict]:
    """Records of a JSONL file (a missing file is an empty list; a malformed line is an error that names the file and line)."""
    if not path.is_file():
        return []
    out = []
    with open(path, "r", encoding="utf-8-sig") as f:
        for no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(f"{path}:{no}: invalid JSON: {e.msg}") from None
            if not isinstance(rec, dict):
                raise ValueError(f"{path}:{no}: expected a JSON object")
            out.append(rec)
    return out
