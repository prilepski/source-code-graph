"""iBATIS 2 (.NET and Java) and MyBatis: SQL maps and the configuration that lists them.

Map file (root `sqlMap` or `mapper`): each statement element (`statement`, `select`, `insert`, `update`, `delete`, `procedure`) with an
id becomes an IbatisStatement `ibatis:<namespace>.<id>`. The same id in several files (one per database provider) is one node: the
first file defines it, every file's SQL names are still reported. What the statement touches is written as `unresolved` records
for the linker to resolve against the whole graph (see linkers/ibatis.py): `sql_read`, `sql_write`, `sql_exec`, `ibatis_type_ref`.

Configuration file (root `sqlMapConfig` or `configuration`): the maps it lists (IMPORTS File -> File), type aliases, and the
database named in its connection string, which becomes a hint for resolving the names in those maps.
"""
from __future__ import annotations

import posixpath
import re

from ... import ids
from ..msbuild import El, XmlError, parse_xml
from . import redact, sqltext
from .base import Builder, xml_bytes

STATEMENT_TAGS = {"statement": None, "select": "select", "insert": "insert", "update": "update", "delete": "delete", "procedure": "procedure"}
BUILTIN_TYPES = {"string", "int", "integer", "long", "short", "byte", "bool", "boolean", "float", "double", "decimal", "char", "date",
                 "datetime", "guid", "object", "map", "hashmap", "hashtable", "list", "arraylist", "ilist", "idictionary", "dictionary",
                 "system.string", "system.int32", "system.int64", "system.object", "int[]", "string[]", "byte[]", "_int", "_long",
                 "_boolean", "_byte", "_short", "_double", "_float", "bigdecimal", "timestamp", "time", "sqldate", "xml", "void"}


def is_map(root: El) -> bool:
    return root.tag in ("sqlMap", "mapper")


def is_config(root: El) -> bool:
    return root.tag == "sqlMapConfig" or (root.tag == "configuration" and any(c.tag in ("mappers", "typeAliases", "environments")
                                                                               for c in root.children))


def collect_aliases(root: El, aliases: dict[str, str]) -> None:
    """`<typeAlias alias="x" type="Ns.Type, Assembly"/>` anywhere in the file."""
    stack = [root]
    while stack:
        el = stack.pop()
        if el.tag == "typeAlias":
            a, t = el.attrs.get("alias"), el.attrs.get("type")
            if a and t:
                aliases.setdefault(a.casefold(), clean_type(t))
            elif t and not a:
                aliases.setdefault(clean_type(t).rsplit(".", 1)[-1].casefold(), clean_type(t))     # MyBatis: the simple name
        stack.extend(el.children)


def clean_type(t: str) -> str:
    """`Ns.Type, Assembly, Version=...` -> `Ns.Type`; Java `java.util.Map` stays."""
    return t.split(",", 1)[0].strip()


def expand_type(t: str, aliases: dict[str, str]) -> str | None:
    t = (t or "").strip()
    if not t:
        return None
    t = clean_type(t)
    low = t.casefold()
    if low in aliases:
        t = aliases[low]
        low = t.casefold()
    if low in BUILTIN_TYPES or t.endswith("[]"):
        return None
    return t


def _members(root: El) -> list[El]:
    """The elements of a map, whether they sit directly under the root (MyBatis, iBATIS 2 Java) or in the `<statements>`, `<resultMaps>`
    and `<parameterMaps>` wrappers of iBATIS.NET."""
    out = list(root.children)
    for c in root.children:
        if c.tag in ("statements", "resultMaps", "parameterMaps", "sqls"):
            out.extend(c.children)
    return out


def _result_map_types(root: El) -> dict[str, str]:
    out = {}
    for el in _members(root):
        if el.tag == "resultMap":
            t = el.attrs.get("class") or el.attrs.get("type")
            if el.attrs.get("id") and t:
                out[el.attrs["id"]] = t
    return out


def _parameter_map_types(root: El) -> dict[str, str]:
    return {el.attrs["id"]: el.attrs["class"] for el in _members(root) if el.tag == "parameterMap" and el.attrs.get("id") and el.attrs.get("class")}


