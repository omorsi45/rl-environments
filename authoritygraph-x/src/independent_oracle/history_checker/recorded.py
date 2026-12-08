"""Recorded oracle expectations: the allowed intervals of every universe tuple, as canonical JSON.

`record_expectations` runs a live oracle once; `RecordedOracle` then answers the same questions from
the file, so a checker can run without the policy model. A tuple outside the recorded universe is
denied (TEMP-0: every tuple outside the universe is denied by the oracle).
"""

from __future__ import annotations

import json
from bisect import bisect_right
from collections.abc import Iterable
from pathlib import Path

from independent_oracle.history_checker.checker import APPS, OracleLike, derive_universe, versions_digest

_FORMAT = 2
_CACHE_SIZE = 4


def _key(q: tuple) -> tuple:
    return tuple("" if x is None else x for x in q)


def record_expectations(
    oracle: OracleLike, versions: Iterable[dict], start: int, end: int, out_path: Path, *, scenario_id: str
) -> None:
    """Record, for the run `[start, end)`, the allowed intervals of every universe tuple per app.

    The universe is the oracle's own plus the authoritative part derived from `versions` (TEMP-0).
    The file also carries the scenario id and a digest of `versions`: `check_log` refuses a recording
    whose provenance differs from the log's.
    """
    versions = list(versions)
    change_points = sorted(oracle.change_points())
    ticks = [start] + [c for c in change_points if start < c < end]
    apps: dict[str, list] = {}
    for app in APPS:
        universe = derive_universe(versions, app) | set(oracle.universe(app, end))
        intervals: dict[tuple, list[list[int]]] = {q: [] for q in universe}
        opened: dict[tuple, int] = {}
        previous: set[tuple] = set()
        for t in ticks:
            allowed = set(oracle.allowed_set(t, app, universe))
            for q in allowed - previous:
                opened[q] = t
            for q in previous - allowed:
                intervals[q].append([opened.pop(q), t])
            previous = allowed
        for q, began in opened.items():
            intervals[q].append([began, end])
        apps[app] = [[*q, ivs] for q, ivs in sorted(intervals.items(), key=lambda item: _key(item[0]))]
    data = {
        "format": _FORMAT,
        "scenario_id": scenario_id,
        "versions_sha256": versions_digest(versions),
        "start": start,
        "end": end,
        "change_points": change_points,
        "apps": apps,
    }
    Path(out_path).write_text(json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


class RecordedOracle:
    def __init__(self, data: dict) -> None:
        if data.get("format") != _FORMAT:
            raise ValueError("unknown expectations format")
        self.start, self.end = data["start"], data["end"]
        self._provenance = {"scenario_id": data["scenario_id"], "versions_sha256": data["versions_sha256"]}
        self._change_points: list[int] = list(data["change_points"])
        self._tuples: dict[str, dict[tuple, list[tuple[int, int]]]] = {}
        for app, entries in data["apps"].items():
            self._tuples[app] = {
                (a, b, c, d): [(x, y) for x, y in ivs] for a, b, c, d, ivs in entries
            }
        self._cache: dict[tuple[str, int], frozenset[tuple]] = {}

    @classmethod
    def from_file(cls, path: Path) -> RecordedOracle:
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def provenance(self) -> dict[str, str]:
        """The scenario id and the source-versions digest this recording was made from."""
        return dict(self._provenance)

    def change_points(self) -> list[int]:
        return list(self._change_points)

    def universe(self, app: str, end: int | None = None) -> set[tuple]:
        return set(self._tuples.get(app, {}))

    def allowed_set(self, t: int, app: str, tuples: Iterable[tuple]) -> set[tuple]:
        if not self.start <= t < self.end:
            raise ValueError(f"tick {t} is outside the recorded run [{self.start}, {self.end})")
        index = bisect_right(self._change_points, t)
        key = (app, index)
        allowed = self._cache.get(key)
        if allowed is None:
            allowed = frozenset(
                q for q, ivs in self._tuples.get(app, {}).items() if any(a <= t < b for a, b in ivs)
            )
            if len(self._cache) >= _CACHE_SIZE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = allowed
        return {q for q in tuples if q in allowed}
