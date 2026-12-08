"""Versioned authoritative sources and the SRC-1 current state rule."""

from __future__ import annotations

import copy
from typing import Any

from meridian.constants import SOURCES
from meridian.model import RESERVED_BODY_KEYS, RecordView, Version, make_version, record_view


class SourceStore:
    """Every source as a versioned log of records; versions are append-only."""

    def __init__(self) -> None:
        self._log: list[Version] = []
        self._by_record: dict[tuple[str, str], list[Version]] = {}
        self._by_source: dict[str, dict[str, list[Version]]] = {}

    def commit(
        self,
        tick: int,
        source: str,
        record_id: str,
        body: dict[str, Any],
        effective_at: int | None = None,
        deleted: bool = False,
    ) -> Version:
        """Commit one version at `tick`; `record_version` is the record's previous maximum plus one."""
        if source not in SOURCES:
            raise ValueError(f"unknown source {source!r}")
        clash = RESERVED_BODY_KEYS.intersection(body)
        if clash:
            raise ValueError(f"body keys use reserved names: {sorted(clash)}")
        if deleted and body:
            raise ValueError("a deleted version has an empty body")
        existing = self._by_record.get((source, record_id), [])
        version = make_version(
            source,
            record_id,
            len(existing) + 1,
            tick,
            tick if effective_at is None else effective_at,
            deleted,
            body,
        )
        self._append(version)
        return copy.deepcopy(version)

    def load_versions(self, versions: list[Version]) -> None:
        """Append stored versions, given in commit order (a snapshot's `versions` table)."""
        for stored in versions:
            expected = len(self._by_record.get((stored["source"], stored["record_id"]), [])) + 1
            if stored["record_version"] != expected:
                raise ValueError(
                    f"{stored['source']}:{stored['record_id']} record_version "
                    f"{stored['record_version']} where {expected} is next"
                )
            self._append(
                make_version(
                    stored["source"],
                    stored["record_id"],
                    stored["record_version"],
                    stored["committed_at"],
                    stored["effective_at"],
                    stored["deleted"],
                    stored["body"],
                )
            )

    def _append(self, version: Version) -> None:
        self._log.append(version)
        self._by_record.setdefault((version["source"], version["record_id"]), []).append(version)
        self._by_source.setdefault(version["source"], {}).setdefault(version["record_id"], []).append(version)

    @staticmethod
    def _current_version(versions: list[Version], tick: int) -> Version | None:
        """Highest `record_version` among versions committed and effective at `tick` [SRC-1]."""
        best: Version | None = None
        for candidate in versions:
            if candidate["committed_at"] <= tick and candidate["effective_at"] <= tick:
                if best is None or candidate["record_version"] > best["record_version"]:
                    best = candidate
        return best

    def current(self, source: str, tick: int) -> dict[str, RecordView]:
        """Record views of every record of `source` that exists at `tick`, sorted by record id."""
        records = self._by_source.get(source, {})
        views: dict[str, RecordView] = {}
        for record_id in sorted(records):
            version = self._current_version(records[record_id], tick)
            if version is not None and not version["deleted"]:
                views[record_id] = record_view(version)
        return views

    def get(self, source: str, record_id: str, tick: int) -> RecordView | None:
        """The record view of one record at `tick`, or None when it does not exist."""
        version = self._current_version(self._by_record.get((source, record_id), []), tick)
        if version is None or version["deleted"]:
            return None
        return record_view(version)

    def history(self, source: str, record_id: str, tick: int) -> list[RecordView]:
        """Every version committed at or before `tick` (future-dated included), oldest first."""
        return [
            record_view(version, with_deleted=True)
            for version in self._by_record.get((source, record_id), [])
            if version["committed_at"] <= tick
        ]

    def version(self, source: str, record_id: str, record_version: int) -> Version | None:
        """One stored version by its identity, or None."""
        versions = self._by_record.get((source, record_id), [])
        if 1 <= record_version <= len(versions):
            return copy.deepcopy(versions[record_version - 1])
        return None

    def versions(self) -> list[Version]:
        """Every stored version in commit order."""
        return copy.deepcopy(self._log)

    def effective_ticks(self) -> set[int]:
        """The `effective_at` of every stored version: the ticks at which a version may start to apply."""
        return {version["effective_at"] for version in self._log}