def process_map(b: Builder, path: str, root: El, aliases: dict[str, str], db_hint: str | None) -> None:
    ns = root.attrs.get("namespace", "").strip()
    fragments = {c.attrs["id"]: c for c in _members(root) if c.tag == "sql" and c.attrs.get("id")}
    result_types, param_types = _result_map_types(root), _parameter_map_types(root)
    b.count("map_files")
    for el in _members(root):
        if el.tag not in STATEMENT_TAGS:
            continue
        sid = el.attrs.get("id", "").strip()
        if not sid:
            b.error(path, f"<{el.tag}> without an id", el.line)
            continue
        kind = STATEMENT_TAGS[el.tag] or "statement"
        nid = ids.ibatis_id(ns, sid)
        props = {"namespace": ns, "kind": kind, "map_file": path}
        if db_hint:
            props["database"] = db_hint
        if b.node(nid, "IbatisStatement", sid, props, file=path, line=el.line):
            b.count("statements")
            b.contain(path, nid)
        else:
            b.count("statement_redefinitions")
        # type references
        refs = [("parameterClass", el.attrs.get("parameterClass")), ("parameterType", el.attrs.get("parameterType")),
                ("resultClass", el.attrs.get("resultClass")), ("resultType", el.attrs.get("resultType"))]
        if el.attrs.get("resultMap"):
            refs.append(("resultMap", result_types.get(el.attrs["resultMap"].split(".")[-1])))
        if el.attrs.get("parameterMap"):
            refs.append(("parameterMap", param_types.get(el.attrs["parameterMap"].split(".")[-1])))
        for attr, value in refs:
            t = expand_type(value, aliases) if value else None
            if t:
                b.unres(nid, t, "ibatis_type_ref", path, el.line, attribute=attr)
        # what it touches
        if el.tag == "procedure":
            name = " ".join(el.all_text().split())
            if name:
                b.unres(nid, ".".join(ids.split_sql_name(name.split("(")[0].split()[0])), "sql_exec", path, el.line, declared=True,
                        **({"db": db_hint} if db_hint else {}))
            continue
        text = sqltext.flatten(el, fragments)
        found, skipped = sqltext.scan_names(path, text)
        b.count("dynamic_names_skipped", skipped)
        for kind_, name, rel_line in found:
            b.unres(nid, name, kind_, path, el.line + rel_line - 1, **({"db": db_hint} if db_hint else {}))


def _locate(b: Builder, base: str, ref: str) -> str | None:
    target = b.find(base, ref)
    if target is None:
        hits = b.find_suffix(re.sub(r"^(?:\.{1,2}/)+", "", ref.replace("\\", "/")))
        target = hits[0] if len(hits) == 1 else None
    return target


def _properties(b: Builder, base: str, root: El) -> dict[str, str]:
    """Values for `${name}` from the `<properties resource="...">` files of a configuration (`<add key= value=>` entries) and from
    `<settings><add key= value=>`. Used in memory only, to find the database named by a connection string; never stored."""
    props: dict[str, str] = {}
    files = [el.attrs["resource"] for el in root.children if el.tag == "properties" and el.attrs.get("resource")]
    for ref in files:
        target = _locate(b, base, ref)
        text = b.read(target) if target else None
        if text is None:
            continue
        try:
            doc = parse_xml(xml_bytes(text))
        except XmlError:
            continue
        stack = [doc]
        while stack:
            el = stack.pop()
            if el.tag == "add" and el.attrs.get("key"):
                props.setdefault(el.attrs["key"].casefold(), el.attrs.get("value", ""))
            elif el.tag == "property" and el.attrs.get("name") and "value" in el.attrs:
                props.setdefault(el.attrs["name"].casefold(), el.attrs["value"])
            stack.extend(el.children)
    return props


def _substitute(raw: str, props: dict[str, str]) -> str:
    return re.sub(r"\$\{([^}]+)\}", lambda m: props.get(m.group(1).casefold(), m.group(0)), raw)


def process_config(b: Builder, path: str, root: El, aliases: dict[str, str]) -> dict[str, str]:
    """Returns {map file path: database hint} for the maps this configuration lists."""
    b.count("config_files")
    base = posixpath.dirname(path)
    props = _properties(b, base, root)
    db_hint = None
    stack = [root]
    while stack:
        el = stack.pop()
        raw = el.attrs.get("connectionString") or el.attrs.get("connectionstring") or el.attrs.get("url") if el.tag in ("dataSource", "property") else None
        if el.tag == "property" and el.attrs.get("name", "").lower() in ("connectionstring", "connection_string"):
            raw = el.attrs.get("value")
        if raw:
            raw = _substitute(raw, props)
        if raw and redact.is_connection_string(raw):
            db_hint = db_hint or redact.connection_facts(raw).get("database")
        stack.extend(el.children)
    out: dict[str, str] = {}
    listed: list[tuple[str, int]] = []
    stack = [root]
    while stack:
        el = stack.pop()
        if (el.tag == "sqlMap" or el.tag == "mapper") and (el.attrs.get("resource") or el.attrs.get("url")):
            listed.append((el.attrs.get("resource") or el.attrs.get("url"), el.line))
        stack.extend(el.children)
    src_id = ids.file_id(b.repo, path)
    for ref, line in sorted(listed, key=lambda x: x[1]):
        written = ref[len("file://"):] if ref.lower().startswith("file://") else ref
        if "${" in written or "$(" in written or "%" in written:
            b.unres(src_id, ref, "unexpanded_variable", path, line)
            continue
        target = b.find(base, written)
        if target is None:
            hits = b.find_suffix(re.sub(r"^(?:\.{1,2}/)+", "", written.replace("\\", "/")))      # `../../Maps/A.xml` is relative to an unknown base
            target = hits[0] if len(hits) == 1 else None
            if len(hits) > 1:
                b.unres(src_id, ref, "ibatis_map_ambiguous", path, line)
                continue
        if target is None:
            b.unres(src_id, ref, "ibatis_map_not_found", path, line)
            continue
        b.edge("IMPORTS", src_id, ids.file_id(b.repo, target), "config", 1.0, path, line, f'<sqlMap resource="{ref}">')
        out[target] = db_hint or ""
    return out
