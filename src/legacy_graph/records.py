"""Validation of JSONL node and edge records (design doc section 5.1).

Node:  {"type":"node","id","label","props":{"name",...},"file","line","origin","producer"}
Edge:  {"type":"edge","rel","from","to","evidence":{"file","line","snippet"},"evidence_class","confidence",
        "producer" [,"model","prompt_version"]}

`file` values are repository-qualified (`<repo>/<path>`), like the path part of file IDs.
Validators return a list of human-readable problems (empty list = valid); they never raise.
"""
from __future__ import annotations

import re
from collections.abc import Collection

from .schema_def import Schema

PRODUCER_RE = re.compile(r"^[A-Za-z0-9_.-]+@[A-Za-z0-9_.+-]+$")        # name@version
NODE_KEYS = {"type", "id", "label", "props", "file", "line", "origin", "producer"}
EDGE_KEYS = {"type", "rel", "from", "to", "evidence", "evidence_class", "confidence", "producer", "model",
             "prompt_version"}
EVIDENCE_KEYS = {"file", "line", "snippet"}


def _bad_file(value, repos: Collection[str] | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        return "file must be a non-empty string"
    if "\\" in value or value.startswith("/") or ".." in value.split("/"):
        return f"file {value!r} must be a repository-qualified, forward-slash relative path"
    if repos is not None and value.split("/", 1)[0] not in repos:
        return f"file {value!r} does not start with a configured repository name"
    return None


def _bad_line(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return f"line must be a positive integer, got {value!r}"
    return None


def validate_node(rec: dict, schema: Schema, repos: Collection[str] | None = None) -> list[str]:
    errs: list[str] = []
    unknown = set(rec) - NODE_KEYS
    if unknown:
        errs.append(f"unknown keys {sorted(unknown)}")
    if rec.get("type") != "node":
        errs.append("type must be 'node'")
    label, nid = rec.get("label"), rec.get("id")
    if label not in schema.labels:
        errs.append(f"unknown label {label!r}")
    if not isinstance(nid, str) or not nid:
        errs.append("id must be a non-empty string")
    elif label in schema.labels:
        want = schema.prefix(label) + ":"
        if not nid.startswith(want) or len(nid) == len(want):
            errs.append(f"id {nid!r} must start with {want!r} for label {label}")
    props = rec.get("props")
    if not isinstance(props, dict):
        errs.append("props must be an object")
    else:
        if not isinstance(props.get("name"), str) or not props.get("name"):
            errs.append("props.name is required")
        if label in schema.labels:
            for p in schema.required_props(label):
                if p not in props:
                    errs.append(f"props.{p} is required for label {label}")
    origin = rec.get("origin", "first-party")
    if origin not in schema.origins:
        errs.append(f"origin must be one of {list(schema.origins)}, got {origin!r}")
    if not isinstance(rec.get("producer"), str) or not PRODUCER_RE.match(rec.get("producer") or ""):
        errs.append("producer must look like name@version")
    for e in (_bad_file(rec.get("file"), repos), _bad_line(rec.get("line"))):
        if e:
            errs.append(e)
    return errs


def validate_edge(rec: dict, schema: Schema, repos: Collection[str] | None = None) -> list[str]:
    errs: list[str] = []
    unknown = set(rec) - EDGE_KEYS
    if unknown:
        errs.append(f"unknown keys {sorted(unknown)}")
    if rec.get("type") != "edge":
        errs.append("type must be 'edge'")
    rel = rec.get("rel")
    if rel not in schema.rels:
        errs.append(f"unknown relationship type {rel!r}")
    for k in ("from", "to"):
        if not isinstance(rec.get(k), str) or not rec.get(k):
            errs.append(f"{k} must be a non-empty string")
    ec = rec.get("evidence_class")
    if ec not in schema.evidence_classes:
        errs.append(f"evidence_class must be one of {list(schema.evidence_classes)}, got {ec!r}")
    conf = rec.get("confidence")
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
        errs.append(f"confidence must be a number in [0, 1], got {conf!r}")
    if not isinstance(rec.get("producer"), str) or not PRODUCER_RE.match(rec.get("producer") or ""):
        errs.append("producer must look like name@version")
    if rel in schema.rels:
        if schema.rels[rel].llm_only and ec != "llm":
            errs.append(f"{rel} requires evidence_class 'llm'")
        if not schema.rels[rel].llm_only and ec == "llm":
            errs.append(f"evidence_class 'llm' is only allowed on LIKELY_* relationships, not {rel}")
    if ec == "llm":
        for k in ("model", "prompt_version"):
            if not rec.get(k):
                errs.append(f"{k} is required for llm evidence")
    ev = rec.get("evidence", {})
    if not isinstance(ev, dict):
        errs.append("evidence must be an object")
    else:
        extra = set(ev) - EVIDENCE_KEYS
        if extra:
            errs.append(f"unknown evidence keys {sorted(extra)}")
        for e in (_bad_file(ev.get("file"), repos), _bad_line(ev.get("line"))):
            if e:
                errs.append(e)
        if "snippet" in ev and not isinstance(ev["snippet"], str):
            errs.append("evidence.snippet must be a string")
    return errs
