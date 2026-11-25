"""Content-hash caches.

HashCache   (repo path, size, mtime) -> sha256, so unchanged files are not re-hashed on the next run.
ContentCache  adapter results keyed by a hash of (adapter name@version, input hashes): re-run only what changed.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


class HashCache:
    VERSION = 1

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else None
        self._entries: dict[str, list] = {}
        self._dirty = False
        self.hits = self.misses = 0
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("v") == self.VERSION:
                    self._entries = data["entries"]
            except (OSError, ValueError, KeyError):
                self._entries = {}                  # a damaged cache is ignored, never trusted

    def sha256(self, key: str, abs_path: Path) -> str:
        st = abs_path.stat()
        ent = self._entries.get(key)
        if ent and ent[0] == st.st_size and ent[1] == st.st_mtime_ns:
            self.hits += 1
            return ent[2]
        self.misses += 1
        digest = sha256_file(abs_path)
        self._entries[key] = [st.st_size, st.st_mtime_ns, digest]
        self._dirty = True
        return digest

    def save(self) -> None:
        if not (self.path and self._dirty):
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"v": self.VERSION, "entries": self._entries}, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)
        self._dirty = False


class ContentCache:
    def __init__(self, root: Path):
        self.root = Path(root)

    @staticmethod
    def key(*parts: str) -> str:
        h = hashlib.sha256()
        for p in parts:
            h.update(p.encode("utf-8"))
            h.update(b"\0")
        return h.hexdigest()

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / key

    def get(self, key: str) -> bytes | None:
        p = self._path(key)
        return p.read_bytes() if p.exists() else None

    def put(self, key: str, data: bytes) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")     # unique: workers may store the same key at once
        try:
            tmp.write_bytes(data)
            for attempt in range(8):
                try:
                    os.replace(tmp, p)
                    break
                except PermissionError:
                    # Windows refuses to replace a file another writer is replacing at this moment. The key is a content hash, so
                    # an existing entry holds the same bytes: that writer won, which is as good as writing it.
                    if p.exists() or attempt == 7:
                        if not p.exists():
                            raise
                        break
                    time.sleep(0.01 * (attempt + 1))
        finally:
            if tmp.exists():
                tmp.unlink()
