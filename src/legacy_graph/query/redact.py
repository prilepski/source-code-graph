"""Defence in depth: no secret and no raw connection string leaves the query library.

Adapters should never store them, but a snippet is a line of somebody's source code, so every string in every result passes through
`redact_obj`. The patterns are conservative (they match credential-looking text, not code in general) and are not a guarantee:
the guarantee is that adapters keep secrets out of the graph; this is the second lock.
"""
from __future__ import annotations

import re

CONN_KEYS = (r"server|data source|address|addr|network address|initial catalog|database|user id|uid|pwd|password|integrated security|"
             r"trusted_connection|provider|persist security info|attachdbfilename|trustservercertificate|encrypt")
_CONN_RUN = re.compile(rf"(?:\b(?:{CONN_KEYS})\s*=\s*[^;\"'\r\n]*;?[ \t]*){{2,}}", re.I)
_SECRET_KV = re.compile(r"(\b(?:password|pwd|passwd|secret|client[_-]?secret|api[_-]?key|apikey|account[_-]?key|access[_-]?key|"
                        r"shared[_-]?access[_-]?key|sharedaccesssignature|auth[_-]?token)\b\s*[=:]\s*)(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^;\s,\"'<>]+)", re.I)
_URL_CRED = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@", re.I)
_BEARER = re.compile(r"(\bbearer\s+)[A-Za-z0-9._~+/=-]{16,}", re.I)
_AWS = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)

MARK = "[redacted]"
CONN_MARK = "[connection string redacted]"


def redact_text(s: str) -> str:
    if not s or len(s) < 6:
        return s
    t = _PEM.sub(MARK, s)
    t = _CONN_RUN.sub(CONN_MARK, t)
    t = _SECRET_KV.sub(lambda m: m.group(1) + MARK, t)
    t = _URL_CRED.sub(lambda m: m.group(1) + MARK + "@", t)
    t = _BEARER.sub(lambda m: m.group(1) + MARK, t)
    return _AWS.sub(MARK, t)


def redact_obj(obj):
    """Recursively redact every string in a JSON-like structure (dict keys are left alone). Returns a new structure."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj
