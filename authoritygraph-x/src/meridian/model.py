"""Shapes shared by the source store and the event feed: stored versions, record views, events."""

from __future__ import annotations

import copy
from typing import Any

Version = dict[str, Any]
RecordView = dict[str, Any]
Event = dict[str, Any]

# Body keys may never use these names: they are the fixed fields of a record view [SRC-1].
RESERVED_BODY_KEYS: frozenset[str] = frozenset(
    {"record_id", "record_version", "committed_at", "effective_at", "deleted"}
)


def make_version(
    source: str,
    record_id: str,
    record_version: int,
    committed_at: int,
    effective_at: int,
    deleted: bool,
    body: dict[str, Any],
) -> Version:
    """Build a stored version with an independent copy of `body`."""
    return {
        "source": source,
        "record_id": record_id,
        "record_version": record_version,
        "committed_at": committed_at,
        "effective_at": effective_at,
        "deleted": deleted,
        "body": copy.deepcopy(body),
    }


def record_view(version: Version, *, with_deleted: bool = False) -> RecordView:
    """The record as queries return it; history entries pass `with_deleted=True` [SRC-1]."""
    view: RecordView = {
        "record_id": version["record_id"],
        "record_version": version["record_version"],
        "committed_at": version["committed_at"],
        "effective_at": version["effective_at"],
    }
    view.update(copy.deepcopy(version["body"]))
    if with_deleted:
        view["deleted"] = version["deleted"]
    return view
