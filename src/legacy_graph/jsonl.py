"""Deterministic JSONL reading and writing (sorted keys, UTF-8, LF line endings on every platform)."""
from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path


class JsonlError(ValueError):
    pass


def dumps(rec: dict) -> str:
    return json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def write_jsonl(path: Path | str, records: Iterable[dict]) -> int:
    """Write records, one per line. Returns the number written. The caller controls record order."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for rec in records:
            f.write(dumps(rec))
            f.write("\n")
            n += 1
    return n


def read_jsonl(path: Path | str) -> Iterator[tuple[int, dict]]:
    """Yield (line number, record). Blank lines are skipped; a malformed line raises JsonlError with path:line."""
    path = Path(path)
    with open(path, "r", encoding="utf-8-sig") as f:
        for no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as e:
                raise JsonlError(f"{path}:{no}: invalid JSON: {e.msg}") from e
            if not isinstance(rec, dict):
                raise JsonlError(f"{path}:{no}: expected a JSON object, got {type(rec).__name__}")
            yield no, rec
