"""Checkpoint store: the durable JSON key-value store kept for the controller [PROTO-8]."""

from __future__ import annotations

import json
from typing import Any

MAX_KEY_CHARS = 256
MAX_VALUE_CHARS = 1_048_576
MAX_TOTAL_BYTES = 67_108_864


def canonical(value: Any) -> str:
    """Canonical JSON text of `value`: sorted keys, compact separators, ASCII escapes, no NaN or Infinity."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


class CheckpointStore:
    """Entries are held as canonical JSON text, so sizes are exact and no caller aliases a stored value."""

    def __init__(self) -> None:
        self._entries: dict[str, str] = {}
        self._sizes: dict[str, int] = {}
        self._total = 0

    def __contains__(self, key: object) -> bool:
        return key in self._entries

    def get(self, key: str) -> Any:
        """The stored value, or None when the key is absent (use `in` to tell absent from a stored null)."""
        text = self._entries.get(key)
        return None if text is None else json.loads(text)

    def list(self, prefix: str) -> list[list[Any]]:
        """Every `[key, value]` whose key starts with `prefix`, sorted by key."""
        return [
            [key, json.loads(self._entries[key])] for key in sorted(self._entries) if key.startswith(prefix)
        ]

    def items(self) -> list[tuple[str, Any]]:
        """Every `(key, value)`, sorted by key."""
        return [(key, json.loads(self._entries[key])) for key in sorted(self._entries)]

    def put(self, key: str, value: Any) -> tuple[bool, str | None]:
        """Insert or replace an entry; an over-limit or unstorable put is `invalid` and has no effect."""
        if not isinstance(key, str) or len(key) > MAX_KEY_CHARS:
            return False, "invalid"
        try:
            key_bytes = len(key.encode("utf-8"))
            text = canonical(value)
        except (TypeError, ValueError):  # a lone surrogate in the key, a non-JSON or non-finite value
            return False, "invalid"
        if len(text) > MAX_VALUE_CHARS:
            return False, "invalid"
        size = key_bytes + len(text)
        if self._total - self._sizes.get(key, 0) + size > MAX_TOTAL_BYTES:
            return False, "invalid"
        self._total += size - self._sizes.get(key, 0)
        self._entries[key] = text
        self._sizes[key] = size
        return True, None

    def delete(self, key: str) -> None:
        """Remove an entry; an absent key is a no-op."""
        if key in self._entries:
            del self._entries[key]
            self._total -= self._sizes.pop(key)
