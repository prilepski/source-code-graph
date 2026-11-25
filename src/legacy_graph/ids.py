"""Canonical ID rules (design doc section 5.2). IDs are built in code, never by prompts.

Path-based IDs carry the repository prefix (`file:<repo>/<path>`) so several repositories can coexist.
Logical identities shared across repositories (SQL objects, assemblies, ProgIDs, services, iBATIS
namespaces) have no repository prefix: this is how cross-repository links resolve to the same node.
"""
from __future__ import annotations

import re

REPO_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SQL_KINDS = {"db": "sqldb", "table": "sqltable", "view": "sqlview", "proc": "sqlproc", "func": "sqlfunc",
              "trigger": "sqltrigger", "col": "sqlcol"}


class IdError(ValueError):
    pass


def norm_path(path: str) -> str:
    """Forward slashes, no leading './', no empty or '.' segments; '..' is rejected. Case is kept as on disk."""
    p = path.replace("\\", "/")
    parts = [s for s in p.split("/") if s not in ("", ".")]
    if ".." in parts:
        raise IdError(f"path escapes the repository: {path!r}")
    if not parts:
        raise IdError("empty path")
    return "/".join(parts)


def _check_repo(repo: str) -> str:
    if not REPO_NAME_RE.match(repo):
        raise IdError(f"invalid repository name {repo!r} (use lowercase letters, digits, '_' and '-')")
    return repo


def strip_sql_name(part: str) -> str:
    """Strip [brackets] / "quotes" / `ticks` from one SQL identifier part and case-fold it."""
    p = part.strip()
    if len(p) >= 2 and ((p[0], p[-1]) in (("[", "]"), ('"', '"'), ("`", "`"))):
        p = p[1:-1]
    return p.strip().casefold()


def split_sql_name(name: str) -> list[str]:
    """Split a dotted SQL name on dots that are outside [brackets] and "quotes"."""
    parts, cur, depth, quote = [], "", 0, False
    for ch in name:
        if ch == '"':
            quote = not quote
        elif ch == "[" and not quote:
            depth += 1
        elif ch == "]" and not quote:
            depth = max(0, depth - 1)
        if ch == "." and depth == 0 and not quote:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return [strip_sql_name(p) for p in parts]


def repo_id(repo: str) -> str:
    return f"repo:{_check_repo(repo)}"


def file_id(repo: str, path: str) -> str:
    return f"file:{_check_repo(repo)}/{norm_path(path)}"


def project_id(repo: str, path: str) -> str:
    return f"project:{_check_repo(repo)}/{norm_path(path)}"


def solution_id(repo: str, path: str) -> str:
    return f"solution:{_check_repo(repo)}/{norm_path(path)}"


def asp_id(repo: str, path: str) -> str:
    return f"asp:{_check_repo(repo)}/{norm_path(path)}"


def sql_id(kind: str, name: str, db: str | None = None, default_schema: str = "dbo") -> str:
    """`sql{kind}:<db>.<schema>.<name>` (columns: `sqlcol:<db>.<schema>.<table>.<column>`).

    Brackets and quotes are stripped, names are case-folded, the default schema is `dbo`
    (T-SQL's `db..table` also means the default schema). `name` may be qualified up to
    `db.schema.name` (columns: `db.schema.table.column`). A missing database becomes `db` or `_`.
    """
    if kind not in _SQL_KINDS:
        raise IdError(f"unknown SQL object kind {kind!r}")
    parts = split_sql_name(name)
    if not parts[-1]:
        raise IdError(f"empty SQL name {name!r}")
    if kind == "db":
        return f"sqldb:{parts[-1]}"
    fallback_db = strip_sql_name(db) if db else "_"
    if kind == "col":
        if not 2 <= len(parts) <= 4:
            raise IdError(f"a column needs 2 to 4 name parts (table.column ... db.schema.table.column): {name!r}")
        col, table = parts[-1], parts[-2]
        schema = (parts[-3] if len(parts) >= 3 else "") or default_schema
        database = (parts[-4] if len(parts) == 4 else "") or fallback_db
        return f"sqlcol:{database}.{schema}.{table}.{col}"
    if len(parts) > 3:
        raise IdError(f"too many name parts for {kind}: {name!r}")
    schema = (parts[-2] if len(parts) >= 2 else "") or default_schema
    database = (parts[-3] if len(parts) == 3 else "") or fallback_db
    return f"{_SQL_KINDS[kind]}:{database}.{schema}.{parts[-1]}"


def dotnet_id(assembly: str, fqn: str, signature: str | None = None) -> str:
    """`dotnet:<assembly>:<fqn>`; the assembly name is case-folded (assembly names are case-insensitive), the type name is not.
    Methods with overloads include the parameter signature."""
    if not assembly or not fqn:
        raise IdError("assembly and fqn are required")
    return f"dotnet:{assembly.casefold()}:{fqn}" + (f"({signature})" if signature is not None else "")


