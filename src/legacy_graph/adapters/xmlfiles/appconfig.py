"""Application configuration (`web.config`, `app.config`, other `*.config`): connection strings and appSettings.

Each entry is a ConfigSetting node. What is stored is limited by `redact`: a connection string keeps only server, database, provider
and whether integrated security is used; an appSettings value is replaced by "[redacted]" when its key or value looks secret.
"""
from __future__ import annotations

from ... import ids
from ..msbuild import El
from . import redact
from .base import Builder


def is_app_config(root: El) -> bool:
    return root.tag == "configuration" and any(c.tag in ("connectionStrings", "appSettings", "system.web", "system.serviceModel",
                                                          "runtime", "system.webServer") for c in root.children)


def process(b: Builder, path: str, root: El) -> None:
    b.count("app_config_files")
    for section in root.children:
        if section.tag == "connectionStrings":
            for el in section.children:
                if el.tag != "add":
                    continue
                name = el.attrs.get("name", "").strip()
                if not name:
                    continue
                props = {"section": "connectionStrings", "provider": el.attrs.get("providerName", "")}
                props.update(redact.connection_facts(el.attrs.get("connectionString", "")))
                props = {k: v for k, v in props.items() if v != ""}
                nid = ids.config_id(b.repo, path, f"connectionStrings/{name}")
                if b.node(nid, "ConfigSetting", name, props, file=path, line=el.line):
                    b.contain(path, nid)
                    b.count("connection_strings")
        elif section.tag == "appSettings":
            for el in section.children:
                if el.tag != "add":
                    continue
                key = el.attrs.get("key", "").strip()
                if not key:
                    continue
                nid = ids.config_id(b.repo, path, f"appSettings/{key}")
                props = {"section": "appSettings", "value": redact.setting_value(key, el.attrs.get("value", ""))}
                if b.node(nid, "ConfigSetting", key, props, file=path, line=el.line):
                    b.contain(path, nid)
                    b.count("app_settings")
