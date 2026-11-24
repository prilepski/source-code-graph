"""Graph schema: node labels, relationship types and their allowed endpoints (loaded from packaged YAML)."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources

import yaml


class SchemaError(ValueError):
    pass


@dataclass(frozen=True)
class RelType:
    name: str
    from_labels: frozenset[str]     # empty frozenset is never used; "*" is expanded to all labels
    to_labels: frozenset[str]
    llm_only: bool = False


@dataclass(frozen=True)
class Schema:
    version: int
    origins: tuple[str, ...]
    labels: dict[str, dict] = field(default_factory=dict)          # label -> {prefix, required_props, description}
    evidence_classes: tuple[str, ...] = ()
    rels: dict[str, RelType] = field(default_factory=dict)

    def prefix(self, label: str) -> str:
        return self.labels[label]["prefix"]

    def required_props(self, label: str) -> list[str]:
        return list(self.labels[label].get("required_props", []))

    def endpoints_allowed(self, rel: str, from_label: str, to_label: str) -> bool:
        r = self.rels[rel]
        return from_label in r.from_labels and to_label in r.to_labels


def _read(name: str) -> dict:
    text = resources.files("legacy_graph").joinpath("schema", name).read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _expand(items: list[str], groups: dict[str, list[str]], labels: set[str], where: str) -> frozenset[str]:
    out: set[str] = set()
    for it in items:
        if it == "*":
            out |= labels
        elif it in groups:
            out |= set(groups[it])
        elif it in labels:
            out.add(it)
        else:
            raise SchemaError(f"{where}: unknown label or group '{it}'")
    unknown = out - labels
    if unknown:
        raise SchemaError(f"{where}: unknown labels {sorted(unknown)}")
    return frozenset(out)


@lru_cache(maxsize=1)
def load_schema() -> Schema:
    n, e = _read("node-types.yaml"), _read("edge-types.yaml")
    if n.get("version") != e.get("version"):
        raise SchemaError("node-types.yaml and edge-types.yaml have different versions")
    labels = n["labels"]
    for name, spec in labels.items():
        if not spec.get("prefix"):
            raise SchemaError(f"label {name}: missing id prefix")
    label_set = set(labels)
    groups = e.get("groups", {})
    rels = {}
    for name, spec in e["rels"].items():
        rels[name] = RelType(
            name,
            _expand(spec["from"], groups, label_set, f"{name}.from"),
            _expand(spec["to"], groups, label_set, f"{name}.to"),
            bool(spec.get("llm_only", False)),
        )
        if name.startswith("LIKELY_") != rels[name].llm_only:
            raise SchemaError(f"{name}: LIKELY_* types, and only they, must be llm_only")
    return Schema(int(n["version"]), tuple(n["origins"]), labels, tuple(e["evidence_classes"]), rels)
