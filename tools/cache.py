"""A cache on disk: one JSON file per entry, easy to inspect and to delete."""

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any


class DiskCache:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.folder / f"{hashlib.sha256(key.encode()).hexdigest()[:32]}.json"

    def get(self, key: str, max_age_s: float | None = None) -> Any | None:
        try:
            entry = json.loads(self._path(key).read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if max_age_s is not None and time.time() - entry["at"] > max_age_s:
            return None
        return entry["value"]

    def set(self, key: str, value: Any) -> None:
        path = self._path(key)
        temporary = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        entry = {"key": key, "at": time.time(), "value": value}
        temporary.write_text(json.dumps(entry, ensure_ascii=False), "utf-8")
        os.replace(temporary, path)  # parallel workers never read half a file
