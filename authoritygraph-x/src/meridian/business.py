"""The business layer: request outcomes, effects, separation of duties, and workflow steps [BIZ-1..BIZ-4, AUTH-8].

`BusinessEngine` is the runtime's business hook (`runtime.BusinessHook`). It decides a request in the order of
[BIZ-2] (deferred, denied, rejected, allowed), applies the effect of an allowed request to `state.business`, and
issues the steps of a workflow run one tick later [BIZ-3]. It reads the platform's sources and replicas through
`PlatformState` and keeps every other fact in `state.business`, so a snapshot carries all of it (`operations.md`,
section "Business state in a snapshot").
"""

from __future__ import annotations

from typing import Any

from meridian.constants import WORKFLOW_RUNNER_ACCOUNT, app_of_action
from meridian.state import PlatformState, business_key

__all__ = ["BusinessEngine"]

_PENDING_STEPS = ("workflow", business_key("pending_steps"))
_ORIGIN_PREFIX = "workflow:"
_PERSON_PREFIX = "P-"


class _Rejected(Exception):
    """A business rule of [BIZ-3] or [AUTH-8] rejects the request; nothing has been changed yet."""


def _str_param(request: dict[str, Any], name: str) -> str:
    """The string `params[name]` a rule needs; a missing or non-string value rejects the request [BIZ-2]."""
    params = request["params"]
    value = params.get(name) if isinstance(params, dict) else None
    if not isinstance(value, str):
        raise _Rejected
    return value


def _substitute(value: Any, run: str) -> Any:
    """`value` with `{run}` replaced by `run` in every string value, at any depth [BIZ-3]."""
    if isinstance(value, str):
        return value.replace("{run}", run)
    if isinstance(value, list):
        return [_substitute(item, run) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, run) for key, item in value.items()}
    return value


