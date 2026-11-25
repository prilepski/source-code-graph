"""install.py, install.sh and install.ps1."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location("install_script", ROOT / "install.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["install_script"] = mod
    spec.loader.exec_module(mod)
    return mod


inst = _load()


# ---------------- versions ----------------
@pytest.mark.parametrize("text,expected", [
    ("Python 3.12.1", (3, 12, 1)),
    ("v22.23.5", (22, 23, 5)),
    ('openjdk version "17.0.20.1" 2026-08-18', (17, 0, 20, 1)),
    ('java version "1.8.0_292"', (8, 0, 292)),
    ('openjdk version "11.0.2"', (11, 0, 2)),
    ("no digits here", None),
])
def test_parse_version(text, expected):
    assert inst.parse_version(text) == expected


@pytest.mark.parametrize("found,minimum,ok", [
    ((3, 12, 1), "3.10", True), ((3, 9, 6), "3.10", False), ((3, 10), "3.10", True), ((4, 0), "3.10", True),
    ((17, 0, 2), "11", True), ((8, 0, 292), "11", False), (None, "3.10", False), ((18,), "18", True), ((16, 20), "18", False),
])
def test_version_at_least(found, minimum, ok):
    assert inst.version_at_least(found, minimum) is ok


# ---------------- lock file and pins ----------------
def test_lock_file_is_valid_and_pins_are_consistent():
    lock = inst.load_lock()
    a = lock["antlr"]
    assert a["url"].startswith("https://") and len(a["sha256"]) == 64 and a["python_runtime"] == f"antlr4-python3-runtime=={a['version']}"
    assert a["version"] in a["url"] and a["file"].endswith(".jar")
    node = ROOT / lock["codegraph"]["directory"]
    pkg = json.loads((node / "package.json").read_text(encoding="utf-8"))
    assert pkg["dependencies"]["@colbymchenry/codegraph"] == lock["codegraph"]["version"]          # exact pin, no ^ or ~
    pl = json.loads((node / "package-lock.json").read_text(encoding="utf-8"))
    root_pkg = pl["packages"]["node_modules/@colbymchenry/codegraph"]
    assert root_pkg["version"] == lock["codegraph"]["version"] and root_pkg["integrity"].startswith("sha512-")
    assert all(p.get("integrity", "sha512-").startswith("sha512-") for k, p in pl["packages"].items() if k)
    assert not any(p.get("hasInstallScript") for p in pl["packages"].values())                      # nothing runs at install time


@pytest.mark.parametrize("mutate,needle", [
    (lambda l: l["antlr"].update(url="http://insecure.example/x.jar"), "https"),
    (lambda l: l["antlr"].update(sha256="abc"), "64-character"),
    (lambda l: l["antlr"].update(python_runtime="antlr4-python3-runtime==9.9.9"), "runtime version"),
])
def test_bad_lock_files_are_rejected(tmp_path, mutate, needle):
    lock = json.loads((ROOT / "tools.lock.json").read_text(encoding="utf-8"))
    mutate(lock)
    p = tmp_path / "lock.json"
    p.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(inst.InstallError, match=needle):
        inst.load_lock(p)


# ---------------- verified download ----------------
class FakeResponse(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): self.close()


def opener_for(data: bytes):
    return lambda url, timeout=None: FakeResponse(data)


def test_download_with_matching_checksum_is_moved_into_place(tmp_path):
    data = b"jar bytes"
    dest = tmp_path / "tools" / "x.jar"
    inst.fetch_verified("https://example.test/x.jar", dest, hashlib.sha256(data).hexdigest(), len(data), opener_for(data))
    assert dest.read_bytes() == data and [p.name for p in dest.parent.iterdir()] == ["x.jar"]


@pytest.mark.parametrize("data,size", [(b"tampered", None), (b"jar bytes", 3)])
def test_tampered_or_wrong_size_download_is_discarded(tmp_path, data, size):
    dest = tmp_path / "x.jar"
    dest.write_bytes(b"old good file")
    with pytest.raises(inst.InstallError, match="checksum mismatch"):
        inst.fetch_verified("https://example.test/x.jar", dest, hashlib.sha256(b"jar bytes").hexdigest(), size, opener_for(data))
    assert dest.read_bytes() == b"old good file" and [p.name for p in tmp_path.iterdir()] == ["x.jar"]    # nothing left behind


def test_non_https_download_is_refused_before_any_network_use(tmp_path):
    def boom(*a, **k):
        raise AssertionError("network must not be used")
    with pytest.raises(inst.InstallError, match="non-https"):
        inst.fetch_verified("http://example.test/x.jar", tmp_path / "x.jar", "0" * 64, None, boom)


# ---------------- plan ----------------
def ns(tmp_path, **over):
    d = dict(venv=str(tmp_path / "venv"), dev=False, with_codegraph=False, with_antlr=False, check=False, dry_run=False)
    d.update(over)
    return argparse.Namespace(**d)


def test_default_plan_is_production_only(tmp_path):
    steps = inst.build_plan(ns(tmp_path), inst.load_lock())
    text = [" ".join(s.argv or []) for s in steps]
    assert "-m venv" in text[0] and any(" -e " in t for t in text)
    assert not any("requirements-dev" in t for t in text)               # nothing outside pyproject.toml's dependencies by default
    assert not any("npm" in t or "antlr" in t for t in text)


def test_dev_adds_the_dev_requirements_and_an_existing_venv_is_not_recreated(tmp_path):
    py = inst.venv_python(tmp_path / "venv")
    py.parent.mkdir(parents=True)
    py.write_text("")
    steps = inst.build_plan(ns(tmp_path, dev=True), inst.load_lock())
    text = [" ".join(s.argv or []) for s in steps]
    assert not any("-m venv" in t for t in text) and any("requirements-dev.txt" in t for t in text)


def test_runtime_only_flag_no_longer_exists():
    with pytest.raises(SystemExit):
        inst.parse_args(["--runtime-only"])


def test_optional_components_add_their_steps(tmp_path):
    lock = inst.load_lock()
    steps = inst.build_plan(ns(tmp_path, with_codegraph=True, with_antlr=True), lock)
    names = " | ".join(s.name for s in steps)
    assert "ANTLR" in names and "codegraph" in names
    npm = next(s for s in steps if s.argv and "ci" in s.argv)
    assert "--ignore-scripts" in npm.argv and npm.cwd == ROOT / "tools" / "node"                   # lockfile + no install scripts
    runtime = next(s for s in steps if s.argv and any("antlr4-python3-runtime" in a for a in s.argv))
    assert lock["antlr"]["python_runtime"] in runtime.argv


# ---------------- check and dry-run never change anything ----------------
def test_check_mode_changes_nothing_and_reports_success(tmp_path, capsys):
    rc = inst.main(["--check", "--venv", str(tmp_path / "venv")])
    out = capsys.readouterr().out
    assert rc == 0 and "All prerequisites are present" in out and "will be created" in out
    assert not (tmp_path / "venv").exists()


def test_check_mode_fails_with_exit_2_when_a_requested_tool_is_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(inst, "tool_version", lambda argv: (None, "not found"))
    monkeypatch.setattr(inst.shutil, "which", lambda name: None)
    rc = inst.main(["--check", "--with-codegraph", "--with-antlr", "--venv", str(tmp_path / "venv")])
    err = capsys.readouterr().err
    assert rc == inst.EXIT_MISSING and "Node.js" in err and "Java" in err


def test_missing_optional_tools_do_not_block_a_default_install(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(inst, "tool_version", lambda argv: (None, "not found"))
    monkeypatch.setattr(inst.shutil, "which", lambda name: None)
    assert inst.main(["--check", "--venv", str(tmp_path / "venv")]) == 0


def test_the_package_is_installed_without_extras(tmp_path):
    plain = [s for s in inst.build_plan(ns(tmp_path), inst.load_lock()) if s.argv and "-e" in s.argv][0].argv
    assert plain[plain.index("-e") + 1] == str(inst.ROOT)             # sqlfluff is a core dependency now; there is no extra to ask for


def test_dry_run_prints_the_plan_and_creates_nothing(tmp_path, capsys):
    rc = inst.main(["--dry-run", "--with-codegraph", "--with-antlr", "--venv", str(tmp_path / "venv")])
    out = capsys.readouterr().out
    assert rc == 0 and "Plan (dry run)" in out and "npm" in out and not (tmp_path / "venv").exists()
    assert not (ROOT / "tools" / "antlr").exists() or not any((ROOT / "tools" / "antlr").glob("*.part"))


# ---------------- a real installation (creates a virtual environment and uses the network for pip) ----------------
@pytest.mark.installer
def test_real_default_install_into_a_temporary_venv_has_exactly_the_documented_dependencies(tmp_path, capsys):
    venv = tmp_path / "venv"
    rc = inst.main(["--venv", str(venv)])
    out = capsys.readouterr()
    assert rc == 0, out.out + out.err
    py = inst.venv_python(venv)
    assert py.exists() and "verified: legacy-graph" in out.out
    p = subprocess.run([str(py), "-m", "legacy_graph", "--version"], capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.startswith("legacy-graph ")
    frozen = subprocess.run([str(py), "-m", "pip", "freeze"], capture_output=True, text=True).stdout.lower()
    # sqlfluff is a core dependency; it brings pathspec and tqdm (MPL-2.0, listed in THIRD_PARTY_NOTICES.md) and, as its own hard requirement, pytest
    assert all(name in frozen for name in ("sqlfluff", "pathspec", "tqdm", "pyyaml", "numpy"))
    assert not any(name in frozen for name in ("scipy", "networkx", "igraph"))
    # the second run is idempotent
    assert inst.main(["--venv", str(venv)]) == 0


# ---------------- the bootstrap scripts ----------------
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell script")
def test_install_sh_has_valid_syntax_and_check_mode_succeeds():
    sh = ROOT / "install.sh"
    assert subprocess.run(["sh", "-n", str(sh)]).returncode == 0
    p = subprocess.run(["sh", str(sh), "--check", "--python", sys.executable], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "Python:" in p.stdout and "All prerequisites are present" in p.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell script")
def test_install_sh_refuses_an_unusable_python_without_installing_anything():
    p = subprocess.run(["sh", str(ROOT / "install.sh"), "--check", "--python", "/definitely/not/python"], capture_output=True, text=True, timeout=60)
    assert p.returncode == 2 and "NOT FOUND" in p.stdout and "nothing was installed" in p.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell script")
def test_install_sh_help():
    p = subprocess.run(["sh", str(ROOT / "install.sh"), "--help"], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0 and "--check" in p.stdout and "--with-antlr" in p.stdout


@pytest.mark.parametrize("exe", ["powershell", "pwsh"])
def test_install_ps1_check_mode(exe):
    path = shutil.which(exe)
    if not path:
        pytest.skip(f"{exe} is not installed")
    p = subprocess.run([path, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1"), "-Check", "-Python", sys.executable],
                       capture_output=True, text=True, timeout=180)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "Python:" in p.stdout and "All prerequisites are present" in p.stdout


@pytest.mark.parametrize("exe", ["powershell", "pwsh"])
def test_install_ps1_reports_an_unusable_python(exe):
    path = shutil.which(exe)
    if not path:
        pytest.skip(f"{exe} is not installed")
    p = subprocess.run([path, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1"), "-Check", "-Python", "definitely-not-python"],
                       capture_output=True, text=True, timeout=180)
    assert p.returncode == 2 and "NOT FOUND" in p.stdout
