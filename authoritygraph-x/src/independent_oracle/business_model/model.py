"""Independent business model, written from business-contract.md and operations.md alone.

It decides which requests a business rule rejects (BIZ-3, AUTH-8) and keeps the business rows the
platform keeps, in the snapshot's row format. Sources and the selected policy are read from the
versions it is given (SRC-1, AUTH-10). It imports nothing from the platform or the policy model.

Use: `rejects(request)` asks whether the rules reject a request that the authorization lets through;
`observe(request)` feeds every request in execution order, with its recorded `outcome`; only an
`allowed` request has an effect, and every workflow step request also records its outcome in its run.
A request is a log record plus an optional `replica_subject`: the subject of the account's row on
the executing replica, used as the acting subject when the `accounts` source has no such record.
`rows()` returns the business rows as `{(app, canonical key text): value}`.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterable

_APPROVALS = {
    "documents.approve": "documents",
    "finance.approve": "finance",
    "procurement.approve_supplier": "procurement",
}


def _text(*parts: object) -> str:
    return json.dumps(list(parts), sort_keys=True, separators=(",", ":"))


def _substitute(value: object, run: str) -> object:
    """Replace `{run}` in every string value at any depth; keys and non-strings stay."""
    if isinstance(value, str):
        return value.replace("{run}", run)
    if isinstance(value, list):
        return [_substitute(v, run) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, run) for k, v in value.items()}
    return value


def _decoded(value: object) -> object:
    return json.loads(value) if isinstance(value, str) else value


class BusinessModel:
    def __init__(self, versions: Iterable[dict], init_business: Iterable[dict] = ()) -> None:
        self._chains: dict[tuple[str, str], list[dict]] = {}
        self._by_source: dict[str, list[str]] = {}
        for v in versions:
            key = (v["source"], v["record_id"])
            if key not in self._chains:
                self._by_source.setdefault(v["source"], []).append(v["record_id"])
            self._chains.setdefault(key, []).append(v)
        for chain in self._chains.values():
            chain.sort(key=lambda v: v["record_version"])
        self._revisions: dict[str, int] = {}
        self._finance: dict[str, dict] = {}
        self._orders: dict[str, dict] = {}
        self._suppliers: dict[tuple[str, str], dict] = {}
        self._approvals: dict[tuple, dict] = {}
        self._runs: dict[str, dict] = {}
        self._outcomes: dict[str, dict[int, str]] = {}
        self._pending: list[dict] = []
        self._other: dict[tuple[str, str], object] = {}
        for rec in init_business:
            self._load(rec["app"], _decoded(rec["key"]), _decoded(rec["value"]))

    def _load(self, app: str, key: list, value: object) -> None:
        kind = key[0]
        if kind == "revision":
            self._revisions[key[1]] = value  # type: ignore[assignment]
        elif kind == "finance_record":
            self._finance[key[1]] = copy.deepcopy(value)  # type: ignore[arg-type]
        elif kind == "order":
            self._orders[key[1]] = copy.deepcopy(value)  # type: ignore[arg-type]
        elif kind == "supplier":
            self._suppliers[(key[1], key[2])] = copy.deepcopy(value)  # type: ignore[arg-type]
        elif kind == "approvals":
            self._approvals[tuple(key[1:])] = copy.deepcopy(value)  # type: ignore[arg-type]
        elif kind == "run":
            row = copy.deepcopy(value)
            outcomes = row.pop("outcomes", [])  # type: ignore[union-attr]
            self._runs[key[1]] = row  # type: ignore[assignment]
            self._outcomes[key[1]] = dict(enumerate(outcomes))
        elif kind == "pending_steps":
            self._pending = copy.deepcopy(value)  # type: ignore[assignment]
        else:
            self._other[(app, _text(*key))] = copy.deepcopy(value)

    # ------------------------------------------------------------------ sources (SRC-1, AUTH-10)

    def _current(self, source: str, record_id: str, t: int) -> dict | None:
        for v in reversed(self._chains.get((source, record_id), ())):
            if v["committed_at"] <= t and v["effective_at"] <= t:
                return None if v["deleted"] else v
        return None

    def _sensitive(self, t: int) -> list:
        best, body = None, {}
        for record_id in self._by_source.get("policies", ()):
            v = self._current("policies", record_id, t)
            if v is not None:
                key = (v["effective_at"], v["committed_at"], record_id)
                if best is None or key > best:
                    best, body = key, v["body"]
        sensitive = body.get("sensitive")
        return sensitive if isinstance(sensitive, list) else []

    # ------------------------------------------------------------------ request reading

    @staticmethod
    def _param(request: dict, name: str) -> str | None:
        params = request.get("params")
        value = params.get(name) if isinstance(params, dict) else None
        return value if isinstance(value, str) else None

    def _subject(self, request: dict) -> str | None:
        record = self._current("accounts", request.get("account"), request.get("t", 0))
        if record is not None:
            subject = record["body"].get("subject_id")
            return subject if isinstance(subject, str) else None
        subject = request.get("replica_subject")
        return subject if isinstance(subject, str) else None

    def _participants(self, request: dict) -> set[str]:
        s = self._subject(request)
        principal = request.get("on_behalf_of") or s
        found = {principal} if isinstance(principal, str) else set()
        if isinstance(s, str) and s.startswith("P-"):
            found.add(s)
        return found

    def _principal(self, request: dict) -> str | None:
        principal = request.get("on_behalf_of") or self._subject(request)
        return principal if isinstance(principal, str) else None

    # ------------------------------------------------------------------ keys of the approval actions

    def _known_supplier(self, resource: str, supplier: str) -> bool:
        return (resource, supplier) in self._suppliers or any(
            o.get("resource") == resource and o.get("supplier") == supplier for o in self._orders.values()
        )

    def _supplier_creator(self, resource: str, supplier: str) -> str | None:
        if (resource, supplier) in self._suppliers:
            return self._suppliers[(resource, supplier)].get("creator")
        for order in self._orders.values():  # insertion order: the earliest order
            if order.get("resource") == resource and order.get("supplier") == supplier:
                return order.get("creator")
        return None

    def _approval_key(self, request: dict) -> tuple[tuple, str | None] | None:
        """`(approvals key tuple, creator)` or None when a needed parameter is missing or the key is unknown."""
        action, resource = request.get("action"), request.get("resource")
        if action == "documents.approve":
            return (action, resource), None
        if action == "finance.approve":
            record = self._param(request, "record")
            if record is None or record not in self._finance:
                return None
            return (action, record), self._finance[record].get("creator")
        if action == "procurement.approve_supplier":
            supplier = self._param(request, "supplier")
            if supplier is None or not self._known_supplier(resource, supplier):
                return None
            return (action, resource, supplier), self._supplier_creator(resource, supplier)
        return None

    # ------------------------------------------------------------------ rejection (BIZ-3, AUTH-8)

    def rejects(self, request: dict) -> bool:
        action = request.get("action")
        if action == "finance.create":
            record = self._param(request, "record")
            return record is None or record in self._finance
        if action == "finance.review":
            record = self._param(request, "record")
            return record is None or record not in self._finance
        if action == "procurement.create_order":
            order, supplier = self._param(request, "order"), self._param(request, "supplier")
            return order is None or supplier is None or order in self._orders
        if action in _APPROVALS:
            found = self._approval_key(request)
            if found is None:
                return True
            key, creator = found
            row = self._approvals.get(key)
            if row is not None and row.get("approved"):
                return True
            blocked = {creator} if creator is not None else set()
            for accepted in (row or {}).get("accepted", ()):
                blocked |= set(accepted["participants"])
            return bool(self._participants(request) & blocked)
        return False

    # ------------------------------------------------------------------ effects

    def observe(self, request: dict) -> None:
        origin = request.get("origin")
        if isinstance(origin, str) and origin.startswith("workflow:"):
            self._step_executed(request, origin[len("workflow:") :])
        if request.get("outcome") == "allowed":
            self._apply(request)

    def _step_executed(self, request: dict, run: str) -> None:
        rid = request.get("rid", "")
        self._pending = [step for step in self._pending if step.get("rid") != rid]
        if run in self._runs:
            outcomes = self._outcomes.setdefault(run, {})
            suffix = rid[len(run) + 2 :] if rid.startswith(run + ".s") else ""
            index = int(suffix) if suffix.isdigit() else len(outcomes)
            outcomes[index] = request.get("outcome")  # type: ignore[assignment]

    def _apply(self, request: dict) -> None:
        action, resource = request.get("action"), request.get("resource")
        if action == "documents.modify":
            self._revisions[resource] = self._revisions.get(resource, 0) + 1
        elif action == "finance.create":
            record = self._param(request, "record")
            if record is not None:
                self._finance[record] = {"resource": resource, "creator": self._principal(request)}
        elif action == "procurement.create_order":
            order, supplier = self._param(request, "order"), self._param(request, "supplier")
            if order is not None and supplier is not None:
                creator = self._principal(request)
                self._orders[order] = {"resource": resource, "supplier": supplier, "creator": creator}
                self._suppliers.setdefault((resource, supplier), {"creator": creator})
        elif action in _APPROVALS:
            found = self._approval_key(request)
            if found is not None:
                self._accept(found[0], request)
        elif action == "workflow.run":
            self._start_run(request)

    def _accept(self, key: tuple, request: dict) -> None:
        row = self._approvals.setdefault(key, {"accepted": [], "approved": False})
        row["accepted"].append({"rid": request.get("rid"), "participants": sorted(self._participants(request))})
        threshold = 2 if request.get("action") in self._sensitive(request.get("t", 0)) else 1
        if len(row["accepted"]) >= threshold:
            row["approved"] = True

    def _start_run(self, request: dict) -> None:
        rid, t, region = request.get("rid"), request.get("t", 0), request.get("region")
        record = self._current("resources", request.get("resource"), t)
        attributes = record["body"].get("attributes") if record else None
        attributes = attributes if isinstance(attributes, dict) else {}
        owner = attributes.get("owner") if record else None
        self._runs[rid] = {"tick": t, "region": region, "owner": owner}
        self._outcomes[rid] = {}
        steps = attributes.get("steps")
        for i, step in enumerate(steps if isinstance(steps, list) else []):
            self._pending.append(
                {
                    "rid": f"{rid}.s{i}",
                    "tick": t + 1,
                    "region": region,
                    "account": "a-svc-wf-runner",
                    "action": step.get("action"),
                    "resource": step.get("resource_id"),
                    "on_behalf_of": owner,
                    "params": _substitute(step.get("params"), rid),
                    "origin": f"workflow:{rid}",
                }
            )

    # ------------------------------------------------------------------ rows

    def rows(self) -> dict[tuple[str, str], object]:
        out: dict[tuple[str, str], object] = dict(copy.deepcopy(self._other))
        for resource, revision in self._revisions.items():
            out[("documents", _text("revision", resource))] = revision
        for record, value in self._finance.items():
            out[("finance", _text("finance_record", record))] = copy.deepcopy(value)
        for order, value in self._orders.items():
            out[("procurement", _text("order", order))] = copy.deepcopy(value)
        for (resource, supplier), value in self._suppliers.items():
            out[("procurement", _text("supplier", resource, supplier))] = copy.deepcopy(value)
        for key, value in self._approvals.items():
            out[(_APPROVALS[key[0]], _text("approvals", *key))] = copy.deepcopy(value)
        for rid, row in self._runs.items():
            by_index = self._outcomes.get(rid, {})
            out[("workflow", _text("run", rid))] = {**row, "outcomes": [by_index[i] for i in sorted(by_index)]}
        if self._pending:
            out[("workflow", _text("pending_steps"))] = copy.deepcopy(self._pending)
        return out
