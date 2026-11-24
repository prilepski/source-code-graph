"""Combine the token scanner and sqlfluff, and decide how much each reference is trusted.

Evidence rule (initial values, to be calibrated on the adjudicated gold set in tests/tsql-eval/gold):

  found by both                                  parser   1.0
  found by sqlfluff only                         parser   0.9
  scanner only, in a batch sqlfluff parsed clean regex    0.6    (the parser looked and did not see it: suspect)
  scanner only, batch degraded / not parsed      regex    0.8    (no second opinion available)
  anything found inside dynamic-SQL text         regex    0.6 at most
Definitions, columns, foreign keys and trigger/history links come from the structural DDL parse of the scanner: parser, 1.0
(0.7 when the file ends inside an unterminated comment or string).
"""
from __future__ import annotations

from . import fluff
from .facts import BatchInfo, FileFacts, Ref
from .preprocess import Script

CONF_BOTH, CONF_PARSER_ONLY, CONF_SCAN_CONTRADICTED, CONF_SCAN_UNCONFIRMED, CONF_DYNAMIC = 1.0, 0.9, 0.6, 0.8, 0.6
CONF_STRUCTURE, CONF_STRUCTURE_UNCLEAN = 1.0, 0.7


def apply_parser(facts: FileFacts, script: Script, text: str, use_parser: bool, cap_bytes: int) -> None:
    lines = text.split("\n")
    structural = {p[-1].casefold() for p in facts.ddl_names if p} | {d.parts[-1].casefold() for d in facts.definitions}
    for idx, b in enumerate(script.batches):
        facts.batches.append(BatchInfo(idx, b.start_line))
    if not use_parser or not fluff.available():
        for bi in facts.batches:
            bi.parse = "unavailable"
        return
    if facts.size > cap_bytes:
        for bi in facts.batches:
            bi.parse, bi.note = "skipped_size", f"larger than {cap_bytes // 1024} KB"
        return
    for idx, b in enumerate(script.batches):
        fb = fluff.parse_batch("\n".join(lines[b.start_line - 1:b.end_line or len(lines)]))
        bi = facts.batches[idx]
        bi.parse, bi.note = ("degraded" if fb.degraded else "ok"), fb.error
        seen = set()
        for r in facts.refs:
            if r.batch != idx:
                continue
            name = r.parts[-1].casefold()
            seen.add(name)
            if name in fb.names():
                r.engine = "both"
        owner = next((i for i, d in enumerate(facts.definitions) if d.batch == idx and d.kind in ("proc", "func", "trigger", "view")), None)
        if owner is None:
            owner = next((i for i, d in enumerate(facts.definitions) if d.batch == idx and d.kind == "table"), None)
        for kind, bucket in (("write", fb.write), ("exec", fb.exec), ("read", fb.read)):
            for name, (parts, line) in bucket.items():
                if name in seen or name in structural or any(name == s for s in seen):
                    continue
                seen.add(name)
                ln = b.start_line + line - 1
                snippet = lines[ln - 1].strip()[:160] if 0 < ln <= len(lines) else ""
                facts.refs.append(Ref(kind, parts, ln, idx, owner, snippet, False, len(parts) == 1, False, "fluff", None))


def evidence(ref: Ref, parse: str, lex_clean: bool = True) -> tuple[str, float]:
    """(evidence_class, confidence) of a reference given how its batch was parsed."""
    if ref.engine == "both":
        cls, conf = "parser", CONF_BOTH
    elif ref.engine == "fluff":
        cls, conf = "parser", CONF_PARSER_ONLY
    elif parse == "ok":
        cls, conf = "regex", CONF_SCAN_CONTRADICTED
    else:
        cls, conf = "regex", CONF_SCAN_UNCONFIRMED
    if ref.dynamic:
        cls, conf = "regex", min(conf, CONF_DYNAMIC)
    if not lex_clean:
        conf = min(conf, 0.5)
    return cls, conf


def structure_confidence(lex_clean: bool) -> float:
    return CONF_STRUCTURE if lex_clean else CONF_STRUCTURE_UNCLEAN
