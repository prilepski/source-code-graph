"""Schemas, transforms and service contracts: XSD, XSLT, WSDL, and the `.asmx` / `.svc` endpoint files.

XSD -> XmlSchema (target namespace, top-level element names); `import`/`include` with a repository-relative `schemaLocation` -> IMPORTS.
XSLT -> XsltTransform. WSDL -> Service per `<service>`, ServiceOperation per portType operation (`svc:<portType>:<operation>`), and
EXPOSES from a service to the operations of the port types its ports bind to. `.asmx` / `.svc` -> a Service node and a
`service_implementation` record naming the class that implements it (resolved by linkers/services.py).
"""
from __future__ import annotations

import posixpath
import re

from ... import ids
from ..msbuild import El
from .base import Builder

_DIRECTIVE = re.compile(r"<%@\s*(\w+)\b([^%]*)%>", re.S)
_ATTR = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')
MAX_TOP_LEVEL = 50


def is_xsd(root: El) -> bool:
    return root.tag == "schema"


def is_xslt(root: El) -> bool:
    return root.tag in ("stylesheet", "transform") and bool(root.attrs.get("version"))


def is_wsdl(root: El) -> bool:
    return root.tag == "definitions" and ("targetNamespace" in root.attrs)


def process_xsd(b: Builder, path: str, root: El) -> None:
    nid = ids.xsd_id(b.repo, path)
    top = [c.attrs["name"] for c in root.children if c.tag == "element" and c.attrs.get("name")]
    props = {"target_namespace": root.attrs.get("targetNamespace", ""), "elements": top[:MAX_TOP_LEVEL],
             "types": sum(1 for c in root.children if c.tag in ("complexType", "simpleType"))}
    if b.node(nid, "XmlSchema", posixpath.basename(path), props, file=path, line=root.line):
        b.contain(path, nid)
        b.count("xsd_files")
    base = posixpath.dirname(path)
    src = ids.file_id(b.repo, path)
    for c in root.children:
        if c.tag in ("import", "include", "redefine") and c.attrs.get("schemaLocation"):
            loc = c.attrs["schemaLocation"]
            target = b.find(base, loc)
            if target is not None:
                b.edge("IMPORTS", src, ids.xsd_id(b.repo, target), "parser", 1.0, path, c.line, f'<{c.tag} schemaLocation="{loc}">')
            elif "://" in loc:
                b.count("schema_refs_external")
            else:
                b.unres(src, loc, "schema_not_found", path, c.line)


def process_xslt(b: Builder, path: str, root: El) -> None:
    nid = ids.xslt_id(b.repo, path)
    props = {"version": root.attrs.get("version", ""), "templates": sum(1 for c in root.children if c.tag == "template")}
    if b.node(nid, "XsltTransform", posixpath.basename(path), props, file=path, line=root.line):
        b.contain(path, nid)
        b.count("xslt_files")
    src = ids.file_id(b.repo, path)
    base = posixpath.dirname(path)
    for c in root.children:
        if c.tag in ("import", "include") and c.attrs.get("href"):
            target = b.find(base, c.attrs["href"])
            if target is not None:
                b.edge("IMPORTS", src, ids.file_id(b.repo, target), "parser", 1.0, path, c.line, f'<xsl:{c.tag} href="{c.attrs["href"]}">')
            elif "://" not in c.attrs["href"]:
                b.unres(src, c.attrs["href"], "xslt_include_not_found", path, c.line)


def _local(qname: str) -> str:
    return qname.rsplit(":", 1)[-1]


def process_wsdl(b: Builder, path: str, root: El) -> None:
    tns = root.attrs.get("targetNamespace", "")
    port_types: dict[str, list[El]] = {}
    for c in root.children:
        if c.tag == "portType" and c.attrs.get("name"):
            port_types[c.attrs["name"]] = [o for o in c.children if o.tag == "operation" and o.attrs.get("name")]
    bindings = {c.attrs["name"]: _local(c.attrs.get("type", "")) for c in root.children if c.tag == "binding" and c.attrs.get("name")}
    b.count("wsdl_files")
    for pt, ops in sorted(port_types.items()):
        for op in ops:
            nid = ids.svc_id(pt, op.attrs["name"])
            props = {"contract": pt, "target_namespace": tns}
            if b.node(nid, "ServiceOperation", op.attrs["name"], props, file=path, line=op.line):
                b.contain(path, nid)
                b.count("wsdl_operations")
    for c in root.children:
        if c.tag != "service" or not c.attrs.get("name"):
            continue
        sid = ids.service_id(f"{tns}#{c.attrs['name']}")
        endpoints = []
        for port in c.children:
            if port.tag == "port":
                for addr in port.children:
                    if addr.tag == "address" and addr.attrs.get("location"):
                        endpoints.append(addr.attrs["location"])
        props = {"kind": "wsdl", "target_namespace": tns}
        if endpoints:
            props["endpoints"] = sorted(set(endpoints))[:10]
        if b.node(sid, "Service", c.attrs["name"], props, file=path, line=c.line):
            b.contain(path, sid)
            b.count("wsdl_services")
        for port in c.children:
            if port.tag != "port":
                continue
            pt = bindings.get(_local(port.attrs.get("binding", "")))
            for op in port_types.get(pt or "", []):
                b.edge("EXPOSES", sid, ids.svc_id(pt, op.attrs["name"]), "parser", 1.0, path, port.line, f'<port binding="{port.attrs.get("binding", "")}">')


def process_endpoint(b: Builder, path: str, text: str) -> None:
    """`.asmx` (`<%@ WebService Class="Ns.Type" %>`) and `.svc` (`<%@ ServiceHost Service="Ns.Type" %>`)."""
    m = _DIRECTIVE.search(text)
    if m is None or m.group(1).lower() not in ("webservice", "servicehost"):
        b.error(path, "no WebService or ServiceHost directive found")
        return
    attrs = {k.lower(): (v1 or v2) for k, v1, v2 in _ATTR.findall(m.group(2))}
    impl = (attrs.get("class") or attrs.get("service") or "").split(",", 1)[0].strip()
    kind = "asmx" if m.group(1).lower() == "webservice" else "svc"
    nid = ids.service_id(f"{b.repo}/{ids.norm_path(path)}")
    line = text.count("\n", 0, m.start()) + 1
    props = {"kind": kind}
    if impl:
        props["implementation"] = impl
    if attrs.get("codebehind") or attrs.get("codefile"):
        props["code_behind"] = attrs.get("codebehind") or attrs.get("codefile")
    if b.node(nid, "Service", posixpath.basename(path), props, file=path, line=line):
        b.contain(path, nid)
        b.count(f"{kind}_endpoints")
    if impl:
        b.unres(nid, impl, "service_implementation", path, line)
