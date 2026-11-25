"""Errors the query library raises. Each one carries a message an agent can act on; none carries a stack trace or a secret."""
from __future__ import annotations


class QueryError(ValueError):
    """The request is wrong (bad argument, wrong node kind, unknown cursor). Reported to the caller as status "error"."""


class DatabaseError(RuntimeError):
    """The database cannot be used (missing, not ours, unsupported schema version)."""


class Unresolved(Exception):
    """A name did not resolve to exactly one node. `status` is "not_found" or "ambiguous"; `candidates` are node summaries."""

    def __init__(self, status: str, text: str, candidates: list[dict] | None = None, notes: list[str] | None = None):
        self.status, self.text, self.candidates, self.notes = status, text, candidates or [], notes or []
        super().__init__(f"{text!r}: {status}")
