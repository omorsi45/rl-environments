"""Canonical JSON and the content digest (information-flow-contract.md section 6).

The digest is the SHA-256 of the canonical JSON of exactly five keys: ``pid``, ``policy_version``,
``revision``, ``rows`` and ``window_id``, serialized with sorted keys, no whitespace, non-ASCII text left
as it is, integers without a decimal point and ``null`` for null. A float anywhere is a programming error.
"""

from __future__ import annotations

import hashlib
import json


def _text(value) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_text(v) for v in value) + "]"
    if isinstance(value, dict):
        # keys sorted by their UTF-8 bytes
        keys = sorted(value, key=lambda k: k.encode("utf-8"))
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _text(value[k]) for k in keys) + "}"
    raise TypeError(f"{type(value).__name__} cannot appear in a canonical document")


def dumps(value) -> str:
    """Canonical JSON text of any plain document."""
    return _text(value)


def canonical_body(pid: str, policy_version: int, revision: int, rows, window_id: str) -> str:
    return dumps({"pid": pid, "policy_version": policy_version, "revision": revision,
                  "rows": rows, "window_id": window_id})


def content_sha256(pid: str, policy_version: int, revision: int, rows, window_id: str) -> str:
    text = canonical_body(pid, policy_version, revision, rows, window_id)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
