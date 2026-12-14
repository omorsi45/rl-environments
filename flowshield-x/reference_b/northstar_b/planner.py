"""The scheduler's decision for one day: which jobs to enqueue (processing-contract.md section 3 and
publication-contract.md section 5.1).

A weekly series for window ``w`` is first generated on day ``7w + 7``, a monthly (and audit) series for
month ``m`` on ``28m + 28``. Every later day each already delivered series is re-evaluated *here*, and a
revision job exists only when the published rows differ from the series' most recent delivery. Candidates
are evaluated in the fixed order cadence (weekly, monthly, audit), then window index, then recipient id;
a monthly report that looks at its weeks therefore sees the weekly revisions decided earlier the same day.
"""

from __future__ import annotations

from collections import namedtuple

from northstar_b.reports import CADENCE_RANK, Builder, LifecycleLog, window_of
from northstar_b.windows import Window

Decision = namedtuple("Decision", "recipient_id recipient_class report_type window_id revision "
                                  "job_type job_id generation_day cadence")
_Decided = namedtuple("_Decided", "rows withheld revision")


class _Overlay:
    """The delivery history plus the reports already decided (not yet delivered) today."""

    def __init__(self, state):
        self.state = state
        self.decided: dict = {}
        self.order = state.order
        self.records = state.records

    def latest(self, key):
        return self.decided.get(key) or self.state.latest(key)


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


def _first_index(cadence: str, day: int):
    length = 7 if cadence == "weekly" else 28
    if day >= length and day % length == 0:
        return day // length - 1
    return None


def _delivered_windows(state, spec) -> list:
    prefix = "W" if spec.cadence == "weekly" else "M"
    return [key[2] for key in state.series_keys()
            if key[0] == spec.recipient_id and key[1] == spec.report_type and key[2][0] == prefix]


def plan_day(core, state, specs: list, day: int) -> list:
    overlay = _Overlay(state)
    builder = Builder(core, overlay, LifecycleLog(state))
    candidates = []
    for spec in specs:
        rank = CADENCE_RANK[spec.cadence]
        first = _first_index(spec.cadence, day)
        if first is not None:
            candidates.append((rank, first, _bytes(spec.recipient_id), spec, "publish"))
        if spec.cadence != "audit":
            for window_id in _delivered_windows(state, spec):
                candidates.append((rank, Window.parse(window_id).index, _bytes(spec.recipient_id), spec, "revise"))
    candidates.sort(key=lambda c: c[:3])
    decisions = []
    for _rank, index, _rid, spec, job_type in candidates:
        window = window_of(spec, index)
        key = (spec.recipient_id, spec.report_type, window.id)
        prior = overlay.latest(key)
        built = None
        if spec.report_type != "audit_evidence":
            built = builder.build(spec, window, day, prior)
            if job_type == "revise" and built.rows == prior.rows:
                continue  # nothing observable changed: no job, no log line, no ledger entry
        revision = (prior.revision if prior is not None else 0) + 1
        decisions.append(Decision(spec.recipient_id, spec.recipient_class, spec.report_type, window.id,
                                  revision, job_type, f"{day}.{len(decisions)}", day, spec.cadence))
        if built is not None:
            overlay.decided[key] = _Decided(built.rows, built.withheld, revision)
    return decisions
