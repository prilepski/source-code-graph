"""Configuration values: what may be stored. A raw connection string or a secret never reaches the graph."""
from __future__ import annotations

import re

SECRET_KEY = re.compile(r"pass(word|wd)?|pwd|secret|token|api[-_]?key|private[-_]?key|credential|auth(orization)?|connection|conn[-_]?str|"
                        r"signature|salt|certificate|thumbprint|sas|sharedaccess", re.I)
SECRET_VALUE = re.compile(r"(password|pwd|secret|accountkey|sharedaccesskey)\s*=|://[^/\s:@]+:[^/\s@]+@|-----BEGIN ", re.I)
KEEP = {"data source": "server", "server": "server", "address": "server", "addr": "server", "network address": "server",
        "initial catalog": "database", "database": "database", "provider": "provider", "integrated security": "integrated_security",
        "trusted_connection": "integrated_security", "application name": "application"}
MAX_VALUE = 200


def connection_facts(raw: str) -> dict:
    """Only server, database, provider and integrated-security flag from a connection string; everything else is dropped."""
    out: dict[str, str] = {}
    for part in raw.split(";"):
        key, sep, val = part.partition("=")
        key = key.strip().lower()
        if sep and key in KEEP:
            name = KEEP[key]
            val = val.strip().strip('"').strip("'")
            if name == "integrated_security":
                val = "true" if val.lower() in ("true", "yes", "sspi", "1") else "false"
            out.setdefault(name, val[:MAX_VALUE])
    return out


def is_connection_string(value: str) -> bool:
    low = value.lower()
    return ";" in value and "=" in value and any(k in low for k in ("data source", "server=", "initial catalog", "database=", "provider=", "uid=", "user id"))


def setting_value(key: str, value: str) -> str:
    """The value of an appSettings entry as stored: '[redacted]' for secret-like keys and values, connection strings, long text."""
    if SECRET_KEY.search(key) or SECRET_VALUE.search(value) or is_connection_string(value):
        return "[redacted]"
    value = " ".join(value.split())
    return value if len(value) <= MAX_VALUE else value[:MAX_VALUE] + "..."
