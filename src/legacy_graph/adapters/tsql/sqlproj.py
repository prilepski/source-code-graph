"""SSDT projects as the source of truth for which database a .sql file belongs to, and for SQLCMD variable defaults."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .. import msbuild
from ..pathindex import PathIndex
from ..textfile import decode  # noqa: F401  (re-exported for callers that read project text)

MEMBER_KINDS = {"build", "predeploy", "postdeploy"}


@dataclass
class SqlProject:
    path: str
    database: str
    members: list[str] = field(default_factory=list)
    variables: dict[str, str] = field(default_factory=dict)


def read_sql_projects(root: Path, index: PathIndex, errors: list[tuple[str, str]]) -> list[SqlProject]:
    out = []
    for path in index.paths():
        if not path.lower().endswith(".sqlproj"):
            continue
        try:
            proj = msbuild.parse_msbuild((root / path).read_bytes(), path)
        except (OSError, msbuild.XmlError) as e:
            errors.append((path, f"cannot read SSDT project: {e}"))
            continue
        base = str(PurePosixPath(path).parent)
        base = "" if base == "." else base
        sp = SqlProject(path, proj.prop("Name") or proj.stem)
        removes = []
        for it in proj.items:
            if "Remove" in it.attrs:
                removes.append(it.attrs["Remove"])
            if it.include is None or "Include" not in it.attrs:
                continue
            k = it.kind.lower()
            if k in MEMBER_KINDS:
                sp.members += [f for f in index.resolve(base, it.include)[0] if f.lower().endswith(".sql")]
            elif k == "sqlcmdvariable":
                v = it.get("DefaultValue")
                if v is not None and "$(" not in v:
                    sp.variables[it.include] = v
        if proj.sdk_style and (proj.prop("EnableDefaultItems") or "").lower() != "false":    # Microsoft.Build.Sql projects
            skip = {x for r in removes for x in index.resolve(base, r)[0]}
            for f in index.resolve(base, "**/*.sql")[0]:
                rel = f[len(base) + 1:].lower() if base else f.lower()
                if not rel.startswith(("bin/", "obj/")) and f not in skip:
                    sp.members.append(f)
        sp.members = sorted(set(sp.members))
        out.append(sp)
    return out