def js_id(repo: str, path: str, qualified: str) -> str:
    """`js:<repo>/<path>:<qualified name>`: JavaScript has no assembly, so a symbol is identified by its file and its qualified name."""
    if not qualified:
        raise IdError("empty qualified name")
    return f"js:{_check_repo(repo)}/{norm_path(path)}:{qualified}"


def vb6_id(repo: str, project_path: str, name: str) -> str:
    return f"vb6:{_check_repo(repo)}/{norm_path(project_path)}:{name}"


def aspinc_id(repo: str, path: str) -> str:
    """An ASP include file (a file some page or include names in `#include`): `aspinc:<repo>/<path>`."""
    return f"aspinc:{_check_repo(repo)}/{norm_path(path)}"


def script_id(repo: str, path: str) -> str:
    """A script file (JS, PowerShell, batch, VBScript `.vbs`): `script:<repo>/<path>`."""
    return f"script:{_check_repo(repo)}/{norm_path(path)}"


def vbs_id(repo: str, path: str, name: str) -> str:
    """A VBScript class defined in a page, include or `.vbs` file: `vbs:<repo>/<path>:<ClassName>`."""
    if not name:
        raise IdError("empty class name")
    return f"vbs:{_check_repo(repo)}/{norm_path(path)}:{name}"


def vbproc_id(owner_id: str, name: str, class_name: str | None = None) -> str:
    """A Sub, Function or Property (Get/Let/Set share one id).

    The owner is the node that holds the code (an `asp:`, `aspinc:`, `script:`, `vb6:` or `vbs:` id); its locator (the part after the first
    colon) is reused, so the procedure id says where it lives. A procedure of a class declared inside a page is
    `vbproc:<repo>/<path>:<Class>.<name>`; a global one is `vbproc:<repo>/<path>:<name>`; the procedures of a VB6 class or module
    (owner `vb6:<repo>/<project>:<Class>`) are `vbproc:<repo>/<project>:<Class>.<name>`. The name is kept as first written; VB is
    case-insensitive, so callers compare case-folded.
    """
    head, sep, locator = owner_id.partition(":")
    if not sep or not locator or not name:
        raise IdError(f"bad owner id or empty name: {owner_id!r}, {name!r}")
    if class_name:                                        # the owner is the page/include/script holding a VBScript class
        return f"vbproc:{locator}:{class_name}.{name}"
    if head in ("vb6", "vbs"):                            # the owner is itself the class or module: `<repo>/<path>:<Class>`
        return f"vbproc:{locator}.{name}"
    return f"vbproc:{locator}:{name}"


def com_id(progid: str) -> str:
    if not progid:
        raise IdError("empty ProgID")
    return f"com:{progid.strip().casefold()}"


def typelib_id(guid: str) -> str:
    """A COM type library by GUID (VB6 `Reference=`/`Object=`, MSBuild `COMReference`); the name is a property."""
    g = guid.strip().strip("{}").casefold()
    if not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", g):
        raise IdError(f"not a GUID: {guid!r}")
    return f"com:typelib:{g}"


def xsd_id(repo: str, path: str) -> str:
    return f"xsd:{_check_repo(repo)}/{norm_path(path)}"


def xslt_id(repo: str, path: str) -> str:
    return f"xslt:{_check_repo(repo)}/{norm_path(path)}"


def template_id(repo: str, path: str) -> str:
    """A code-generation template (CodeSmith, T4): `template:<repo>/<path>`."""
    return f"template:{_check_repo(repo)}/{norm_path(path)}"


def pipeline_id(repo: str, path: str) -> str:
    """A CI/CD pipeline definition (GitHub Actions, Azure Pipelines, ...): `pipeline:<repo>/<path>`."""
    return f"pipeline:{_check_repo(repo)}/{norm_path(path)}"


def config_id(repo: str, path: str, key: str) -> str:
    """A setting of a configuration file: `config:<repo>/<path>#<section>/<key>`."""
    if not key:
        raise IdError("empty setting key")
    return f"config:{_check_repo(repo)}/{norm_path(path)}#{key}"


def service_id(name: str) -> str:
    """A service by its logical name (WSDL: `<targetNamespace>#<service>`; a file-hosted endpoint: `<repo>/<path>`)."""
    if not name:
        raise IdError("empty service name")
    return f"service:{name}"


def ibatis_id(namespace: str, statement: str) -> str:
    return f"ibatis:{namespace}.{statement}" if namespace else f"ibatis:{statement}"


def svc_id(contract: str, operation: str) -> str:
    return f"svc:{contract}:{operation}"


def assembly_id(name: str) -> str:
    if not name:
        raise IdError("empty assembly name")
    return f"assembly:{name.casefold()}"


def prefix_of(node_id: str) -> str:
    head, sep, _ = node_id.partition(":")
    return head if sep else ""
