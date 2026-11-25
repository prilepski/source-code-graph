"""Decode legacy text files: UTF-8 (with or without BOM), UTF-16 and UTF-32 (with a BOM, or UTF-16 without one), otherwise the Windows ANSI
code page (VB6, old solutions)."""
from __future__ import annotations

SNIFF = 4096


def wide_encoding(head: bytes) -> str | None:
    """The Python codec of a UTF-16 or UTF-32 text file, judged from its first bytes, or None for anything else.

    A byte-order mark decides ("utf-16" and "utf-32" read the mark themselves). Without one, a file whose NUL bytes all sit at one parity
    (ASCII text in two-byte characters) is UTF-16 little or big endian when what it decodes to is printable: a binary file has NULs at
    both parities or decodes to control characters. Such files are old Windows sources (ASP pages, batch files, SQL scripts saved as "Unicode").
    """
    if head.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "utf-32"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    sample = head[:SNIFF]
    if len(sample) < 4 or b"\0" not in sample:
        return None
    even = sum(1 for b in sample[0::2] if b == 0)          # NULs at even offsets: big endian ASCII
    odd = sum(1 for b in sample[1::2] if b == 0)           # NULs at odd offsets: little endian ASCII
    if odd and not even and odd * 4 >= len(sample):
        codec = "utf-16-le"
    elif even and not odd and even * 4 >= len(sample):
        codec = "utf-16-be"
    else:
        return None
    text = sample[: len(sample) // 2 * 2].decode(codec, "replace")
    odd_chars = sum(1 for c in text if ord(c) < 32 and c not in "\t\r\n\f") + text.count("�")
    return codec if odd_chars * 20 <= len(text) else None


def decode(data: bytes) -> str:
    wide = wide_encoding(data[:SNIFF])
    if wide:
        return data.decode(wide, "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def head_as_utf8(head: bytes) -> bytes | None:
    """The first bytes of a wide-character text file as UTF-8 (so header markers can be searched), or None when it is not one."""
    wide = wide_encoding(head)
    return head.decode(wide, "ignore").encode("utf-8") if wide else None
