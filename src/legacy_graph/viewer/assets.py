"""The static frontend: where it lives in the package, and copying it into `<output.dir>/viewer/` (at build, and again on `serve`).

Only inside `output.dir`, and only when that directory carries the tool's marker. Files are written only when their content changed (a viewer that is being
served keeps working), through a temporary name and `os.replace`. `theme.json` is generated from the schema; it is not part of the package data.
"""
from __future__ import annotations

import hashlib
import json
import os
from importlib import resources
from pathlib import Path

from ..output import MARKER, OutputError
from .theme import build_theme

THEME_FILE = "theme.json"


def web_root() -> Path:
    """The packaged frontend directory (a real directory: the package is installed from a wheel or in editable mode)."""
    return Path(str(resources.files("legacy_graph").joinpath("viewer", "web")))


def bundle_files() -> dict[str, bytes]:
    """Every file of the packaged frontend, keyed by its path relative to the viewer directory (forward slashes)."""
    root = web_root()
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith("."):
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    if not out:
        raise OutputError(f"the packaged viewer files are missing ({root}); reinstall legacy-graph")
    out[THEME_FILE] = (json.dumps(build_theme(), indent=2, sort_keys=True) + "\n").encode("utf-8")
    return out


def _write_if_changed(path: Path, data: bytes) -> bool:
    try:
        if path.is_file() and path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    try:
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        # Windows cannot replace a file another process has open (a server answering a request): fine when it already holds the new content.
        if path.is_file() and path.read_bytes() == data:
            return False
        raise
    return True


def install_viewer(out_dir: Path | str) -> list[str]:
    """Copy the frontend into `<out_dir>/viewer/`, remove files of an older bundle that are no longer part of it, and return the relative paths written.
    Refuses a directory that was not created by this tool."""
    root = Path(out_dir)
    if not (root / MARKER).is_file():
        raise OutputError(f"{root} has no {MARKER} marker: it is not an output directory of this tool, so the viewer is not copied into it")
    dest = root / "viewer"
    files = bundle_files()
    written = []
    for rel, data in files.items():
        if _write_if_changed(dest / rel, data):
            written.append(rel)
    if dest.is_dir():
        for p in sorted(dest.rglob("*"), reverse=True):
            if p.is_file() and p.relative_to(dest).as_posix() not in files and not p.name.endswith(".tmp"):
                p.unlink(missing_ok=True)
                written.append("-" + p.relative_to(dest).as_posix())
            elif p.is_dir() and not any(p.iterdir()):
                p.rmdir()
    return written


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
