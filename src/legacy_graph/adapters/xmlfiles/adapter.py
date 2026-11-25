"""xml adapter driver.

    python -I -m legacy_graph.adapters.xmlfiles --repo-name NAME --repo-path DIR --out DIR [--files-from nodes.jsonl]

Reads `.xml`, `.config`, `.xsd`, `.xsl`, `.xslt`, `.wsdl`, `.asmx` and `.svc` files (not vendor files). Each file is classified by its root element,
not by its name: a SQL map is any file whose root is `sqlMap` or `mapper`. Pure Python; nothing is executed or fetched; entity
declarations are refused (see msbuild.parse_xml). A file that does not parse is an error record, never a guess.
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import sys
from pathlib import Path

from ...jsonl import write_jsonl
from ... import ids
from ..msbuild import XmlError, parse_xml
from . import appconfig, contracts, ibatis
from .base import Builder

EXTS = {".xml", ".config", ".xsd", ".xsl", ".xslt", ".wsdl", ".asmx", ".svc"}
SKIP_DIRS = {".git", ".svn", ".hg", ".vs", "node_modules", "bin", "obj"}
MAX_XML = 20 * 1024 * 1024


def load_files(repo_path: Path, files_from: Path | None) -> tuple[list[str], dict[str, str], bool]:
    if files_from is not None:
        origins: dict[str, str] = {}
        with open(files_from, encoding="utf-8") as f:
            for line in f:
                rec = json.loads(line)
                if rec.get("label") == "File":
                    origins[rec["props"]["path"]] = rec.get("origin", "first-party")
        return sorted(origins), origins, True
    paths = []
    for cur, dirs, files in os.walk(repo_path, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fn in files:
            ap = Path(cur) / fn
            if not ap.is_symlink():
                paths.append(ap.relative_to(repo_path).as_posix())
    return sorted(paths), {}, False


def run(repo: str, repo_path: Path, out: Path, files_from: Path | None = None) -> dict:
    paths, origins, known = load_files(repo_path, files_from)
    b = Builder(repo, repo_path, paths, origins, known)
    todo = [p for p in paths if posixpath.splitext(p)[1].lower() in EXTS and origins.get(p) != "vendor"]
    maps: list[tuple[str, object]] = []
    configs: list[tuple[str, object]] = []
    others: list[tuple[str, object]] = []
    aliases: dict[str, str] = {}
    for path in todo:
        ext = posixpath.splitext(path)[1].lower()
        text = b.read(path)
        if text is None:
            continue
        if ext in (".asmx", ".svc"):
            contracts.process_endpoint(b, path, text)
            continue
        if ext in (".xml", ".config", ".xsd", ".xsl", ".xslt", ".wsdl") and len(text) > MAX_XML:
            b.error(path, "file is larger than 20 MB, skipped")
            continue
        try:
            root = parse_xml(text.lstrip("﻿").encode("utf-8") if text.lstrip().startswith("<?xml") is False else
                             _as_utf8(text))
        except XmlError as e:
            b.error(path, f"not parsed: {e}", getattr(e, "line", None))
            b.count("unparsed_files")
            continue
        if ibatis.is_map(root):
            ibatis.collect_aliases(root, aliases)
            maps.append((path, root))
        elif ibatis.is_config(root):
            ibatis.collect_aliases(root, aliases)
            configs.append((path, root))
        else:
            others.append((path, root))
    # configurations first: they give the maps their database hint
    hints: dict[str, str] = {}
    for path, root in configs:
        for target, hint in ibatis.process_config(b, path, root, aliases).items():
            if hint:
                hints[target] = hint if hints.get(target, hint) == hint else ""
    for path, root in maps:
        ibatis.process_map(b, path, root, aliases, hints.get(path) or None)
    for path, root in others:
        if contracts.is_xsd(root):
            contracts.process_xsd(b, path, root)
        elif contracts.is_wsdl(root):
            contracts.process_wsdl(b, path, root)
        elif contracts.is_xslt(root):
            contracts.process_xslt(b, path, root)
        elif appconfig.is_app_config(root):
            appconfig.process(b, path, root)
        else:
            b.count("other_xml_files")
    out.mkdir(parents=True, exist_ok=True)
    write_jsonl(out / "nodes.jsonl", sorted(b.nodes.values(), key=lambda n: n["id"]))
    write_jsonl(out / "edges.jsonl", sorted(b.edges.values(), key=lambda e: (e["rel"], e["from"], e["to"])))
    write_jsonl(out / "errors.jsonl", b.errors)
    write_jsonl(out / "unresolved.jsonl", b.unresolved)
    stats = {**dict(sorted(b.stats.items())), "nodes": len(b.nodes), "edges": len(b.edges), "errors": len(b.errors),
             "unresolved": len(b.unresolved), "files_read": len(todo)}
    (out / "stats.json").write_text(json.dumps(stats, indent=2, sort_keys=True), encoding="utf-8", newline="\n")
    return stats


def _as_utf8(text: str) -> bytes:
    """The XML declaration may name an encoding other than UTF-8; the text is already decoded, so drop the declaration's claim."""
    return re.sub(r'^(\s*<\?xml[^>]*?)\s+encoding\s*=\s*(?:"[^"]*"|\'[^\']*\')', r"\1", text.lstrip("﻿"), count=1).encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xml")
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files-from", help="the classifier's nodes.jsonl for this repository")
    a = ap.parse_args(argv)
    ff = Path(a.files_from) if a.files_from and Path(a.files_from).is_file() else None
    try:
        stats = run(a.repo_name, Path(a.repo_path), Path(a.out), ff)
    except (OSError, ids.IdError, json.JSONDecodeError) as e:
        print(f"xml: {e}", file=sys.stderr)
        return 2
    print(f"xml {a.repo_name}: " + ", ".join(f"{v} {k}" for k, v in stats.items() if k in ("files_read", "nodes", "edges", "errors", "unresolved")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
