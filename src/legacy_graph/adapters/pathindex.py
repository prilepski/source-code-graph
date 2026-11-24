"""Case-insensitive, glob-aware lookup of repository-relative paths.

Project files are written on Windows, where `..\\Common\\Foo.csproj` matches `common/Foo.csproj`; on Linux and macOS
checkouts the case on disk differs. Resolution therefore compares case-insensitively and returns the path as on disk
(the form used in file IDs). Paths that escape the repository, are absolute, or contain MSBuild variables are reported
as such instead of guessed.
"""
from __future__ import annotations

import bisect
import posixpath
import re
from collections.abc import Iterable

_WILD = re.compile(r"[*?]")
_ABS = re.compile(r"^([A-Za-z]:|/|\\\\)")
_VAR = re.compile(r"[$@%]\(")


def glob_to_regex(pattern: str) -> re.Pattern:
    """MSBuild-style glob (already lower-cased, forward slashes): `**` crosses directories, `*` and `?` do not."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


class PathIndex:
    def __init__(self, paths: Iterable[str]):
        self.by_lower: dict[str, str] = {}
        self.case_collisions: list[tuple[str, str]] = []
        for p in sorted(set(paths)):
            low = p.lower()
            if low in self.by_lower:
                self.case_collisions.append((self.by_lower[low], p))
            else:
                self.by_lower[low] = p
        self._lowers = sorted(self.by_lower)

    def __len__(self) -> int:
        return len(self.by_lower)

    def __contains__(self, path: str) -> bool:
        return path.lower() in self.by_lower

    def paths(self) -> list[str]:
        return [self.by_lower[k] for k in self._lowers]

    def exact(self, path: str) -> str | None:
        return self.by_lower.get(path.lower())

    def _under(self, prefix: str) -> list[str]:
        lo = bisect.bisect_left(self._lowers, prefix)
        hi = bisect.bisect_left(self._lowers, prefix + "\uffff")
        return self._lowers[lo:hi]

    def match(self, pattern: str) -> list[str]:
        """Paths matching a repository-relative glob, case-insensitively, in sorted order."""
        pat = pattern.lower()
        m = _WILD.search(pat)
        prefix = pat[:m.start()].rsplit("/", 1)[0] + "/" if m and "/" in pat[:m.start()] else ""
        rx = glob_to_regex(pat)
        return [self.by_lower[k] for k in self._under(prefix) if rx.match(k)]

    def resolve(self, base_dir: str, include: str) -> tuple[list[str], str | None]:
        """Resolve an `Include`-style path relative to `base_dir`. Returns (paths, problem); problem is None, "variable",
        "outside" (absolute or escaping the repository) or "missing"."""
        inc = include.strip().replace("\\", "/")
        if not inc:
            return [], "missing"
        if _VAR.search(inc):
            return [], "variable"
        if _ABS.match(include.strip()):
            return [], "outside"
        joined = posixpath.normpath(posixpath.join(base_dir, inc)) if base_dir else posixpath.normpath(inc)
        if joined == ".." or joined.startswith("../"):
            return [], "outside"
        if _WILD.search(joined):
            found = self.match(joined)
            return found, None if found else "missing"
        hit = self.exact(joined)
        return ([hit], None) if hit else ([], "missing")
