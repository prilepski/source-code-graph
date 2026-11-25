"""Reader for MSBuild project files (.csproj, .vbproj, .sqlproj): old-style and SDK-style. Pure parsing, no graph logic.

Never evaluates MSBuild: no targets run, no imports are followed. Properties are read as text and `$(Name)` references to other
properties of the same file are expanded; anything else stays unexpanded and callers treat it as unresolved. Items and
properties under a `Condition` are kept but flagged, because which configuration applies is unknown.
Entity declarations are refused (XML bombs, external entities) and no external DTD is ever fetched; a `<!DOCTYPE>` that only names a DTD
(common in old iBATIS and MyBatis maps) is accepted. A file that is not well-formed XML raises `XmlError`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from xml.parsers import expat

MAX_BYTES = 20 * 1024 * 1024


class XmlError(ValueError):
    def __init__(self, message: str, line: int | None = None):
        super().__init__(message)
        self.line = line


@dataclass
class El:
    tag: str
    attrs: dict[str, str]
    line: int
    text: str = ""
    children: list["El"] = field(default_factory=list)
    content: list = field(default_factory=list)      # text pieces (str) and child elements, in document order

    def all_text(self) -> str:
        """The text of this element and of everything inside it, in document order (SQL inside dynamic iBATIS tags, for example)."""
        return "".join(c if isinstance(c, str) else c.all_text() for c in self.content)


def parse_xml(data: bytes) -> El:
    if len(data) > MAX_BYTES:
        raise XmlError(f"file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    parser = expat.ParserCreate()
    parser.buffer_text = True
    root: list[El] = []
    stack: list[El] = []

    def start(name, attrs):
        el = El(name.rsplit(":", 1)[-1], dict(attrs), parser.CurrentLineNumber)
        if stack:
            stack[-1].children.append(el)
            stack[-1].content.append(el)
        else:
            root.append(el)
        stack.append(el)

    def refuse(*_a, **_k):
        raise XmlError("entity declarations are not accepted", parser.CurrentLineNumber)

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda name: stack.pop()

    def chars(text):
        if stack:
            stack[-1].text += text
            c = stack[-1].content
            if c and isinstance(c[-1], str):
                c[-1] += text
            else:
                c.append(text)

    parser.CharacterDataHandler = chars
    parser.EntityDeclHandler = refuse                 # a DOCTYPE alone is harmless: expat does not load external DTDs
    try:
        parser.Parse(data, True)
    except expat.ExpatError as e:
        raise XmlError(expat.ErrorString(e.code), e.lineno) from None
    if not root:
        raise XmlError("no root element")
    return root[0]


@dataclass
class Item:
    kind: str                     # Compile, Reference, ProjectReference, Build, ...
    include: str | None
    line: int
    conditional: bool
    attrs: dict[str, str]
    meta: dict[str, str]          # child elements (HintPath, Name, Project, ...)

    def get(self, key: str) -> str | None:
        return self.meta.get(key.lower()) or self.attrs.get(key)


@dataclass
class MsbuildProject:
    path: str                     # repository-relative
    sdk_style: bool = False
    props: dict[str, str] = field(default_factory=dict)         # unconditional, keys case-folded
    cond_props: dict[str, str] = field(default_factory=dict)    # first value seen under a Condition
    items: list[Item] = field(default_factory=list)
    imports: list[tuple[str, int]] = field(default_factory=list)

    @property
    def stem(self) -> str:
        return PurePosixPath(self.path).stem

    def _reserved(self, name: str) -> str | None:
        p = PurePosixPath(self.path)
        return {"msbuildprojectname": p.stem, "msbuildprojectfile": p.name, "msbuildprojectextension": p.suffix,
                "msbuildprojectdirectory": ".", "msbuildthisfilename": p.stem, "msbuildthisfile": p.name,
                "msbuildthisfiledirectory": ""}.get(name)

    def raw(self, name: str) -> str | None:
        key = name.lower()
        return self.props.get(key) if key in self.props else self.cond_props.get(key)

    def expand(self, value: str) -> str:
        def sub(m):
            name = m.group(1).lower()
            hit = self._reserved(name)
            if hit is None:
                hit = self.raw(name)
            return hit if hit is not None else m.group(0)
        for _ in range(8):
            new = _VAR.sub(sub, value)
            if new == value:
                break
            value = new
        return value

    def prop(self, name: str) -> str | None:
        v = self.raw(name)
        return self.expand(v) if v is not None else None

    def of_kind(self, *kinds: str) -> list[Item]:
        want = {k.lower() for k in kinds}
        return [i for i in self.items if i.kind.lower() in want]


_VAR = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_.]*)\)")


def _collect(el: El, proj: MsbuildProject, conditional: bool) -> None:
    for child in el.children:
        tag = child.tag
        cond = conditional or bool(child.attrs.get("Condition"))
        if tag == "PropertyGroup":
            for p in child.children:
                value = p.text.strip()
                if cond or p.attrs.get("Condition"):
                    proj.cond_props.setdefault(p.tag.lower(), value)
                else:
                    proj.props[p.tag.lower()] = value
        elif tag == "ItemGroup":
            for it in child.children:
                include = it.attrs.get("Include") or it.attrs.get("Update")
                meta = {m.tag.lower(): m.text.strip() for m in it.children}
                proj.items.append(Item(it.tag, include.strip() if include else None, it.line,
                                       cond or bool(it.attrs.get("Condition")), dict(it.attrs), meta))
        elif tag == "Import":
            if "Sdk" in child.attrs:
                proj.sdk_style = True
            if child.attrs.get("Project"):
                proj.imports.append((child.attrs["Project"], child.line))
        elif tag == "Sdk":
            proj.sdk_style = True
        elif tag == "Choose":
            for branch in child.children:          # When / Otherwise: which one applies is unknown
                _collect(branch, proj, True)


def parse_msbuild(data: bytes, path: str) -> MsbuildProject:
    root = parse_xml(data)
    if root.tag != "Project":
        raise XmlError(f"root element is <{root.tag}>, not <Project>", root.line)
    proj = MsbuildProject(path, sdk_style="Sdk" in root.attrs)
    _collect(root, proj, False)
    return proj


def framework_moniker(version: str) -> str | None:
    """`v4.8` -> `net48`, `v3.5` -> `net35`, `v4.7.2` -> `net472` (the .NET Framework target of old-style projects)."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+){1,2})", version.strip())
    return "net" + m.group(1).replace(".", "") if m else None


def target_frameworks(p: MsbuildProject) -> list[str]:
    multi = p.prop("TargetFrameworks") or p.prop("TargetFramework")
    if multi:
        return [t.strip().lower() for t in multi.split(";") if t.strip() and "$(" not in t]
    v = p.prop("TargetFrameworkVersion")
    mon = framework_moniker(v) if v else None
    return [mon] if mon else []


def parse_reference(include: str) -> tuple[str, dict[str, str]]:
    """`System.Data, Version=4.0.0.0, Culture=neutral, PublicKeyToken=...` -> (`System.Data`, {version: ...})."""
    name, _, rest = include.partition(",")
    info = {}
    for part in rest.split(","):
        k, eq, v = part.partition("=")
        if eq:
            info[k.strip().lower()] = v.strip()
    return name.strip(), info
