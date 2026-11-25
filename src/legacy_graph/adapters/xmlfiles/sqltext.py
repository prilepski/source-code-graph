"""SQL names inside iBATIS/MyBatis statement text.

The statement body is plain T-SQL with parameter markers and dynamic tags. Markers are replaced by T-SQL parameters and placeholders
(`#id#` and `#{id}` become `@id`, `$table$` and `${table}` become an unresolvable name), dynamic tags are flattened (their content stays,
the branches are all assumed possible), `<include refid>` is expanded, and the result goes through the T-SQL token scanner of the tsql
adapter. A name that is built from a placeholder is never reported: it is counted instead.
"""
from __future__ import annotations

import re

from ..msbuild import El
from ..tsql.preprocess import split_script
from ..tsql.sysobjects import is_system
from ..tsql.scanner import scan_script

DYN = "__dyn__"
_PARAM_IBATIS = re.compile(r"#([A-Za-z_][\w.\[\]]*)(?::[\w]+)?(?:=[^#\s]*)?#")
_PARAM_MYBATIS = re.compile(r"#\{[^}]*\}")
_DOLLAR_IBATIS = re.compile(r"\$([A-Za-z_][\w.]*)\$")
_DOLLAR_MYBATIS = re.compile(r"\$\{[^}]*\}")
MAX_INCLUDE_DEPTH = 8


def flatten(el: El, fragments: dict[str, El], depth: int = 0, seen: tuple = ()) -> str:
    """The text of a statement in document order, with `<include refid="x"/>` replaced by the text of `<sql id="x">`."""
    out = []
    for piece in el.content:
        if isinstance(piece, str):
            out.append(piece)
        elif piece.tag == "include":
            ref = piece.attrs.get("refid", "")
            frag = fragments.get(ref)
            if frag is not None and ref not in seen and depth < MAX_INCLUDE_DEPTH:
                out.append(" " + flatten(frag, fragments, depth + 1, (*seen, ref)) + " ")
        elif piece.tag in ("property", "parameter", "parameterMap", "resultMap", "cacheModel", "discriminator"):
            continue
        else:
            out.append(" " + flatten(piece, fragments, depth, seen) + " ")
    return "".join(out)


def neutralise(text: str) -> str:
    """Parameter markers to T-SQL: keeps line numbers (nothing spans a newline except what the marker already did)."""
    text = _PARAM_MYBATIS.sub("@p", text)
    text = _DOLLAR_MYBATIS.sub(DYN, text)
    text = _DOLLAR_IBATIS.sub(DYN, text)
    return _PARAM_IBATIS.sub(lambda m: "@" + re.sub(r"\W", "_", m.group(1)), text)


def scan_names(path: str, sql: str) -> tuple[list[tuple[str, str, int]], int]:
    """([(kind, dotted name, line)], skipped_dynamic): kind is sql_read, sql_write or sql_exec; line is relative to the text."""
    return scan_neutral(path, neutralise(sql))


def scan_neutral(path: str, sql: str) -> tuple[list[tuple[str, str, int]], int]:
    """The same scan for text that has no iBATIS markers left (also used for SQL found in VBScript and VB6 strings)."""
    script = split_script(sql)
    facts = scan_script(path, sql, script, {})
    out: list[tuple[str, str, int]] = []
    seen: set[tuple[str, str]] = set()
    skipped = 0
    for r in facts.refs:
        if r.kind not in ("read", "write", "exec") or r.maybe_alias or r.dynamic or not r.parts or not r.parts[-1]:
            continue
        if len(r.parts) > 3:
            continue                                                  # linked server: outside the repository
        if any(DYN in p for p in r.parts) or r.unresolved_var:
            skipped += 1
            continue
        if r.parts[-1].startswith("#") or r.parts[-1].startswith("@"):
            continue                                                  # temp table, table variable
        if is_system(tuple(r.parts)):
            continue                                                  # SQL Server's own catalog and procedures
        name = ".".join(r.parts)
        key = (r.kind, name.casefold())
        if key in seen:
            continue
        seen.add(key)
        out.append(("sql_" + r.kind, name, r.line))
    return out, skipped
