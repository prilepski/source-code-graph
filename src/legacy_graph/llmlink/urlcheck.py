"""The URL rule for every request this package can make: HTTPS, unless the host is the local machine (loopback).

Pure string work (`urllib.parse` and `ipaddress`); no connection is made here. `settings.parse_llm` applies it to `llm.base_url` and the transport
applies it again to every URL it is about to open, so a plain-http address to another machine is refused twice.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit


def is_loopback_host(host: str) -> bool:
    h = host.strip("[]").lower()
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def check_base_url(url: str) -> str:
    """The URL without a trailing slash, or ValueError saying why it is refused."""
    if not isinstance(url, str) or any(c in url for c in " \t\r\n"):
        raise ValueError("must be a URL without spaces")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an https:// URL with a host name")
    if parts.username or parts.password:
        raise ValueError("must not contain a user name or password (the key comes from the environment)")
    if parts.query or parts.fragment:
        raise ValueError("must not contain a query or fragment")
    if parts.scheme == "http" and not is_loopback_host(parts.hostname):
        raise ValueError("plain http is refused for any host except localhost or a loopback address; use https")
    return url.rstrip("/")
