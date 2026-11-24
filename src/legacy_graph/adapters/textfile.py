"""Decode legacy text files: UTF-8 (with or without BOM), otherwise the Windows ANSI code page (VB6, old solutions)."""
from __future__ import annotations


def decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")
