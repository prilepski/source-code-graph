"""web adapter driver.

    python -I -m legacy_graph.adapters.web --repo-name NAME --repo-path DIR --out DIR [--files-from nodes.jsonl] [--projects-from DIR] [--include-vendor]

Reads `.aspx`, `.ascx`, `.master`, `.cshtml`, `.vbhtml`, `.htm`, `.html`, `.xhtml`, `.htc`, `.css`, `.less` and `.scss`. Files the classifier called `vendor` are not read
(a jQuery or Bootstrap file's own references are noise; the first-party page that pulls it in still gets its edge): `--include-vendor` reads them anyway, which is how
the vendor-noise numbers are measured. Pure Python; nothing is executed, fetched or evaluated; a file that cannot be read or parsed is an error record.
"""
from __future__ import annotations

import argparse
import json
import posixpath
import sys
from pathlib import Path

from ... import ids
from ..driver import MAX_SOURCE_BYTES, Builder, load_files, load_members, write_outputs
from ..refs import Resolver
from . import markup, razor, styles
from .emit import Emitter

PRODUCER = "web@1.0"
WEBFORMS = {".aspx", ".ascx", ".master"}
RAZOR = {".cshtml", ".vbhtml"}
HTML = {".htm", ".html", ".xhtml", ".htc"}
STYLES = {".css", ".less", ".scss"}
EXTS = WEBFORMS | RAZOR | HTML | STYLES
# Hostile or accidental input: files and pages larger than this are reported, not parsed
MAX_LINES = 400_000


def run(repo: str, repo_path: Path, out: Path, files_from: Path | None = None, projects_from: Path | None = None,
        include_vendor: bool = False) -> dict:
    paths, origins, known = load_files(repo_path, files_from)
    b = Builder(repo, repo_path, paths, origins, known, PRODUCER)
    rs = Resolver(paths, load_members(projects_from, repo))
    em = Emitter(b, rs)
    todo = []
    vendor_skipped = 0
    for p in paths:
        ext = posixpath.splitext(p)[1].lower()
        if ext not in EXTS:
            continue
        if origins.get(p) == "vendor" and not include_vendor:
            vendor_skipped += 1
            b.count(f"vendor_skipped{ext}")
            continue
        todo.append(p)
    for path in todo:
        ext = posixpath.splitext(path)[1].lower()
        try:
            size = (repo_path / path).stat().st_size
        except OSError as e:
            b.error(path, f"cannot read: {e.strerror or e}")
            continue
        if size > MAX_SOURCE_BYTES:
            b.error(path, f"file is larger than {MAX_SOURCE_BYTES // (1024 * 1024)} MB, skipped")
            b.count("oversized_files")
            continue
        text = b.read(path)
        if text is None:
            continue
        text = markup.normalize(text)
        lines = text.split("\n")
        if len(lines) > MAX_LINES:
            b.error(path, f"file has more than {MAX_LINES} lines, skipped")
            continue
        b.count(f"files{ext}")
        try:
            if ext in WEBFORMS:
                markup.scan_webforms(em, path, text, lines)
            elif ext in RAZOR:
                razor.scan_razor(em, path, text, lines)
            elif ext in HTML:
                markup.scan_tags(em, path, text, lines)
            else:
                styles.scan_styles(em, path, text, lines)
        except (ValueError, AssertionError, RecursionError, IndexError) as e:
            b.error(path, f"not parsed: {type(e).__name__}: {str(e)[:150]}")
            b.count("unparsed_files")
    stats = {"files_read": len(todo), "vendor_files_skipped": vendor_skipped, "include_vendor": include_vendor,
             "external_hosts": dict(em.hosts.most_common(20)), "missing_samples": em.missing_samples}
    return write_outputs(b, out, stats)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="web")
    ap.add_argument("--repo-name", required=True)
    ap.add_argument("--repo-path", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files-from", help="the classifier's nodes.jsonl for this repository")
    ap.add_argument("--projects-from", help="the project-build adapter's output directory for this repository")
    ap.add_argument("--include-vendor", action="store_true", help="read vendor files too (measurement only)")
    a = ap.parse_args(argv)
    ff = Path(a.files_from) if a.files_from and Path(a.files_from).is_file() else None
    pf = Path(a.projects_from) if a.projects_from else None
    try:
        stats = run(a.repo_name, Path(a.repo_path), Path(a.out), ff, pf, a.include_vendor)
    except (OSError, ids.IdError, json.JSONDecodeError) as e:
        print(f"web: {e}", file=sys.stderr)
        return 2
    print(f"web {a.repo_name}: " + ", ".join(f"{v} {k}" for k, v in stats.items() if k in ("files_read", "nodes", "edges", "errors", "unresolved")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
