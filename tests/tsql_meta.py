"""Metamorphic helpers for the T-SQL scanner: re-render SQL from its tokens in ways that must not change what is extracted.

Transformations (each preserves the meaning of the script):
  tight      one space between tokens, GO and directives on their own lines (all original layout and comments dropped)
  comments   block comments between every token and a line comment every seventh token (GO lines are left alone)
  upper      keywords and names in upper case (names are compared case-insensitively)
  lower      the same in lower case
  shuffle    batches in reverse order (only valid for scripts without USE and without SQLCMD directives)
`signature(facts)` is what must stay equal: definitions (with columns and keys), references with their owner by name, includes,
variables. Line numbers and snippets are excluded because layout changes them.
"""
from __future__ import annotations

from legacy_graph.adapters.tsql.lexer import Tok, tokenize
from legacy_graph.adapters.tsql.preprocess import split_script
from legacy_graph.adapters.tsql.scanner import scan_script


def _tok_text(t: Tok) -> str:
    if t.kind == "string":
        return "'" + t.text.replace("'", "''") + "'"
    if t.kind == "bracket":
        return "[" + t.text.replace("]", "]]") + "]"
    if t.kind == "dquote":
        return '"' + t.text.replace('"', '""') + '"'
    return t.text


def render(text: str, style: str) -> str | None:
    """Re-render `text`, or None when it does not lex cleanly (an open string or comment cannot be re-rendered faithfully)."""
    toks, clean = tokenize(text)
    if not clean:
        return None
    if style == "shuffle":
        s = split_script(text)
        if s.variables or s.includes or any(t.kind == "word" and t.text.upper() == "USE" for b in s.batches for t in b.tokens[:1]):
            return None
        return "\nGO\n".join(render_tokens(b.tokens, "tight") for b in reversed(s.batches)) + "\n"
    return render_tokens(toks, style)


def render_tokens(toks: list[Tok], style: str) -> str:
    out: list[str] = []
    for n, t in enumerate(toks):
        is_go = t.kind == "word" and t.bol and t.text.upper() == "GO"
        if t.kind == "cmd" or is_go:
            out.append("\n" + t.text + "\n")
            continue
        piece = _tok_text(t)
        if style == "upper" and t.kind == "word":
            piece = piece.upper()
        elif style == "lower" and t.kind == "word":
            piece = piece.lower()
        glue_left = t.kind == "punct" and t.text == "."
        glue_right = n + 1 < len(toks) and toks[n + 1].kind == "punct" and toks[n + 1].text == "."
        sep = "" if glue_left or (out and out[-1].endswith(".")) else " "
        out.append(sep + piece)
        if style == "comments" and not glue_right and not glue_left:
            out.append(" /* c */ ")
            if n % 7 == 6:
                out.append(" -- c\n")
    return "".join(out) + "\n"


def signature(facts) -> dict:
    def cf(parts):
        return tuple(p.casefold() for p in parts) if parts else None

    owners = {i: ".".join(cf(d.parts)) for i, d in enumerate(facts.definitions)}
    defs = sorted(((d.kind, cf(d.parts), tuple((c.name.casefold(), (c.data_type or "").replace(" ", "").casefold(), c.nullable, c.identity,
                                                 c.computed, c.primary_key) for c in d.columns),
                   tuple((tuple(x.casefold() for x in fk.columns), cf(fk.ref), tuple(x.casefold() for x in fk.ref_columns)) for fk in d.foreign_keys),
                   cf(d.trigger_table), cf(d.history_table), cf(d.synonym_for), d.other,
                   tuple(sorted((k, str(v).replace(" ", "").casefold()) for k, v in d.props.items())))
                  for d in facts.definitions), key=repr)
    refs = sorted(((r.kind, cf(r.parts), owners.get(r.owner), r.maybe_alias, r.dynamic, r.unresolved_var) for r in facts.refs), key=repr)
    alters = sorted(((cf(t), tuple(x.casefold() for x in fk.columns), cf(fk.ref)) for t, fk in facts.alter_foreign_keys), key=repr)
    return {"defs": defs, "refs": refs, "alters": alters, "ddl": sorted((cf(x) for x in facts.ddl_names), key=repr),
            "includes": sorted(i[0] for i in facts.includes), "vars": sorted(facts.variables.items()),
            "dynamic": (facts.dynamic_sites, facts.dynamic_literal_sites)}


def scan(text: str):
    return scan_script("f.sql", text, split_script(text), {})


STYLES = ("tight", "comments", "upper", "lower", "shuffle")


def check(text: str) -> list[str]:
    """Names of the styles whose result differs from the original's (empty list = the scanner is invariant)."""
    base = signature(scan(text))
    bad = []
    for style in STYLES:
        r = render(text, style)
        if r is None:
            continue
        got = signature(scan(r))
        if style == "shuffle":
            got = {k: (sorted(v, key=repr) if k in ("defs", "refs", "alters", "ddl") else v) for k, v in got.items()}
        if got != base:
            bad.append(style)
    return bad
