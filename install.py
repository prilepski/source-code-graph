#!/usr/bin/env python3
"""Install legacy-graph and the tools it needs. Standard library only; run it with Python 3.10 or newer.

    python install.py                     create .venv and install legacy-graph with only what `legacy-graph build` needs (production)
    python install.py --dev               also install requirements-dev.txt: test and benchmark tools (some are not permissively licensed)
    python install.py --with-codegraph    also install the pinned codegraph (needs Node.js and npm)
    python install.py --with-antlr        also install the pinned ANTLR tool (needs Java) and its Python runtime
    python install.py --with-tsql-parser  also install sqlfluff (optional T-SQL parser; brings two MPL-2.0 dependencies)
    python install.py --check             only report what is installed and what is missing; change nothing
    python install.py --dry-run           print what would be done; change nothing

install.sh (macOS/Linux) and install.ps1 (Windows) call this script after making sure Python itself is present.
Everything downloaded is pinned in tools.lock.json and verified (SHA-256 for downloads, npm integrity hashes for npm
packages) before it is used. Nothing downloaded is executed during installation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent
LOCK_PATH = ROOT / "tools.lock.json"
EXIT_OK, EXIT_FAILED, EXIT_MISSING = 0, 1, 2


class InstallError(RuntimeError):
    pass


# ---------------------------------------------------------------- helpers
def parse_version(text: str) -> tuple[int, ...] | None:
    """First dotted number in `text` ('Python 3.12.1' -> (3, 12, 1); 'openjdk version "17.0.2"' -> (17, 0, 2);
    old Java '1.8.0_292' -> (8, 0, 292))."""
    m = re.search(r"(\d+(?:[._]\d+)*)", text)
    if not m:
        return None
    parts = tuple(int(p) for p in re.split(r"[._]", m.group(1)))
    return parts[1:] if parts[0] == 1 and len(parts) > 1 and "openjdk" not in text.lower() and parts[1] <= 8 else parts


def version_at_least(found: tuple[int, ...] | None, minimum: str) -> bool:
    need = tuple(int(p) for p in minimum.split("."))
    return found is not None and found[: len(need)] >= need


def load_lock(path: Path = LOCK_PATH) -> dict:
    lock = json.loads(path.read_text(encoding="utf-8"))
    a = lock["antlr"]
    if not a["url"].startswith("https://"):
        raise InstallError("tools.lock.json: the ANTLR download URL must be https")
    if not re.fullmatch(r"[0-9a-f]{64}", a["sha256"]):
        raise InstallError("tools.lock.json: antlr.sha256 must be a 64-character hex digest")
    if not a["python_runtime"].endswith("==" + a["version"]):
        raise InstallError("tools.lock.json: the ANTLR Python runtime version must equal the tool version")
    return lock


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def fetch_verified(url: str, dest: Path, sha256: str, size: int | None = None, opener: Callable = urllib.request.urlopen) -> None:
    """Download `url` to `dest` only if it matches the pinned checksum (and size). The file is written next to `dest`,
    verified, then moved into place; a mismatch deletes it and raises. Never executes anything."""
    if not url.startswith("https://"):
        raise InstallError(f"refusing to download over a non-https URL: {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    try:
        with opener(url, timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        got = sha256_of(tmp)
        if got != sha256 or (size is not None and tmp.stat().st_size != size):
            raise InstallError(f"checksum mismatch for {url}: expected sha256 {sha256}, got {got}. The file was discarded.")
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()


def run(argv: list[str], cwd: Path | None = None, capture: bool = False, timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, capture_output=capture, text=True, timeout=timeout)


def tool_version(argv: list[str]) -> tuple[tuple[int, ...] | None, str]:
    """Run `argv` and return (parsed version, first line of output). (None, reason) if it cannot run."""
    try:
        p = run(argv, capture=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)
    out = (p.stdout + p.stderr).strip()
    if p.returncode != 0:
        return None, out.splitlines()[0] if out else f"exit code {p.returncode}"
    return parse_version(out), out.splitlines()[0] if out else ""


def venv_python(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


# ---------------------------------------------------------------- component checks
@dataclass
class Check:
    name: str
    state: str            # ok | missing | todo | skip
    detail: str = ""
    required: bool = False  # a missing required component stops the installation

    def line(self) -> str:
        return f"  [{self.state:<7}] {self.name}" + (f": {self.detail}" if self.detail else "")


def check_python(lock: dict) -> Check:
    ok = version_at_least(sys.version_info[:3], lock["minimum"]["python"])
    d = f"{sys.version.split()[0]} at {sys.executable}"
    return Check("Python", "ok" if ok else "missing", d if ok else f"{d}; version {lock['minimum']['python']} or newer is required", required=True)


def check_venv_module() -> Check:
    try:
        import ensurepip, venv  # noqa: F401,E401
    except ImportError as e:
        return Check("venv and pip support", "missing", f"{e}. On Debian/Ubuntu install the python3-venv package", required=True)
    return Check("venv and pip support", "ok", required=True)


def check_sqlite_fts5() -> Check:
    import sqlite3
    try:
        sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE t USING fts5(x)")
    except sqlite3.OperationalError as e:
        return Check("SQLite with FTS5", "missing", f"SQLite {sqlite3.sqlite_version} has no FTS5 ({e}); use a different Python build", required=True)
    return Check("SQLite with FTS5", "ok", f"SQLite {sqlite3.sqlite_version}", required=True)


def check_node(lock: dict, needed: bool) -> list[Check]:
    node_v, node_d = tool_version(["node", "--version"])
    npm = shutil.which("npm")
    need = lock["minimum"]["node"]
    if node_v is None:
        return [Check("Node.js", "missing" if needed else "skip", f"not found; version {need} or newer is needed for codegraph (https://nodejs.org)", required=needed)]
    ok = version_at_least(node_v, need) and npm is not None
    return [Check("Node.js and npm", "ok" if ok else "missing", f"node {node_d}, npm {'found' if npm else 'NOT found'}" + ("" if ok else f"; need node {need}+ and npm"), required=needed)]


def check_java(lock: dict, needed: bool) -> Check:
    v, d = tool_version(["java", "-version"])
    need = lock["minimum"]["java"]
    if v is None:
        return Check("Java", "missing" if needed else "skip", f"not found ({d}); version {need} or newer is needed for ANTLR", required=needed)
    ok = version_at_least(v, need)
    return Check("Java", "ok" if ok else "missing", d if ok else f"{d}; version {need} or newer is needed for ANTLR", required=needed)


def gather_checks(args: argparse.Namespace, lock: dict) -> list[Check]:
    venv_dir = Path(args.venv)
    checks = [check_python(lock), check_venv_module(), check_sqlite_fts5()]
    if shutil.which("git") is None:
        checks.append(Check("git", "skip", "not found (only needed to clone repositories and record commit ids)"))
    py = venv_python(venv_dir)
    if py.exists():
        p = run([str(py), "-c", "import legacy_graph, sys; print(legacy_graph.__version__)"], capture=True)
        checks.append(Check("legacy-graph in " + str(venv_dir), "ok" if p.returncode == 0 else "todo",
                            f"version {p.stdout.strip()}" if p.returncode == 0 else "virtual environment exists but legacy-graph is not installed"))
    else:
        checks.append(Check("virtual environment " + str(venv_dir), "todo", "will be created"))
    checks += check_node(lock, args.with_codegraph)
    checks.append(check_java(lock, args.with_antlr))
    a = lock["antlr"]
    jar = ROOT / "tools" / "antlr" / a["file"]
    if args.with_antlr or jar.exists():
        ok = jar.exists() and sha256_of(jar) == a["sha256"]
        checks.append(Check(f"ANTLR {a['version']}", "ok" if ok else "todo", str(jar) if ok else "not installed (or checksum differs); --with-antlr installs it"))
    cg_dir = ROOT / lock["codegraph"]["directory"]
    if args.with_codegraph or (cg_dir / "node_modules").exists():
        ok = (cg_dir / "node_modules" / "@colbymchenry" / "codegraph").exists()
        checks.append(Check(f"codegraph {lock['codegraph']['version']}", "ok" if ok else "todo", str(cg_dir) if ok else "not installed; --with-codegraph installs it"))
    return checks


# ---------------------------------------------------------------- plan
@dataclass
class Step:
    name: str
    argv: list[str] | None = None
    cwd: Path | None = None
    func: Callable[[], None] | None = None


def build_plan(args: argparse.Namespace, lock: dict) -> list[Step]:
    venv_dir = Path(args.venv)
    py = venv_python(venv_dir)
    steps: list[Step] = []
    if not py.exists():
        steps.append(Step(f"create virtual environment {venv_dir}", [sys.executable, "-m", "venv", str(venv_dir)]))
    pip = [str(py), "-m", "pip", "--disable-pip-version-check"]
    steps.append(Step("upgrade pip", pip + ["install", "--upgrade", "pip", "-q"]))
    install = pip + ["install", "-e", f"{ROOT}[tsql-parser]" if getattr(args, "with_tsql_parser", False) else str(ROOT)]
    if args.dev:
        install += ["-r", str(ROOT / "requirements-dev.txt")]
    steps.append(Step("install legacy-graph" + (" with development and test dependencies (requirements-dev.txt)" if args.dev else " (production dependencies only)"), install))
    if args.with_antlr:
        a = lock["antlr"]
        jar = ROOT / "tools" / "antlr" / a["file"]
        steps.append(Step(f"download ANTLR {a['version']} (checksum-verified, not executed)",
                          func=lambda: fetch_verified(a["url"], jar, a["sha256"], a["size"]) if not (jar.exists() and sha256_of(jar) == a["sha256"]) else None))
        steps.append(Step("install the ANTLR Python runtime", pip + ["install", a["python_runtime"]]))
    if args.with_codegraph:
        npm = shutil.which("npm") or "npm"
        steps.append(Step(f"install codegraph {lock['codegraph']['version']} with npm ci (lockfile integrity, install scripts disabled)",
                          [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=ROOT / lock["codegraph"]["directory"]))
    return steps


def verify(args: argparse.Namespace, lock: dict) -> list[str]:
    """Post-install checks. Returns problems; tool smoke tests are warnings, not failures."""
    py = venv_python(Path(args.venv))
    problems = []
    p = run([str(py), "-m", "legacy_graph", "--version"], capture=True)
    if p.returncode != 0:
        problems.append(f"`legacy-graph --version` failed: {(p.stderr or p.stdout).strip()[:200]}")
    else:
        print(f"  verified: {p.stdout.strip()}")
    return problems


def tool_warnings(args: argparse.Namespace, lock: dict) -> list[str]:
    warns = []
    if args.with_antlr:
        jar = ROOT / "tools" / "antlr" / lock["antlr"]["file"]
        v, d = tool_version(["java", "-jar", str(jar)])        # prints the ANTLR banner and exits
        print(f"  ANTLR: {d}")
        if v is None:
            warns.append(f"ANTLR installed but `java -jar {jar}` did not run: {d}")
    if args.with_codegraph:
        npm = shutil.which("npm") or "npm"
        p = run([npm, "exec", "--no", "--", "codegraph", "--version"], cwd=ROOT / lock["codegraph"]["directory"], capture=True, timeout=120)
        print(f"  codegraph: {(p.stdout or p.stderr).strip().splitlines()[0] if (p.stdout or p.stderr).strip() else 'no output'}")
        if p.returncode != 0:
            warns.append("codegraph is installed but `codegraph --version` failed: " + (p.stderr or p.stdout).strip()[:200])
    return warns


# ---------------------------------------------------------------- main
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Install legacy-graph and its tools.", formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n\n", 1)[1] if __doc__ else "")
    ap.add_argument("--venv", default=str(ROOT / ".venv"), help="virtual environment directory (default: .venv)")
    ap.add_argument("--dev", action="store_true",
                    help="also install requirements-dev.txt (pytest, the T-SQL parser bake-off and spike tools; includes packages under MPL-2.0). "
                         "Never part of a production install")
    ap.add_argument("--with-codegraph", action="store_true", help="also install the pinned codegraph (Node.js and npm required)")
    ap.add_argument("--with-antlr", action="store_true", help="also install the pinned ANTLR tool and Python runtime (Java required)")
    ap.add_argument("--with-tsql-parser", action="store_true",
                    help="also install sqlfluff for parser-confirmed T-SQL evidence (MIT, but it pulls in two MPL-2.0 packages, pathspec and tqdm)")
    ap.add_argument("--check", action="store_true", help="report what is installed and what is missing; change nothing")
    ap.add_argument("--dry-run", action="store_true", help="print the steps without running them")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        lock = load_lock()
    except (OSError, ValueError, KeyError, InstallError) as e:
        print(f"cannot read tools.lock.json: {e}", file=sys.stderr)
        return EXIT_FAILED
    checks = gather_checks(args, lock)
    print("Environment:")
    for c in checks:
        print(c.line())
    blocking = [c for c in checks if c.required and c.state == "missing"]
    if blocking:
        print("\nMissing prerequisites: " + ", ".join(c.name for c in blocking) + ". Install them (install.sh / install.ps1 can do this for you) and run again.", file=sys.stderr)
        return EXIT_MISSING
    if args.check:
        print("\nAll prerequisites are present; `python install.py` can proceed.")
        return EXIT_OK
    steps = build_plan(args, lock)
    print("\n" + ("Plan (dry run):" if args.dry_run else "Installing:"))
    for i, s in enumerate(steps, 1):
        print(f" {i}. {s.name}")
        if s.argv:
            print("      " + " ".join(f'"{a}"' if " " in a else a for a in s.argv) + (f"   (in {s.cwd})" if s.cwd else ""))
        if args.dry_run:
            continue
        try:
            if s.func:
                s.func()
            else:
                p = run(s.argv, cwd=s.cwd)
                if p.returncode != 0:
                    raise InstallError(f"step failed with exit code {p.returncode}: {s.name}")
        except (InstallError, OSError, subprocess.SubprocessError) as e:
            print(f"\ninstall failed: {e}", file=sys.stderr)
            return EXIT_FAILED
    if args.dry_run:
        return EXIT_OK
    problems = verify(args, lock)
    warns = tool_warnings(args, lock)
    for w in warns:
        print(f"  warning: {w}", file=sys.stderr)
    if problems:
        print("\nverification failed:\n  " + "\n  ".join(problems), file=sys.stderr)
        return EXIT_FAILED
    act = r".venv\Scripts\activate" if os.name == "nt" else "source .venv/bin/activate"
    print(f"\nDone. Activate the environment with `{act}`, then run `legacy-graph --help`.")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
