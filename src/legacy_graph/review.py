"""Classification review pack: a human-readable report for the team that owns a repository.

The classification rules are generic; whether they fit a given repository is a judgement only its owners can make. This
report puts the evidence for that judgement in one page: what each origin contains, which rules fired and which never did,
where the code is concentrated, and the first-party files that look like vendor or generated code.
It is deterministic (no timestamps, seeded sampling) so a re-run on the same checkout gives the same page.
"""
from __future__ import annotations

import random
import re
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

from .classifier import ClassificationResult, FileInfo, default_rules
from .output import atomic_write_text

HEAD_BYTES = 2048
MAX_HEAD_READS = 50_000
HEAD_EXTENSIONS = {".js", ".jsm", ".css", ".ts", ".cs", ".vb", ".asp", ".aspx", ".ascx", ".cls", ".bas", ".htm", ".html"}
LICENSE_MARKERS = ("mit license", "apache license", "gnu general public", "gnu lesser", "bsd license", "licensed under",
                   "permission is hereby granted", "@license", "/*!", "all rights reserved")
VERSIONED_NAME = re.compile(r"[-._]v?\d+\.\d+(\.\d+)*([-._][a-z0-9]+)?\.(js|css|jsm)$")
BUILD_DIRS = {"bin", "obj", "debug", "release", "packages", "node_modules"}
MINIFIED_LINE = 1500
SAMPLE_PER_ORIGIN = 15
TOP_DIRS = 20
LARGEST = 25
LISTED = 30


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _group(path: str) -> str:
    parts = PurePosixPath(path).parts[:-1]
    return "/".join(parts[:2]) if parts else "(root)"


def _suspects(files: list[FileInfo], repo_path: Path | None) -> list[dict]:
    """First-party files that look like vendor or generated code, with the reasons."""
    out = []
    reads = 0
    for f in files:
        if f.origin != "first-party":
            continue
        why = []
        if VERSIONED_NAME.search(f.path.lower()):
            why.append("version number in the file name")
        if repo_path is not None and f.ext in HEAD_EXTENSIONS and reads < MAX_HEAD_READS:
            reads += 1
            try:
                with open(repo_path / f.path, "rb") as fh:
                    head = fh.read(HEAD_BYTES).decode("utf-8", "ignore")
            except OSError:
                head = ""
            low = head.lower()
            m = next((x for x in LICENSE_MARKERS if x in low), None)
            if m:
                why.append(f"header contains '{m}'")
            if f.ext in {".js", ".css", ".jsm"} and max((len(x) for x in head.split("\n")), default=0) >= MINIFIED_LINE:
                why.append("very long first line (minified?)")
        if why:
            out.append({"path": f.path, "size": f.size, "why": why})
    return sorted(out, key=lambda s: (-len(s["why"]), -s["size"], s["path"]))


def build_review(repo: str, result: ClassificationResult, repo_path: Path | None = None, rules: dict | None = None,
                 user_rules: list[dict] | None = None) -> dict:
    rules = rules or default_rules()
    files = result.files
    by_origin = defaultdict(lambda: {"files": 0, "bytes": 0})
    for f in files:
        by_origin[f.origin]["files"] += 1
        by_origin[f.origin]["bytes"] += f.size

    used = Counter(f.reason for f in files)
    unused = {
        "vendor directory names": [d for d in rules["vendor"]["dir_names"] if f"directory '{d.lower()}'" not in used],
        "vendor file-name patterns": [g for g in rules["vendor"]["name_globs"] if f"file name matches {g.lower()}" not in used],
        "generated file-name patterns": [g for g in rules["generated"]["name_globs"] if f"file name matches {g.lower()}" not in used],
        "generated header markers": [m for m in rules["generated"]["header_markers"] if f"header contains '{m.lower()}'" not in used],
        "demo directory names": [d for d in rules["demo"]["dir_names"] if f"directory '{d.lower()}'" not in used],
    }
    reason_counts: dict[str, list[tuple[str, int]]] = {}
    for origin in sorted(by_origin):
        c = Counter(f.reason for f in files if f.origin == origin)
        reason_counts[origin] = c.most_common(15)

    dirs: dict[str, Counter] = defaultdict(Counter)
    dir_bytes: Counter = Counter()
    for f in files:
        g = _group(f.path)
        dirs[g][f.origin] += 1
        if f.origin == "first-party":
            dir_bytes[g] += f.size
    top_dirs = sorted(dirs.items(), key=lambda kv: (-kv[1].get("first-party", 0), kv[0]))[:TOP_DIRS]

    fp = [f for f in files if f.origin == "first-party"]
    largest = sorted(fp, key=lambda f: (-f.size, f.path))[:LARGEST]
    ext_fp = Counter(f.ext or "(none)" for f in fp)

    build_dirs = [f for f in files if BUILD_DIRS & {p.lower() for p in PurePosixPath(f.path).parts[:-1]}
                  and f.origin == "first-party"]

    rng = random.Random(f"review:{repo}")
    samples = {}
    for origin in sorted(by_origin):
        pool = sorted((f for f in files if f.origin == origin), key=lambda f: f.path)
        samples[origin] = [{"path": f.path, "reason": f.reason} for f in rng.sample(pool, min(SAMPLE_PER_ORIGIN, len(pool)))]
        samples[origin].sort(key=lambda s: s["path"])

    suspects = _suspects(files, repo_path)
    return {
        "repo": repo, "files": len(files), "binary_skipped": result.binary_skipped, "unreadable": len(result.unreadable),
        "by_origin": {o: dict(v) for o, v in sorted(by_origin.items())},
        "reason_counts": reason_counts,
        "unused_rules": {k: v for k, v in unused.items() if v},
        "user_rules": user_rules or [],
        "top_dirs": [{"dir": d, "first_party_bytes": dir_bytes[d], "counts": dict(c)} for d, c in top_dirs],
        "largest_first_party": [{"path": f.path, "size": f.size} for f in largest],
        "first_party_extensions": ext_fp.most_common(15),
        "build_output_dirs": {"first_party_files": len(build_dirs), "examples": sorted(f.path for f in build_dirs)[:10]},
        "suspects": {"count": len(suspects), "listed": suspects[:LISTED]},
        "samples": samples,
    }