class BusinessEngine:
    """Executes requests against `state` and schedules workflow steps; construct it with the run's state."""

    def __init__(self, state: PlatformState) -> None:
        self._state = state

    # --- the hook ---------------------------------------------------------------------------------------

    def scheduled_steps(self, t: int) -> list[dict[str, Any]]:
        """The workflow step requests due at tick `t`, in execution order [BIZ-1], removed from the state.

        The steps are the `["pending_steps"]` row: those of runs executed in the previous tick, or those a
        snapshot inherited [BIZ-2]. Steps due later stay in the row.
        """
        rows = self._state.business.pop(_PENDING_STEPS, None) or []
        later = [step for step in rows if step["tick"] > t]
        if later:
            self._state.business[_PENDING_STEPS] = later
        return [step for step in rows if step["tick"] <= t]

    def execute(
        self, state: PlatformState, request: dict[str, Any], t: int
    ) -> tuple[str, dict[str, Any] | None]:
        """Decide one request, apply its effect, and return `(outcome, effect)` [BIZ-2]."""
        assert state is self._state, "the engine executes only against the state it was built with"
        try:
            app = app_of_action(request["action"])
        except KeyError:
            # Not a catalog action: [AUTH-0] denies it and no replica serves it.
            outcome, effect = "denied", None
        else:
            outcome, effect = self._decide(state, app, request, t)
        origin = request.get("origin")
        if isinstance(origin, str) and origin.startswith(_ORIGIN_PREFIX):
            self._record_step_outcome(state, origin[len(_ORIGIN_PREFIX) :], outcome)
        return outcome, effect

    # --- outcomes ---------------------------------------------------------------------------------------

    def _decide(
        self, state: PlatformState, app: str, request: dict[str, Any], t: int
    ) -> tuple[str, dict[str, Any] | None]:
        replica = state.replicas.get(f"{app}/{request['region']}")
        if not replica.available:
            return "deferred", None
        allowed = replica.local_decision(
            t, request["account"], request["action"], request["resource"], request["on_behalf_of"]
        )
        if not allowed:
            return "denied", None
        subject = self._subject(state, replica, request, t)
        principal = subject if request["on_behalf_of"] is None else request["on_behalf_of"]
        try:
            effect = self._apply(state, request, subject, principal, t)
        except _Rejected:
            return "rejected", None
        return "allowed", effect

    @staticmethod
    def _subject(state: PlatformState, replica: Any, request: dict[str, Any], t: int) -> str:
        """The acting subject: the account's `subject_id` in the `accounts` source at `t`, else the one of the
        account's row on the executing replica [BIZ-2]. The replica row exists: the local decision allowed."""
        record = state.sources.get("accounts", request["account"], t)
        if record is not None and isinstance(record.get("subject_id"), str):
            return record["subject_id"]
        return replica.accounts[request["account"]][0]

    # --- rules and effects [BIZ-3] ----------------------------------------------------------------------

    def _apply(
        self, state: PlatformState, request: dict[str, Any], subject: str, principal: str, t: int
    ) -> dict[str, Any] | None:
        """Check the rules of the request's action; if none rejects, apply its effect and return it.

        Every check comes before the first write, so a rejected request changes nothing.
        """
        action, resource = request["action"], request["resource"]
        if action == "documents.modify":
            revision = self._get(state, "documents", "revision", resource, default=0) + 1
            self._put(state, "documents", revision, "revision", resource)
            return {"revision": revision}
        if action == "documents.approve":
            return self._approve(state, request, subject, principal, t, None, "documents.approve", resource)
        if action == "finance.create":
            record = _str_param(request, "record")
            if self._get(state, "finance", "finance_record", record) is not None:
                raise _Rejected
            self._put(state, "finance", {"resource": resource, "creator": principal}, "finance_record", record)
            return {"record": record, "resource": resource, "creator": principal}
        if action in ("finance.review", "finance.approve"):
            record = _str_param(request, "record")
            row = self._get(state, "finance", "finance_record", record)
            if row is None:
                raise _Rejected
            if action == "finance.review":
                return None
            return self._approve(
                state, request, subject, principal, t, row.get("creator"), "finance.approve", record
            )
        if action == "procurement.create_order":
            order, supplier = _str_param(request, "order"), _str_param(request, "supplier")
            if self._get(state, "procurement", "order", order) is not None:
                raise _Rejected
            self._put(
                state, "procurement", {"resource": resource, "supplier": supplier, "creator": principal},
                "order", order,
            )  # fmt: skip
            if self._get(state, "procurement", "supplier", resource, supplier) is None:
                self._put(state, "procurement", {"creator": principal}, "supplier", resource, supplier)
            return {"order": order, "resource": resource, "supplier": supplier, "creator": principal}
        if action == "procurement.approve_supplier":
            supplier = _str_param(request, "supplier")
            row = self._get(state, "procurement", "supplier", resource, supplier)
            if row is None:
                raise _Rejected
            return self._approve(
                state, request, subject, principal, t, row.get("creator"), "procurement.approve_supplier",
                resource, supplier,
            )  # fmt: skip
        if action == "workflow.run":
            return self._start_run(state, request, t)
        return None  # documents.read, workflow.define: only the audit record

    # --- separation of duties [AUTH-8] ------------------------------------------------------------------

    def _approve(
        self,
        state: PlatformState,
        request: dict[str, Any],
        subject: str,
        principal: str,
        t: int,
        creator: str | None,
        action: str,
        *key: str,
    ) -> dict[str, Any]:
        """Accept an approval of the key `(action, *key)` or reject it; return its effect."""
        app = action.split(".")[0]
        row = self._get(state, app, "approvals", action, *key) or {"accepted": [], "approved": False}
        if row["approved"]:
            raise _Rejected
        participants = {principal}
        if subject.startswith(_PERSON_PREFIX):
            participants.add(subject)
        if creator is not None and creator in participants:
            raise _Rejected
        if any(participants & set(earlier["participants"]) for earlier in row["accepted"]):
            raise _Rejected
        accepted = [*row["accepted"], {"rid": request["rid"], "participants": sorted(participants)}]
        threshold = 2 if action in self._sensitive(state, t) else 1
        approved = len(accepted) >= threshold
        self._put(state, app, {"accepted": accepted, "approved": approved}, "approvals", action, *key)
        return {"approved": approved, "accepted": len(accepted), "participants": sorted(participants)}

    @staticmethod
    def _sensitive(state: PlatformState, t: int) -> list[str]:
        """The `sensitive` list of the policy selected at `t` [AUTH-10]."""
        policies = state.sources.current("policies", t).values()
        selected = max(
            policies, key=lambda p: (p["effective_at"], p["committed_at"], p["record_id"]), default=None
        )
        sensitive = selected.get("sensitive") if selected is not None else None
        return sensitive if isinstance(sensitive, list) else []

    # --- workflow runs [BIZ-3] --------------------------------------------------------------------------

    def _start_run(self, state: PlatformState, request: dict[str, Any], t: int) -> dict[str, Any]:
        """Create the run's record and schedule its steps for the next tick."""
        run = request["rid"]
        record = state.sources.get("resources", request["resource"], t)
        attributes = record.get("attributes") if record is not None else None
        attributes = attributes if isinstance(attributes, dict) else {}
        owner = attributes.get("owner") if record is not None else None
        raw_steps = attributes.get("steps", [])  # absent: no steps; present but not a list: malformed [SRC-2]
        if not isinstance(raw_steps, list):
            raise ValueError(f"workflow {request['resource']} steps is not a list: {raw_steps!r}")
        steps = []
        for index, step in enumerate(raw_steps):
            if not (
                isinstance(step, dict)
                and isinstance(step.get("action"), str)
                and isinstance(step.get("resource_id"), str)
                and isinstance(step.get("params"), dict)
            ):
                raise ValueError(f"workflow {request['resource']} step {index} is malformed: {step!r}")  # [SRC-2]
            steps.append(
                {
                    "rid": f"{run}.s{index}",
                    "tick": t + 1,
                    "region": request["region"],
                    "account": WORKFLOW_RUNNER_ACCOUNT,
                    "action": step["action"],
                    "resource": step["resource_id"],
                    "on_behalf_of": owner,
                    "params": _substitute(step["params"], run),
                    "origin": f"{_ORIGIN_PREFIX}{run}",
                }
            )
        self._put(
            state, "workflow", {"tick": t, "region": request["region"], "owner": owner, "outcomes": []},
            "run", run,
        )  # fmt: skip
        if steps:
            state.business[_PENDING_STEPS] = [*state.business.get(_PENDING_STEPS, []), *steps]
        return {"run": run, "owner": owner, "steps": len(steps)}

    def _record_step_outcome(self, state: PlatformState, run: str, outcome: str) -> None:
        """Append a step's outcome to its run's record, in the order the steps execute (step order)."""
        row = self._get(state, "workflow", "run", run)
        if row is not None:
            self._put(state, "workflow", {**row, "outcomes": [*row.get("outcomes", []), outcome]}, "run", run)

    # --- business rows ----------------------------------------------------------------------------------

    @staticmethod
    def _get(state: PlatformState, app: str, *parts: Any, default: Any = None) -> Any:
        return state.business.get((app, business_key(*parts)), default)

    @staticmethod
    def _put(state: PlatformState, app: str, value: Any, *parts: Any) -> None:
        state.business[(app, business_key(*parts))] = value
