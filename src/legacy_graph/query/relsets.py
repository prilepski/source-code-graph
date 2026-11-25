"""Which relationship types each task-shaped tool follows by default. Every tool also takes an explicit `rels` list that overrides them,
and every result states the set that was used (`rels_used`)."""
from __future__ import annotations

CALL_RELS = ("CALLS", "EXECUTES", "INSTANTIATES")
DEPENDENCY_RELS = ("REFERENCES_PROJECT", "REFERENCES_ASSEMBLY", "TARGETS_FRAMEWORK", "DEPENDS_ON", "CONSUMES", "IMPORTS")
# Code and data flow. Followed backwards by impact_of (who is affected by a change), forwards-or-backwards by trace_path.
# Deliberately excludes structure (CONTAINS, MEMBER_OF_PROJECT, PART_OF_SOLUTION, HAS_COLUMN) and project-level references: following those
# would make "everything in the solution" look affected by any change.
FLOW_RELS = ("CALLS", "EXECUTES", "INSTANTIATES", "READS", "WRITES", "MAPS_TO", "DEPENDS_ON", "FOREIGN_KEY_TO", "USES_TYPE",
             "INHERITS", "IMPLEMENTS", "CONSUMES", "CONFIGURED_BY")
ACCESS_RELS = ("READS", "WRITES")
# Going up from a reader or writer of data to the code that triggers it. READS counts only when it reads a view.
ASCENT_RELS = ("CALLS", "EXECUTES", "MAPS_TO", "READS")
IBATIS_TARGET_RELS = ("MAPS_TO", "READS", "WRITES", "EXECUTES")
MEMBER_RELS = ("CONTAINS", "HAS_COLUMN")
MEMBER_LABELS = ("DotnetType", "JsClass", "Vb6Class", "Table", "View")
LIKELY = {"CALLS": "LIKELY_CALLS", "DEPENDS_ON": "LIKELY_DEPENDS_ON"}


def with_likely(rels: tuple[str, ...], include_likely: bool) -> tuple[str, ...]:
    if not include_likely:
        return rels
    return rels + tuple(LIKELY[r] for r in rels if r in LIKELY)