def render(r: dict) -> str:
    o = r["by_origin"]
    out = [f"# Classification review: {r['repo']}", "",
           "Every file is labelled first-party, vendor, generated or demo by generic rules. Only the owners of this repository can "
           "say whether those labels are right. This page is the evidence; the questions are at the end.", "",
           "## 1. What the rules decided", "", "| origin | files | size |", "|---|---:|---:|"]
    for k, v in o.items():
        out.append(f"| {k} | {v['files']:,} | {_size(v['bytes'])} |")
    out += ["", f"Binary files skipped (counted, no node): {r['binary_skipped']:,}. Unreadable files: {r['unreadable']:,}.", ""]
    if r["user_rules"]:
        out += ["Rules from your configuration (applied first):", ""] + [f"- `{u['path_glob']}` → {u['origin']}" for u in r["user_rules"]] + [""]
    out += ["## 2. Why: the rules that fired", ""]
    if all(o == "first-party" for o in r["reason_counts"]):
        out += ["No file was labelled vendor, generated or demo. If you expect some, the rules do not fit this repository.", ""]
    for origin, rc in r["reason_counts"].items():
        if origin == "first-party":
            continue
        out += [f"**{origin}**", ""] + [f"- {n:,} × {reason}" for reason, n in rc] + [""]
    out += ["## 3. Rules that never fired", "",
            "A rule that never matches is harmless, but a vendor library that your repository actually uses and that no rule names "
            "is a gap. Compare with what you know is vendored.", ""]
    if r["unused_rules"]:
        for k, v in r["unused_rules"].items():
            out.append(f"- {k}: {', '.join(f'`{x}`' for x in v)}")
    else:
        out.append("- every rule matched at least one file")
    out += ["", "## 4. Where the first-party code is", "",
            "| directory | first-party | vendor | generated | demo | first-party size |", "|---|---:|---:|---:|---:|---:|"]
    for d in r["top_dirs"]:
        c = d["counts"]
        out.append(f"| `{d['dir']}` | {c.get('first-party', 0):,} | {c.get('vendor', 0):,} | {c.get('generated', 0):,} | "
                   f"{c.get('demo', 0):,} | {_size(d['first_party_bytes'])} |")
    out += ["", "First-party extensions: " + ", ".join(f"`{e}` {n:,}" for e, n in r["first_party_extensions"]), "",
            f"## 5. Largest first-party files (top {len(r['largest_first_party'])})", "",
            "Very large files are often generated or vendored.", ""]
    out += [f"- `{x['path']}` ({_size(x['size'])})" for x in r["largest_first_party"]]
    s = r["suspects"]
    out += ["", f"## 6. First-party files that look like vendor or generated code ({s['count']:,})", "",
            "Version numbers in the name, license banners, or a minified-looking first line. "
            f"Showing {len(s['listed'])}.", ""]
    out += [f"- `{x['path']}` ({_size(x['size'])}): {'; '.join(x['why'])}" for x in s["listed"]] or ["- none found"]
    b = r["build_output_dirs"]
    out += ["", "## 7. Build output that may be committed", "",
            f"{b['first_party_files']:,} first-party files sit under directories named bin, obj, debug, release, packages or node_modules "
            "(only matters when the directory name is not already a vendor rule)."]
    out += [f"- `{p}`" for p in b["examples"]]
    out += ["", "## 8. Random samples per origin", "", "Open a few of each and ask: is this label right?", ""]
    for origin, items in r["samples"].items():
        out += [f"**{origin}**", ""] + [f"- `{i['path']}` ({i['reason']})" for i in items] + [""]
    out += ["## 9. Questions for the team", "",
            "1. **Vendor:** is every vendor file really third-party, and is any third-party library you ship still labelled first-party (sections 5 and 6)?",
            "2. **Generated:** do the generated-file rules match what your generators produce (CodeSmith, T4, designers, service proxies)? "
            "Is generated output committed at all?",
            "3. **Demo:** are the `demo`/`sample`/`example` directories throw-away code, or real code that must be in the graph?",
            "4. **Build output:** should any of section 7 be ignored (`classification.ignore_globs`)?",
            "5. **Anything missing:** which directory in section 4 do you consider out of scope?",
            "",
            "Fixes go in the configuration file, not in the code: `classification.rules` takes `{origin, path_glob, reason}` entries "
            "and `classification.ignore_globs` excludes paths entirely. Re-run the build and compare this page.", ""]
    return "\n".join(out)


def write_review(reports_dir: Path, repo: str, result: ClassificationResult, repo_path: Path | None = None,
                 rules: dict | None = None, user_rules: list[dict] | None = None) -> Path:
    path = reports_dir / f"classification-review-{repo}.md"
    atomic_write_text(path, render(build_review(repo, result, repo_path, rules, user_rules)))
    return path
