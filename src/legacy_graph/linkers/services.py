"""Service linker (placeholder until the XML adapter exists): see ibatis.py for the shape of a linker."""
from __future__ import annotations

from . import Context, Linked


def link(ctx: Context) -> Linked:
    return Linked()
