"""Trust filters (design doc 9.4), implemented once for the SQL path and the in-memory graph.

* `min_confidence` (default 0.8): edges below it are ignored.
* `evidence_classes` (default: every class except `llm`): only these kinds of evidence are followed.
* `include_vendor` (default false): nodes whose origin is `vendor` are neither returned nor traversed through.
  `origins` lists the allowed origins explicitly and overrides it (for example `["first-party"]` also drops generated and demo code).
* `include_likely` (default false): `LIKELY_*` relationships (LLM-derived or low-confidence) are ignored; with it, `llm` evidence is allowed.

A node the caller names explicitly is always allowed as a starting point, whatever its origin; its neighbours are filtered.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from .errors import QueryError

DEFAULT_MIN_CONFIDENCE = 0.8
LIKELY_PREFIX = "LIKELY_"


@dataclass(frozen=True)
class TrustFilter:
    min_confidence: float = DEFAULT_MIN_CONFIDENCE
    evidence_classes: tuple[str, ...] | None = None
    include_vendor: bool = False
    include_likely: bool = False
    origins: tuple[str, ...] | None = None

    @classmethod
    def from_args(cls, args: Mapping | None) -> "TrustFilter":
        """Build from tool arguments (missing keys mean the default); rejects values of the wrong type or range."""
        a = dict(args or {})
        mc = a.get("min_confidence", DEFAULT_MIN_CONFIDENCE)
        if isinstance(mc, bool) or not isinstance(mc, (int, float)) or not 0 <= mc <= 1:
            raise QueryError(f"min_confidence must be a number between 0 and 1, got {mc!r}")
        out: dict = {}
        for key in ("evidence_classes", "origins"):
            v = a.get(key)
            if v is not None:
                if not isinstance(v, (list, tuple)) or not all(isinstance(x, str) for x in v):
                    raise QueryError(f"{key} must be a list of strings, got {v!r}")
                out[key] = tuple(sorted(set(v)))
        for key in ("include_vendor", "include_likely"):
            v = a.get(key, False)
            if not isinstance(v, bool):
                raise QueryError(f"{key} must be true or false, got {v!r}")
            out[key] = v
        return cls(float(mc), **out)

    def validate(self, evidence_classes: Collection[str], origins: Collection[str]) -> None:
        bad = [x for x in (self.evidence_classes or ()) if x not in evidence_classes]
        if bad:
            raise QueryError(f"unknown evidence class {bad}; this database has {sorted(evidence_classes)}")
        bad = [x for x in (self.origins or ()) if x not in origins]
        if bad:
            raise QueryError(f"unknown origin {bad}; this database has {sorted(origins)}")

    def allowed_evidence(self, known: Collection[str]) -> list[str]:
        if self.evidence_classes is not None:
            return sorted(x for x in self.evidence_classes if x in known)
        return sorted(x for x in known if x != "llm" or self.include_likely)

    def allowed_origins(self, known: Collection[str]) -> list[str]:
        if self.origins is not None:
            return sorted(x for x in self.origins if x in known)
        return sorted(x for x in known if x != "vendor" or self.include_vendor)

    def rel_allowed(self, rel: str) -> bool:
        return self.include_likely or not rel.startswith(LIKELY_PREFIX)

    def applied(self, evidence_classes: Collection[str], origins: Collection[str]) -> dict:
        """What was actually applied, for the result envelope."""
        return {"min_confidence": self.min_confidence,
                "evidence_classes": self.allowed_evidence(evidence_classes),
                "origins": self.allowed_origins(origins),
                "include_vendor": self.include_vendor, "include_likely": self.include_likely}
