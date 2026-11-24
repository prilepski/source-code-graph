"""A stand-in for the codegraph executable, run by the adapter tests as `python fake_codegraph.py init -y <dir>`.

It records what it was given (environment, working directory, staged files, .gitignore) into the file named by $FAKE_CG_LOG and builds a
tiny codegraph database for the staged files: one class and one method per .cs/.vb/.js file, each method calling the next file's method.
$FAKE_CG_MODE: ok (default) | fail (exit 3) | sleep | nodb (exit 0 without a database) | skip (do not register the first file in `files`).
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("1.6.2")
    sys.exit(0)
mode = os.environ.get("FAKE_CG_MODE", "ok")
if mode == "fail":
    print("boom: simulated codegraph failure", file=sys.stderr)
    sys.exit(3)
if mode == "sleep":
    time.sleep(60)
stage = Path(args[2])
keys = ["CODEGRAPH_TELEMETRY", "DO_NOT_TRACK", "CODEGRAPH_NO_DAEMON", "CODEGRAPH_NO_WATCH", "CODEGRAPH_NO_UPDATE_CHECK", "HOME", "USERPROFILE",
        "CODEGRAPH_DIR", "CODEGRAPH_INSTALL_DIR", "CI"]
files = sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file())
gi = (stage / ".gitignore")
Path(os.environ["FAKE_CG_LOG"]).write_text(json.dumps({
    "argv": args, "cwd": os.getcwd(), "env": {k: os.environ.get(k) for k in keys}, "files": files,
    "gitignore": gi.read_text() if gi.exists() else None}), encoding="utf-8")
if mode == "nodb":
    sys.exit(0)
sys.path.insert(0, os.environ["FAKE_CG_TESTS"])
from codegraph_db import Db  # noqa: E402

d = Db()
prev = None
for i, rel in enumerate(f for f in files if f.lower().endswith((".cs", ".vb", ".js"))):
    lang = {"cs": "csharp", "vb": "vbnet", "js": "javascript"}[rel.rsplit(".", 1)[1].lower()]
    f = d.n(f"f{i}", "file", rel, rel, 1, lang)
    c = d.n(f"c{i}", "class", f"Ns{i}::T{i}", rel, 2, lang)
    m = d.n(f"m{i}", "method", f"Ns{i}::T{i}::Run", rel, 3, lang, name="Run")
    d.e(f, c, "contains")
    d.e(c, m, "contains")
    if prev:
        d.e(prev, m, "calls", 3, 0.9, "exact-match", "Run")
    prev = m
if mode == "skip" and d.files:
    d.files.pop(next(iter(d.files)))
d.write(stage / ".codegraph" / "codegraph.db")
