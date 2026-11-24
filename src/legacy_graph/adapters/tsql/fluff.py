"""Optional second opinion from sqlfluff's T-SQL parser (an extra: `pip install legacy-graph[tsql-parser]`).

sqlfluff is MIT-licensed but pulls in two MPL-2.0 packages (pathspec, tqdm), so it is not a core dependency of this product (the
project is held to permissive licenses). Without it the adapter runs on the token scanner alone and says so in its statistics.
Per batch it reports whether the batch parsed cleanly and which objects the parse tree references, writes and executes; the merge
step uses that to confirm or contradict what the scanner found. Only the last name part is compared (case-insensitively).
"""
from __future__ import annotations

import logging
import re
import warnings

_LINTER = None
_VAR = re.compile(r"\$\((\w+)\)")
_CMD = re.compile(r"^\s*:(setvar|r|on\s+error|connect|out|ed|quit|exit|reset|list|listvar|error|perftrace|help|serverlist|xml|!!)\b.*$", re.I | re.M)


def available() -> bool:
    try:
        import sqlfluff  # noqa: F401
        return True
    except ImportError:
        return False


def version() -> str | None:
    try:
        import sqlfluff
        return sqlfluff.__version__
    except ImportError:
        return None


def split_raw(name: str) -> tuple[str, ...]:
    """Split a dotted name on dots outside [brackets] and "quotes", unquoting each part, keeping case."""
    parts, cur, depth, quote = [], "", 0, False
    for ch in name.strip():
        if ch == '"':
            quote = not quote
        elif ch == "[" and not quote:
            depth += 1
        elif ch == "]" and not quote:
            depth = max(0, depth - 1)
        if ch == "." and depth == 0 and not quote:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    out = []
    for p in parts:
        p = p.strip()
        if len(p) >= 2 and ((p[0], p[-1]) in (("[", "]"), ('"', '"'))):
            p = p[1:-1]
        out.append(p)
    return tuple(out)


class FluffBatch:
    __slots__ = ("read", "write", "exec", "degraded", "error")

    def __init__(self):
        self.read: dict[str, tuple[tuple[str, ...], int]] = {}      # casefolded last part -> (parts as written, line in the batch)
        self.write: dict[str, tuple[tuple[str, ...], int]] = {}
        self.exec: dict[str, tuple[tuple[str, ...], int]] = {}
        self.degraded = False
        self.error = ""

    def names(self) -> set[str]:
        return set(self.read) | set(self.write) | set(self.exec)


def _linter():
    global _LINTER
    if _LINTER is None:
        logging.disable(logging.CRITICAL)
        warnings.filterwarnings("ignore")
        from sqlfluff.core import FluffConfig, Linter
        # raw templater and explicit overrides: never load a .sqlfluff from the repository being read (it could select a templater
        # that runs repository code)
        _LINTER = Linter(config=FluffConfig(overrides={"dialect": "tsql", "templater": "raw"}))
    return _LINTER


def prepare(text: str) -> str:
    """Remove SQLCMD directive lines and replace $(Var) so the batch is plain T-SQL."""
    return _VAR.sub(lambda m: f"__{m.group(1)}__", _CMD.sub("", text))   # directive lines become empty: line numbers stay


def parse_batch(text: str) -> FluffBatch:
    out = FluffBatch()
    try:
        p = _linter().parse_string(prepare(text).rstrip() + "\n")
        tree = p.tree                                            # raises AssertionError when nothing could be parsed
        unparsable = list(tree.recursive_crawl("unparsable")) if tree is not None else []
        violations = list(p.violations)
    except Exception as e:                                       # a failure in a third-party parser must not stop the build
        out.degraded, out.error = True, f"{type(e).__name__}: {str(e)[:80]}"
        return out
    if tree is None:
        out.degraded, out.error = True, "no parse tree"
        return out
    if unparsable or violations:
        out.degraded = True
        out.error = ("unparsable: " + unparsable[0].raw.strip()[:70].replace("\n", " ")) if unparsable else str(violations[0])[:70]

    try:
        _extract(tree, out)
    except Exception as e:
        out.degraded, out.error = True, out.error or f"{type(e).__name__}: {str(e)[:80]}"
    return out


def _extract(tree, out: "FluffBatch") -> None:
    def last(raw: str) -> str:
        return (split_raw(raw)[-1]).casefold()

    ctes = set()
    for s in tree.recursive_crawl("common_table_expression"):
        first = next(iter(s.recursive_crawl("identifier")), None)
        if first is not None:
            ctes.add(first.raw.casefold().strip("[]\""))
    aliases = set()
    for ae in tree.recursive_crawl("alias_expression"):
        w = ae.raw.split()
        if w:
            aliases.add(last(w[-1]))

    def add(bucket: dict, raw: str, seg=None) -> None:
        parts = split_raw(raw)
        name = parts[-1].casefold()
        if not name or name[0] in "#@" or any("(" in x or ")" in x or " " in x for x in parts):
            return
        if len(parts) == 1 and (name in ctes or name in aliases):
            return
        line = getattr(getattr(seg, "pos_marker", None), "line_no", 1) or 1
        bucket.setdefault(name, (parts, line))

    for tr in tree.recursive_crawl("table_reference"):
        add(out.read, tr.raw, tr)
    for fn in tree.recursive_crawl("function_name"):
        if "." in fn.raw:
            add(out.exec, fn.raw, fn)
    for st in tree.recursive_crawl("insert_statement", "update_statement", "delete_statement", "merge_statement", "truncate_table"):
        trs = list(st.recursive_crawl("table_reference"))
        if trs:
            add(out.write, trs[0].raw, trs[0])
    for ex in tree.recursive_crawl("execute_script_statement"):
        for o in ex.recursive_crawl("object_reference", "procedure_name", "function_name"):
            add(out.exec, o.raw, o)
            break
