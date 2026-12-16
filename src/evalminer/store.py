"""A content-keyed JSON cache. A miss, or a file that no longer parses, recomputes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Callable

from pydantic import JsonValue

_SAFE_KEY = re.compile(r"[A-Za-z0-9._-]{1,128}")
_MISS = object()


def write_atomic(path: Path, text: str) -> None:
    """Readers see the old file or the new one, never half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # A name per write, not per process: two threads writing one key must not share a scratch file.
    scratch = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        scratch.write_text(text)
        os.replace(scratch, path)
    except BaseException:
        scratch.unlink(missing_ok=True)
        raise


class Store:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _path(self, namespace: str, key: str) -> Path:
        name = key if _SAFE_KEY.fullmatch(key) else hashlib.sha256(key.encode()).hexdigest()
        return self.root / namespace / f"{name}.json"

    def get(self, namespace: str, key: str, default: JsonValue = None) -> JsonValue:
        try:
            return json.loads(self._path(namespace, key).read_text())
        except (OSError, ValueError):
            return default

    def put(self, namespace: str, key: str, value: JsonValue) -> None:
        write_atomic(self._path(namespace, key), json.dumps(value, ensure_ascii=False))

    def memo(self, namespace: str, key: str, compute: Callable[[], JsonValue]) -> JsonValue:
        hit = self.get(namespace, key, _MISS)  # type: ignore[arg-type]
        if hit is not _MISS:
            return hit
        value = compute()
        self.put(namespace, key, value)
        return value
