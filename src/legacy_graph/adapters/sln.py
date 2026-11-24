"""Reader for Visual Studio solution files (.sln). Pure parsing.

Reads the `Project(...) = "name", "path", "{guid}"` entries and their `ProjectDependencies` sections. Solution folders are
returned flagged so callers can skip them. The newer XML solution format (.slnx) is not read.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .textfile import decode

SOLUTION_FOLDER = "2150e333-8fdc-42a3-9474-1a3956d46de8"
WEB_SITE = "e24c65dc-7377-472b-9aba-bc803b73c61a"
_PROJECT = re.compile(r'^\s*Project\("\{([0-9A-Fa-f-]+)\}"\)\s*=\s*"([^"]*)"\s*,\s*"([^"]*)"\s*,\s*"\{([0-9A-Fa-f-]+)\}"')
_DEP = re.compile(r"^\s*\{([0-9A-Fa-f-]+)\}\s*=\s*\{[0-9A-Fa-f-]+\}")
_HEADER = re.compile(r"Format Version\s+([0-9.]+)")
_VSVER = re.compile(r"^\s*VisualStudioVersion\s*=\s*([0-9.]+)")


@dataclass
class SlnProject:
    type_guid: str
    name: str
    path: str                     # as written (backslashes, relative to the solution file)
    guid: str
    line: int
    depends_on: list[str] = field(default_factory=list)      # project GUIDs (lower-case)

    @property
    def is_folder(self) -> bool:
        return self.type_guid == SOLUTION_FOLDER


@dataclass
class Solution:
    format_version: str | None = None
    visual_studio_version: str | None = None
    projects: list[SlnProject] = field(default_factory=list)


def parse_sln(data: bytes) -> Solution:
    sol = Solution()
    cur: SlnProject | None = None
    in_deps = False
    for no, line in enumerate(decode(data).splitlines(), 1):
        if sol.format_version is None and (m := _HEADER.search(line)):
            sol.format_version = m.group(1)
        if (m := _VSVER.match(line)):
            sol.visual_studio_version = m.group(1)
        if (m := _PROJECT.match(line)):
            cur = SlnProject(m.group(1).lower(), m.group(2), m.group(3), m.group(4).lower(), no)
            sol.projects.append(cur)
            in_deps = False
        elif line.strip() == "EndProject":
            cur, in_deps = None, False
        elif cur is not None and line.strip().startswith("ProjectSection(ProjectDependencies)"):
            in_deps = True
        elif line.strip() == "EndProjectSection":
            in_deps = False
        elif cur is not None and in_deps and (m := _DEP.match(line)):
            cur.depends_on.append(m.group(1).lower())
    return sol
