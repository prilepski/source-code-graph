"""Output directory layout (design doc section 4.2). The tool writes only inside `output.dir`."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

MARKER = ".codegraph-output"


class OutputError(RuntimeError):
    pass


@dataclass(frozen=True)
class Layout:
    root: Path

    @property
    def marker(self) -> Path: return self.root / MARKER
    @property
    def manifest(self) -> Path: return self.root / "manifest.json"
    @property
    def db_dir(self) -> Path: return self.root / "db"
    @property
    def db(self) -> Path: return self.db_dir / "codegraph.sqlite"
    @property
    def reports(self) -> Path: return self.root / "reports"
    @property
    def work(self) -> Path: return self.root / "work"
    @property
    def cache(self) -> Path: return self.work / "cache"            # survives rebuilds: file hash cache, adapter result cache
    @property
    def viewer(self) -> Path: return self.root / "viewer"
    @property
    def mcp(self) -> Path: return self.root / "mcp"

    def generated_dirs(self) -> list[Path]:
        """Directories this tool owns and recreates on every build (viewer/ and mcp/ are written by their own phases).
        work/ is cleaned except for work/cache."""
        return [self.db_dir, self.reports]


def prepare(root: Path) -> Layout:
    """Create the output directory, or accept an existing one only if it is empty or carries our marker."""
    root = Path(root)
    if root.exists() and not root.is_dir():
        raise OutputError(f"output path exists and is not a directory: {root}")
    layout = Layout(root)
    if root.exists():
        entries = [e for e in os.listdir(root)]
        if entries and not layout.marker.exists():
            raise OutputError(
                f"refusing to write into non-empty directory {root}: it has no {MARKER} marker, so it was not created by this tool. "
                f"Use an empty or new directory, or create the marker file yourself if you are sure.")
    else:
        root.mkdir(parents=True)
    if not layout.marker.exists():
        layout.marker.write_text(json.dumps({"tool": "legacy-graph", "marker_version": 1}) + "\n", encoding="utf-8")
    return layout


def _rm_readonly(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _in_use(path: Path, e: OSError) -> OutputError:
    return OutputError(f"cannot remove {path}: {e.strerror or e}. If a file in it is open in another program (a database browser, "
                       f"the MCP server, a viewer), close it and run the build again.")


def rmtree(path: Path) -> None:
    """Remove a directory tree, also when it contains read-only files (Windows). `onerror` is deprecated since 3.12.
    A file that is open elsewhere (Windows cannot delete it) is reported as an OutputError, not a traceback."""
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_rm_readonly)
        else:
            shutil.rmtree(path, onerror=_rm_readonly)
    except OSError as e:
        raise _in_use(path, e) from None


def clean_work(layout: Layout) -> None:
    """Remove intermediate files under work/, keeping work/cache."""
    if not layout.work.exists():
        return
    for child in layout.work.iterdir():
        if child == layout.cache:
            continue
        if child.is_dir():
            rmtree(child)
        else:
            child.unlink()


def clean_generated(layout: Layout) -> None:
    for d in layout.generated_dirs():
        if d.exists():
            rmtree(d)
    clean_work(layout)
    for f in (layout.manifest,):
        if f.exists():
            try:
                f.unlink()
            except OSError as e:
                raise _in_use(f, e) from None


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)
