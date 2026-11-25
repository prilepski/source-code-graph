"""`theme.json`: node and edge styles generated from `schema/` (design doc 9.6), so a new label or relationship type in the schema gets a style
without touching the frontend.

Every label and every relationship type in the schema gets an entry. The technology (and so the colour) of a label comes from its id prefix; a label whose
prefix is not known here falls into "Other" and still gets a style. Edge categories come from the relationship name; `LIKELY_*` and every `llm_only`
type is dashed. Colours are chosen to stay readable on light and dark canvases (the page sets the canvas colour; labels carry their own outline).
"""
from __future__ import annotations

from .. import SCHEMA_VERSION
from ..schema_def import Schema, load_schema

# technology -> (colour, id prefixes)
TECHNOLOGIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "Structure": ("#64748b", ("repo", "solution", "project", "assembly", "file")),
    "SQL": ("#2f7fc1", ("sqldb", "sqltable", "sqlcol", "sqlview", "sqlproc", "sqlfunc", "sqltrigger")),
    ".NET": ("#7c4dbd", ("dotnet",)),
    "JavaScript": ("#b8860b", ("js",)),
    "ASP / VB6 / COM": ("#c2410c", ("vb6", "vbs", "vbproc", "asp", "aspinc", "com")),
    "iBATIS / XML / services": ("#0f8a6d", ("ibatis", "service", "svc", "xsd", "xslt")),
    "Config / scripts / pipelines": ("#8a6d3b", ("config", "script", "template", "pipeline")),
}
OTHER = ("Other", "#6b7280")

SHAPES = {"Repository": "round-tag", "Solution": "round-tag", "Project": "round-tag", "Database": "barrel", "Table": "barrel", "View": "barrel",
          "Column": "rectangle", "File": "rectangle", "StoredProcedure": "round-rectangle", "Function": "round-rectangle", "Trigger": "round-rectangle",
          "IbatisStatement": "round-hexagon", "AspPage": "round-pentagon", "Service": "diamond", "ServiceOperation": "diamond", "ComComponent": "diamond"}
DEFAULT_SHAPE = "ellipse"

# category -> (colour, relationship types)
EDGE_CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "structure": ("#94a3b8", ("CONTAINS", "MEMBER_OF_PROJECT", "PART_OF_SOLUTION", "HAS_COLUMN")),
    "build": ("#a78b5a", ("REFERENCES_PROJECT", "REFERENCES_ASSEMBLY", "TARGETS_FRAMEWORK", "BUILDS", "GENERATES")),
    "code": ("#6d5bd0", ("CALLS", "INHERITS", "IMPLEMENTS", "IMPORTS", "INCLUDES", "INSTANTIATES", "USES_TYPE")),
    "data": ("#1d7fb8", ("READS", "WRITES", "EXECUTES", "DEPENDS_ON", "FOREIGN_KEY_TO")),
    "mapping": ("#12906f", ("MAPS_TO", "CONFIGURED_BY", "EXPOSES", "CONSUMES")),
}
LIKELY_COLOUR = "#d97706"
OTHER_EDGE = ("other", "#6b7280")


def _technology(prefix: str) -> tuple[str, str]:
    for tech, (colour, prefixes) in TECHNOLOGIES.items():
        if prefix in prefixes:
            return tech, colour
    return OTHER


def _edge_category(rel: str) -> tuple[str, str]:
    for cat, (colour, rels) in EDGE_CATEGORIES.items():
        if rel in rels:
            return cat, colour
    return OTHER_EDGE


def build_theme(schema: Schema | None = None) -> dict:
    sch = schema or load_schema()
    nodes = {}
    for label, spec in sorted(sch.labels.items()):
        tech, colour = _technology(spec["prefix"])
        nodes[label] = {"technology": tech, "color": colour, "shape": SHAPES.get(label, DEFAULT_SHAPE), "prefix": spec["prefix"],
                        "description": spec.get("description", "")}
    edges = {}
    for rel, r in sorted(sch.rels.items()):
        likely = r.llm_only or rel.startswith("LIKELY_")
        cat, colour = _edge_category(rel)
        edges[rel] = {"category": "likely" if likely else cat, "color": LIKELY_COLOUR if likely else colour, "style": "dashed" if likely else "solid",
                      "llm_only": r.llm_only}
    technologies = {t: {"color": c} for t, (c, _) in TECHNOLOGIES.items()}
    technologies[OTHER[0]] = {"color": OTHER[1]}
    return {"theme_version": 1, "schema_version": SCHEMA_VERSION, "generated_from": ["schema/node-types.yaml", "schema/edge-types.yaml"],
            "nodes": nodes, "edges": edges, "technologies": technologies,
            "fallback": {"node": {"technology": OTHER[0], "color": OTHER[1], "shape": DEFAULT_SHAPE},
                         "edge": {"category": OTHER_EDGE[0], "color": OTHER_EDGE[1], "style": "solid"}}}
