"""`mctl explain-local`: a replica's own decision for one request [REP-1] and the rows that produced it.

This is the local decision only, computed from the replica's rows at the tick; it never shows the authoritative
decision. Availability is shown beside it (an unavailable replica defers requests [BIZ-2]).
"""

from __future__ import annotations

import argparse
from typing import Any

from meridian.mctl._base import AT_DEFAULT, ReplaySnapshot, Tables, common, data_root, emit, replica_arg
from meridian.replicas import Replica


def _replica(replica_id: str, tables: Tables) -> Replica:
    replica = Replica(replica_id)
    for (account,), (row, _) in tables["accounts"].items():
        replica.accounts[account] = (row["subject_id"], row["enabled"])
    for key, (row, _) in tables["grants"].items():
        replica.grants[key] = (row["valid_from"], row["valid_until"])  # type: ignore[index]
    for key, (row, _) in tables["obo"].items():
        replica.obo[key] = (row["valid_from"], row["valid_until"])  # type: ignore[index]
    return replica


def _valid(row: dict[str, Any] | None, t: int) -> bool:
    return row is not None and row["valid_from"] <= t and (row["valid_until"] is None or t < row["valid_until"])


def _step(step: str, ok: bool, found: tuple[dict[str, Any], Any] | None, note: str) -> dict[str, Any]:
    row, ref = found if found is not None else (None, None)
    if isinstance(ref, str) and ref.startswith("replay-chg:"):
        ref = None
    return {"ref": ref, "step": step, "ok": ok, "row": row, "note": note}


def cmd_explain(args: argparse.Namespace) -> int:
    data = data_root(args)
    t = args.at
    snapshot = ReplaySnapshot(args.snapshot) if args.snapshot else None
    tables = snapshot.tables_at(args.replica, t) if snapshot else data.replica_log().tables_at(args.replica, t)
    replica = _replica(args.replica, tables)
    allowed = replica.local_decision(t, args.account, args.action, args.resource, args.obo)
    steps = []
    account = tables["accounts"].get((args.account,))
    enabled = account is not None and account[0]["enabled"]
    steps.append(_step("account", enabled, account,
                       "no row for the account" if account is None else
                       "row enabled" if enabled else "row disabled"))  # fmt: skip
    serves = replica._serves(args.action, args.resource)
    steps.append(_step("serves", serves, None,
                       f"{args.action} on {args.resource} is {'' if serves else 'not '}served by {args.replica}"))
    if account is not None:
        subject = account[0]["subject_id"]
        if args.obo is None:
            grant = tables["grants"].get((subject, args.action, args.resource))
            steps.append(_step("grant", _valid(grant[0] if grant else None, t), grant,
                               f"grant ({subject}, {args.action}, {args.resource})"))  # fmt: skip
        else:
            link = tables["obo"].get((subject, args.obo, args.action, args.resource))
            steps.append(_step("obo", _valid(link[0] if link else None, t), link,
                               f"obo ({subject} for {args.obo}, {args.action}, {args.resource})"))  # fmt: skip
            grant = tables["grants"].get((args.obo, args.action, args.resource))
            steps.append(_step("principal_grant", _valid(grant[0] if grant else None, t), grant,
                               f"grant ({args.obo}, {args.action}, {args.resource})"))  # fmt: skip
    available = data.available(args.replica, t) if snapshot is None else None
    steps.append({"ref": None, "step": "local_decision", "ok": allowed, "row": None,
                  "note": f"{args.replica} locally {'allows' if allowed else 'denies'} at tick {t}"
                  + ("" if available is None else "; replica available" if available
                     else "; replica unavailable at this tick (requests are deferred)")})  # fmt: skip
    return emit(args, steps, ["ref", "step", "ok", "row", "note"])


def register(sub: argparse._SubParsersAction) -> None:
    p = common(sub.add_parser(
        "explain-local", help="a replica's local decision [REP-1] and the rows behind it (never the authoritative one)",
    ))  # fmt: skip
    p.add_argument("replica", type=replica_arg, metavar="APP/REGION")
    p.add_argument("account")
    p.add_argument("action")
    p.add_argument("resource")
    p.add_argument("--obo", metavar="P", help="on_behalf_of principal")
    p.add_argument("--at", type=int, default=AT_DEFAULT, metavar="T", help="tick (default 1439, T0)")
    p.add_argument("--snapshot", metavar="DIR", help="read a replay (mctl history replay --out DIR) instead")
    p.set_defaults(func=cmd_explain)
