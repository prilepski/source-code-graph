"""Reader for Visual Basic 6 project (.vbp) and project group (.vbg) files. Pure parsing.

Both are `key=value` text files in the Windows ANSI code page. A project lists its members (`Class=`, `Module=`, `Form=`, ...),
type-library references (`Reference=*\\G{guid}#major.minor#lcid#path#Name`), OCX controls (`Object={guid}#ver; file.ocx`) and
sub-project references (`Reference=*\\A<relative path>.vbp`). The DLL path inside a type-library reference is machine-specific
and is kept only for its file name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .textfile import decode

MEMBER_KEYS = {"class", "module", "form", "usercontrol", "propertypage", "userdocument", "designer", "relateddoc", "resfile32"}
_TYPELIB = re.compile(r"^\*\\G\{([0-9A-Fa-f-]+)\}#([^#]*)#([^#]*)#([^#]*)#(.*)$")
_OBJECT = re.compile(r"^\{([0-9A-Fa-f-]+)\}#([^#;]*)(?:#[^;]*)?;\s*(.*)$")
_EXE_EXT = {"exe": ".exe", "oleexe": ".exe", "oledll": ".dll", "control": ".ocx"}


@dataclass
class Vb6Member:
    kind: str                     # class, module, form, ...
    name: str | None              # the VB name (`Class=CFoo; Foo.cls`), if present
    path: str                     # relative to the .vbp, as written
    line: int


@dataclass
class Vb6Reference:
    guid: str
    version: str
    name: str                     # type library name (or the OCX file name for `Object=`)
    dll: str | None               # file name only
    line: int


@dataclass
class Vb6Project:
    values: dict[str, str] = field(default_factory=dict)    # last value of each single-valued key, keys lower-case
    members: list[Vb6Member] = field(default_factory=list)
    references: list[Vb6Reference] = field(default_factory=list)
    project_refs: list[tuple[str, int]] = field(default_factory=list)        # (relative .vbp path, line)

    @property
    def name(self) -> str | None:
        return self.values.get("name")

    @property
    def type(self) -> str | None:
        return self.values.get("type")

    @property
    def output_name(self) -> tuple[str | None, bool]:
        """(file name of the built component, assumed). `ExeName32` when present, otherwise Name plus an extension by type."""
        exe = self.values.get("exename32")
        if exe:
            return exe, False
        ext = _EXE_EXT.get((self.type or "").lower())
        return (f"{self.name}{ext}", True) if self.name and ext else (None, True)


def _unquote(v: str) -> str:
    v = v.strip()
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] == '"' else v


def _strip_ref(value: str) -> str:
    """`*\\A<path>` marks a project reference by relative path; return the path."""
    return value[3:].strip() if value.startswith("*\\A") else value


def _basename(path: str) -> str | None:
    base = path.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return base or None


def parse_vbp(data: bytes) -> Vb6Project:
    prj = Vb6Project()
    for no, raw in enumerate(decode(data).splitlines(), 1):
        key, eq, value = raw.partition("=")
        if not eq:
            continue
        k, v = key.strip().lower(), value.strip()
        if k in MEMBER_KEYS:
            name, semi, path = v.partition(";")
            if semi:
                prj.members.append(Vb6Member(k, _unquote(name) or None, _unquote(path), no))
            elif v:
                prj.members.append(Vb6Member(k, None, _unquote(v), no))
        elif k == "reference":
            if (m := _TYPELIB.match(v)):
                prj.references.append(Vb6Reference(m.group(1).lower(), m.group(2), m.group(5).strip(), _basename(m.group(4)), no))
            elif v.startswith("*\\A"):
                prj.project_refs.append((_strip_ref(v), no))
        elif k == "object":
            if (m := _OBJECT.match(v)):
                prj.references.append(Vb6Reference(m.group(1).lower(), m.group(2), m.group(3).strip(), _basename(m.group(3)), no))
        else:
            prj.values[k] = _unquote(v)
    return prj


@dataclass
class Vb6Group:
    projects: list[tuple[str, int]] = field(default_factory=list)       # (relative .vbp path, line)
    startup: str | None = None


def parse_vbg(data: bytes) -> Vb6Group:
    grp = Vb6Group()
    for no, raw in enumerate(decode(data).splitlines(), 1):
        key, eq, value = raw.partition("=")
        if not eq:
            continue
        k, v = key.strip().lower(), value.strip()
        if k == "project":
            grp.projects.append((_strip_ref(v), no))
        elif k == "startupproject":
            grp.startup = _strip_ref(v)
    return grp
