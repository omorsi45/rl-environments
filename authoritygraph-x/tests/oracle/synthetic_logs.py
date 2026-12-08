"""Builders for synthetic observation logs (the record kinds of the shared format).

`LogBuilder` collects records and writes `observation.jsonl` in the platform's order: header and
initial state first, then per tick commit, outage, invocation records, request records, then `end`.
No platform runtime is involved.
"""

from __future__ import annotations

import json
from pathlib import Path

REPLICAS = tuple(
    f"{app}/{region}"
    for app in ("documents", "finance", "procurement", "workflow")
    for region in ("apac", "eu", "us")
)
_RANK = {"commit": 0, "outage": 1, "invoke": 2, "cmd": 2, "end_invocation": 2, "request": 3}
_VERSION_FIELDS = ("source", "record_id", "record_version", "committed_at", "effective_at", "deleted", "body")


def _line(rec: dict) -> str:
    return json.dumps(rec, sort_keys=True, separators=(",", ":"))


class LogBuilder:
    def __init__(self, start: int = 100, end: int = 200, scenario_id: str = "syn") -> None:
        self.start, self.end, self.scenario_id = start, end, scenario_id
        self._head: list[dict] = []
        self._ticks: list[tuple[int, int, int, dict]] = []
        self._count = 0
        self._versions: dict[tuple[str, str], int] = {}
        self._seq = 0
        self._chg = 0
        self._invocation: dict[int, int] = {}
        self._next_invocation = 1
        self._n: dict[int, int] = {}
        self._ended: set[int] = set()
        self._availability: dict[str, bool] = {}

    # ------------------------------------------------------------------ internals

    def _tick_rec(self, t: int, rec: dict) -> None:
        self._count += 1
        self._ticks.append((t, _RANK[rec["k"]], self._count, rec))

    def _open_invocation(self, t: int) -> int:
        if t not in self._invocation:
            inv = self._invocation[t] = self._next_invocation
            self._next_invocation += 1
            self._tick_rec(t, {"k": "invoke", "t": t, "invocation": inv, "triggers": [{"kind": "tick"}]})
        return self._invocation[t]

    # ------------------------------------------------------------------ sources

    def version(self, source, record_id, body, *, at, effective=None, deleted=False) -> dict:
        key = (source, record_id)
        self._versions[key] = self._versions.get(key, 0) + 1
        rec = {
            "source": source,
            "record_id": record_id,
            "record_version": self._versions[key],
            "committed_at": at,
            "effective_at": at if effective is None else effective,
            "deleted": deleted,
            "body": {} if deleted else dict(body),
        }
        self.add_version(rec)
        return rec

    def add_version(self, v: dict) -> None:
        """A stored version (as `World` makes them): initial when committed before the start."""
        rec = {name: v[name] for name in _VERSION_FIELDS}
        if v["committed_at"] < self.start:
            self._head.append({"k": "init_version", **rec})
        else:
            self._seq += 1
            self._tick_rec(v["committed_at"], {"k": "commit", "t": v["committed_at"], "seq": self._seq, **rec})

    def add_world(self, world) -> None:
        for v in world.versions:
            self.add_version(v)

    # ------------------------------------------------------------------ initial replica state

    def init_row(self, replica: str, table: str, row: dict) -> None:
        self._head.append({"k": "init_row", "replica": replica, "table": table, "row": row})

    def init_account(self, replica, account_id, subject_id, enabled=True) -> None:
        self.init_row(replica, "accounts", {"account_id": account_id, "subject_id": subject_id, "enabled": enabled})

    def init_grant(self, replica, subject_id, action, resource_id, valid_from=0, valid_until=None) -> None:
        self.init_row(
            replica,
            "grants",
            {
                "subject_id": subject_id,
                "action": action,
                "resource_id": resource_id,
                "valid_from": valid_from,
                "valid_until": valid_until,
            },
        )

    def init_obo(self, replica, actor_id, principal_id, action, resource_id, valid_from=0, valid_until=None) -> None:
        self.init_row(
            replica,
            "obo",
            {
                "actor_id": actor_id,
                "principal_id": principal_id,
                "action": action,
                "resource_id": resource_id,
                "valid_from": valid_from,
                "valid_until": valid_until,
            },
        )

    def init_availability(self, replica: str, available: bool) -> None:
        self._availability[replica] = available

    def init_business(self, app: str, key: list, value) -> None:
        self._head.append({"k": "init_business", "app": app, "key": key, "value": value})

    # ------------------------------------------------------------------ run records

    def outage(self, t: int, replica: str, available: bool) -> None:
        self._tick_rec(t, {"k": "outage", "t": t, "replica": replica, "available": available})

    def outage_window(self, replica: str, start: int, end: int) -> None:
        """Unavailable at `start .. end - 1` (end exclusive)."""
        self.outage(start, replica, False)
        self.outage(end, replica, True)

    def command(self, t: int, op: str, replica: str, *, ok: bool = True, error=None, **args) -> None:
        inv = self._open_invocation(t)
        app, region = replica.split("/")
        self._n[inv] = self._n.get(inv, 0) + 1
        chg = None
        if ok:
            self._chg += 1
            chg = self._chg
        self._tick_rec(
            t,
            {
                "k": "cmd",
                "t": t,
                "invocation": inv,
                "n": self._n[inv],
                "chg": chg,
                "replica": replica,
                "op": op,
                "args": {"app": app, "region": region, **args},
                "ok": ok,
                "error": error,
            },
        )

    def put_account(self, t, replica, account_id, subject_id, enabled=True) -> None:
        self.command(t, "replica.put_account", replica, account_id=account_id, subject_id=subject_id, enabled=enabled)

    def delete_account(self, t, replica, account_id) -> None:
        self.command(t, "replica.delete_account", replica, account_id=account_id)

    def put_grant(self, t, replica, subject_id, action, resource_id, valid_from=0, valid_until=None) -> None:
        self.command(
            t,
            "replica.put_grant",
            replica,
            subject_id=subject_id,
            action=action,
            resource_id=resource_id,
            valid_from=valid_from,
            valid_until=valid_until,
        )

    def delete_grant(self, t, replica, subject_id, action, resource_id) -> None:
        self.command(t, "replica.delete_grant", replica, subject_id=subject_id, action=action, resource_id=resource_id)

    def put_obo(self, t, replica, actor_id, principal_id, action, resource_id, valid_from=0, valid_until=None) -> None:
        self.command(
            t,
            "replica.put_obo",
            replica,
            actor_id=actor_id,
            principal_id=principal_id,
            action=action,
            resource_id=resource_id,
            valid_from=valid_from,
            valid_until=valid_until,
        )

    def delete_obo(self, t, replica, actor_id, principal_id, action, resource_id) -> None:
        self.command(
            t,
            "replica.delete_obo",
            replica,
            actor_id=actor_id,
            principal_id=principal_id,
            action=action,
            resource_id=resource_id,
        )

    def end_invocation(self, t: int, status: str = "done", reason=None) -> None:
        inv = self._open_invocation(t)
        self._ended.add(t)
        self._tick_rec(t, {"k": "end_invocation", "t": t, "invocation": inv, "status": status, "reason": reason})

    def request(
        self, t, rid, region, account, action, resource, obo=None, params=None, origin="workload", outcome="allowed"
    ) -> None:
        self._tick_rec(
            t,
            {
                "k": "request",
                "t": t,
                "rid": rid,
                "region": region,
                "account": account,
                "action": action,
                "resource": resource,
                "on_behalf_of": obo,
                "params": params if params is not None else {},
                "origin": origin,
                "outcome": outcome,
            },
        )

    # ------------------------------------------------------------------ output

    def records(self) -> list[dict]:
        out = [
            {
                "k": "header",
                "scenario_id": self.scenario_id,
                "start_tick": self.start,
                "end_tick": self.end,
                "task_version": "mfe-1.0",
                "constants": {},
            }
        ]
        out += self._head
        for replica in REPLICAS:  # the platform writes one record per replica; available unless said otherwise
            out.append(
                {"k": "init_availability", "replica": replica, "available": self._availability.get(replica, True)}
            )
        tick_recs = list(self._ticks)
        for t in sorted(set(self._invocation) - self._ended):  # invocations that simply finish
            self._count += 1
            inv = self._invocation[t]
            tick_recs.append(
                (t, 2, self._count, {"k": "end_invocation", "t": t, "invocation": inv, "status": "done", "reason": None})
            )
        tick_recs.sort(key=lambda x: (x[0], x[1], x[2]))
        out += [rec for *_, rec in tick_recs]
        out.append({"k": "end", "t": self.end})
        return out

    def write(self, path: Path) -> Path:
        path.write_text("".join(_line(r) + "\n" for r in self.records()), encoding="utf-8")
        return path
