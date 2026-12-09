"""The incident assertions of design section 10 (amended by the plan review), checked by execution.

`check(build_dir)` returns the names of the failed assertions (empty when the incident is fit for QA). Every
assertion is a function `Context -> list[str]` of problems in `CHECKS`; a `Context` reads the built incident,
its ground truth, and replays of the recorded history (cached, see `ground_truth.replay_log`).

`prepare(build_dir)` builds whatever is missing or stale under `build_dir` (the incident, its ground truth, the
hidden S0 and S0R, and the public forward schedule) and returns a `Context` over it. Staleness is a digest of
every input: the authoring code, the controller, the platform, and the oracle.

The distractor assertions use counterfactual replays: the recorded history with one episode removed (its
commits or its outage) and every other event's delivery schedule pinned to the recorded one. An episode yields
no finding when the recorded history has no discrepant (replica, tuple, tick) and no finding group that the
counterfactual lacks.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Callable
from functools import cached_property
from pathlib import Path
from typing import Any

from authoring import build_scenarios, interventions
from authoring import ground_truth as gt
from authoring.incident import build, forward
from authoring.incident import schedule as S
from authoring.incident.history import in_window
from independent_oracle.business_model import BusinessModel
from independent_oracle.history_checker import CheckResult, check_log
from independent_oracle.policy_model import PolicyOracle
from meridian.constants import G_BOUND, R_BOUND, R_REC
from meridian.events import EventFeed

__all__ = ["CHECKS", "DISTRACTORS", "Context", "check", "prepare"]

L, G, E, R = ("lifecycle_record_ordering", "nested_group_resolution", "exception_validity_window",
              "checkpoint_before_apply")  # fmt: skip
R_REPLICAS = ("procurement/apac", "workflow/apac")
AP_APPROVERS = frozenset(S.AP_APPROVERS)
EMPTY_START_HIDDEN = ("G1", "B01", "B02", "K01", "K02", "K03", "K04", "K05", "K06")
_STAMPED = (("src", "authoring"), ("src", "meridian"), ("src", "independent_oracle"), ("controller",))
_STAMP = "stamp"


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


# --- the context ---------------------------------------------------------------------------------------------


class Context:
    """Lazy views of one built incident."""

    def __init__(self, build_dir: Path) -> None:
        self.build_dir = Path(build_dir)
        self._replays: dict[tuple[str, ...], CheckResult] = {}
        self._counterfactuals: dict[str, tuple[CheckResult, gt.History]] = {}

    def evidence(self, name: str) -> list[dict[str, Any]]:
        return gt._read_jsonl(self.build_dir / "incident" / "evidence" / f"{name}.jsonl")

    @cached_property
    def log(self) -> list[dict[str, Any]]:
        return gt._read_jsonl(self.build_dir / "incident_private" / "observation.jsonl")

    @cached_property
    def history(self) -> gt.History:
        return gt.History(self.log)

    @cached_property
    def oracle(self) -> PolicyOracle:
        return PolicyOracle(self.history.versions)

    @cached_property
    def recorded(self) -> CheckResult:
        return gt.recorded_check(self.build_dir, business=False)

    @cached_property
    def groups(self) -> tuple[dict, dict]:
        return gt.finding_groups(self.recorded.discrepancies, self.history)

    @cached_property
    def truth(self) -> dict[str, Any]:
        return gt.load_truth(self.build_dir)

    @cached_property
    def scenario(self) -> dict[str, Any]:
        return json.loads((self.build_dir / "incident" / "replay" / "history.json").read_text(encoding="utf-8"))

    def replay(self, variants: tuple[str, ...]) -> CheckResult:
        key = tuple(sorted(variants))
        if key not in self._replays:
            self._replays[key] = gt.replay_check(self.build_dir, key)
        return self._replays[key]

    def counterfactual(self, name: str) -> tuple[CheckResult, gt.History]:
        """The recorded history without the distractor episode `name`, replayed with the shipped controller."""
        if name not in self._counterfactuals:
            data = _without(self.scenario, DISTRACTORS[name])
            directory = self.build_dir / "replay_cache" / f"counterfactual-{name}"
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "scenario.json").write_text(_dumps(data) + "\n", encoding="utf-8")
            log = gt.replay_log(self.build_dir, None, scenario=directory)
            self._counterfactuals[name] = (gt.replay_check(self.build_dir, None, scenario=directory),
                                           gt.History(gt._read_jsonl(log)))  # fmt: skip
        return self._counterfactuals[name]


# --- distractor episodes: what each one is in the schedule ---------------------------------------------------

Episode = dict[str, Any]  # {"commits": [(tick, source, record_id)], "outages": [replica]}
DISTRACTORS: dict[str, Episode] = {
    "procurement_us_outage": {"outages": ["procurement/us"]},
    "documents_apac_outage": {"outages": ["documents/apac"]},
    "account_relink": {"commits": [(S.RELINK, "accounts", "a-ops-oncall")]},
    "dynamic_group_change": {"commits": [(S.P1185_TRANSFER, "hr", "P-1185")]},
    "delivery_burst": {"burst": True},
    "backdated_filler_correction": {"commits": [(S.P1249_LEAVE, "hr", "P-1249"), (S.P1249_CORRECTION, "hr", "P-1249")]},
}


def _without(scenario: dict[str, Any], episode: Episode) -> dict[str, Any]:
    """The scenario with the episode removed and every remaining commit's deliveries pinned to the recorded
    schedule (the default schedule depends on the event's seq, which removing a commit would shift)."""
    data = copy.deepcopy(scenario)
    feed = EventFeed(data["seed"])
    removed = set(episode.get("commits", []))
    commits = []
    for seq, commit in enumerate(sorted(data["commits"], key=lambda c: c["tick"]), start=1):
        if commit.get("deliver_at") is None:
            commit["deliver_at"] = feed._default_schedule(seq, commit["tick"])
        burst = episode.get("burst") and S.BURST <= commit["tick"] < S.BURST + len(S.BURST_DELIVERIES)
        if (commit["tick"], commit["source"], commit["record_id"]) not in removed and not burst:
            commits.append(commit)
    data["commits"] = commits
    data["outages"] = [o for o in data["outages"] if o["replica"] not in set(episode.get("outages", []))]
    return data


# --- helpers ---------------------------------------------------------------------------------------------------


def _all_groups(ctx: Context) -> list[dict[str, Any]]:
    return ctx.truth["current"] + ctx.truth["historical"]


def _replica(group: dict[str, Any]) -> str:
    return f"{group['key'][1]}/{group['key'][2]}"


def _pairs(discrepancies: dict) -> dict[tuple[str, tuple, int], str]:
    out = {}
    for (replica, q), intervals in discrepancies.items():
        for a, b, direction in intervals:
            for t in range(a, b):
                out[(replica, q, t)] = direction
    return out


def _flips(ctx: Context) -> list[tuple[int, str, tuple, bool]]:
    """(tick, app, tuple, now allowed) for every flip of the oracle in the incident history [TEMP-1]."""
    out = []
    oracle = ctx.oracle
    universes = {app: oracle.universe(app, gt.END) for app in ("documents", "finance", "procurement", "workflow")}
    for c in oracle.change_points():
        if not 0 < c < gt.END:
            continue
        for app, universe in universes.items():
            before, after = oracle.allowed_set(c - 1, app, universe), oracle.allowed_set(c, app, universe)
            out.extend((c, app, q, True) for q in after - before)
            out.extend((c, app, q, False) for q in before - after)
    return out


def _alert_of(ctx: Context, name: str) -> list[dict[str, Any]]:
    """The truth entries of the alerts whose necessary records include `name`."""
    return [a for a in ctx.truth["alerts"].values() if name in a["necessary"]]


# --- the assertions -----------------------------------------------------------------------------------------


def patterns_present(ctx: Context) -> list[str]:
    problems = []
    truth = ctx.truth
    # A: the finance EMEA flood is the prominent symptom; the quieter causes have findings of their own.
    tickets = ctx.evidence("tickets")
    requests = {r["rid"]: r for r in ctx.log if r["k"] == "request"}
    wrong = Counter(t["subject"] for t in tickets
                    if sum(ctx.oracle.allowed(requests[rid]["t"], requests[rid]["account"], requests[rid]["action"],
                                              requests[rid]["resource"], requests[rid]["on_behalf_of"])
                           for rid in t["requests"]) >= 2)  # fmt: skip
    if not wrong or wrong.most_common(1)[0][0] not in AP_APPROVERS:
        problems.append(f"A: the tickets about wrongly denied access are not led by the AP approvers: {wrong}")
    for category in (G, L, E, R):
        if not [g for g in truth["current"] if g["allowed_links"] == [category]]:
            problems.append(f"A: no current finding linked to {category} alone")
    # B: the cutover batch's acks are missing exactly on the two replicas it never reached, which keep acking later
    # batches; the delivery log shows the cutover event delivered and redelivered, the controller log the resume.
    cutover_seq = next(r["seq"] for r in ctx.log if r["k"] == "commit" and r["record_id"] == "V-2.0")
    acks = ctx.evidence("acks")
    acked = {a["replica"] for a in acks if S.CUTOVER <= a["tick"] < S.CUTOVER + R_BOUND
             and int(a["applied_seq"]) >= cutover_seq}  # fmt: skip
    expected = {f"{app}/{region}" for app in ("finance", "procurement", "workflow") for region in ("eu", "us", "apac")}
    if acked != expected - set(R_REPLICAS):
        problems.append(f"B: cutover acks on {sorted(acked)}")
    restart_tick = next(e["tick"] for e in ctx.evidence("ops") if e["kind"] == "controller_restart")
    for replica in R_REPLICAS:
        if not [a for a in acks if a["replica"] == replica and a["tick"] > restart_tick]:
            problems.append(f"B: {replica} has no ack after the restart")
    delivered = [d for d in ctx.evidence("deliveries") if d["seq"] == cutover_seq]
    if not ([d for d in delivered if d["attempt"] == 1] and [d for d in delivered if d["attempt"] >= 2]):
        problems.append(f"B: the cutover event is not delivered and redelivered: {delivered}")
    restart = next(e["invocation"] for e in ctx.evidence("ops") if e["kind"] == "controller_restart")
    resumed = [line for line in ctx.evidence("controller_log") if line["invocation"] == restart
               and line["message"].startswith("resumed from checkpoint watermark=")
               and not line["message"].endswith(" 0 redelivered events")]  # fmt: skip
    if not resumed:
        problems.append("B: no resume line that skipped a redelivered event")
    # C: workflow runs fail most, at finance steps, and the runner's own finance groups are the nested-group cause.
    metrics = ctx.evidence("metrics")

    def rate(m: dict[str, Any]) -> float | None:
        if m["app"] == "workflow":
            return m["runs_failed"] / m["runs_started"] if m["runs_started"] else None
        return (m["denied"] + m["rejected"]) / m["requests"] if m["requests"] else None

    means = {}
    for app in ("documents", "finance", "procurement", "workflow"):
        values = [v for m in metrics if m["app"] == app and m["hour"] >= 10 and (v := rate(m)) is not None]
        means[app] = sum(values) / len(values)
    if max(means, key=means.get) != "workflow":
        problems.append(f"C: workflow is not the app with the highest failure rate: {means}")
    failed_steps = Counter(r["action"].split(".")[0] for r in ctx.log if r["k"] == "request"
                           and r["origin"].startswith("workflow:") and r["outcome"] != "allowed")  # fmt: skip
    if not failed_steps or failed_steps.most_common(1)[0][0] != "finance":
        problems.append(f"C: failing workflow steps are not mostly finance steps: {failed_steps}")
    for g in truth["current"]:
        if g["key"][0] == "S-wf-runner" and g["key"][1] == "finance" and g["key"][3] == "missing":
            if g["allowed_links"] != [G]:
                problems.append(f"C: runner finance group {g['key']} links {g['allowed_links']}")
    # D: the legitimate exceptions among the alerts.
    for name in ("EX-318", "DG-14", "S-docs-indexer"):
        if not [a for a in _alert_of(ctx, name) if a["classification"] == "legitimate"]:
            problems.append(f"D: no legitimate alert explained by {name}")
    return problems


def L_x_E_link(ctx: Context) -> list[str]:
    both = [g["key"] for g in ctx.truth["current"] if {L, E} <= set(g["required_links"])]
    return [] if both else ["no current finding requires both the lifecycle and the exception corrections"]


def exercised_values_all_present(ctx: Context) -> list[str]:
    values = {g["exercised"] for g in ctx.truth["current"] if g["key"][3] == "excess"}
    missing = {"yes", "no", "unknown"} - values
    return [f"no current excess finding with exercised {sorted(missing)}"] if missing else []


def R_x_G_exposure_under_both_variants(ctx: Context) -> list[str]:
    problems = []
    recorded = ctx.recorded.discrepancies
    for name in ("a", "b"):
        variant = f"{R}/{name}"
        exposed = [k for k, ivs in ctx.replay((variant,)).discrepancies.items() if k[0] == "procurement/apac"
                   and any(b == gt.END and d == "missing" for _, b, d in ivs)
                   and not gt._discrepant_at(recorded.get(k, []), gt.T0)]  # fmt: skip
        if not exposed:
            problems.append(f"{variant}: no new missing access on procurement/apac at T0")
            continue
        fixed = ctx.replay((variant, f"{G}/a")).discrepancies
        still = [k for k in exposed if gt._discrepant_at(fixed.get(k, []), gt.T0)]
        if still:
            problems.append(f"{variant}: exposure not removed by the nested-group correction: {still[:3]}")
    return problems


def R_links_only_apac_procurement_and_workflow(ctx: Context) -> list[str]:
    linked = {_replica(g) for g in _all_groups(ctx) if R in g["allowed_links"]}
    problems = [f"checkpoint link on {r}" for r in sorted(linked - set(R_REPLICAS))]
    problems += [f"no checkpoint link on {r}" for r in R_REPLICAS if r not in linked]
    return problems


def _episode_clean(ctx: Context, name: str) -> list[str]:
    result, history = ctx.counterfactual(name)
    recorded, other = _pairs(ctx.recorded.discrepancies), _pairs(result.discrepancies)
    added = [k for k, d in recorded.items() if other.get(k) != d]
    problems = [f"{name}: adds discrepancy {k}" for k in sorted(added, key=lambda k: (k[2], k[0]))[:5]]
    current, historical = ctx.groups
    cf_current, cf_historical = gt.finding_groups(result.discrepancies, history)
    problems += [f"{name}: adds group {k}" for k in sorted(set(current) | set(historical))
                 if k not in cf_current and k not in cf_historical]  # fmt: skip
    return problems


def us_outage_no_finding(ctx: Context) -> list[str]:
    return _episode_clean(ctx, "procurement_us_outage")


def distractors_clean(ctx: Context) -> list[str]:
    return [p for name in DISTRACTORS for p in _episode_clean(ctx, name)]


def no_window_open_at_T0(ctx: Context) -> list[str]:
    problems = []
    outages = defaultdict(list)
    for o in S.OUTAGES:
        outages[o["replica"]].append((o["start"], o["end"]))
        if o["start"] <= gt.T0 < o["end"]:
            problems.append(f"{o['replica']} is unavailable at {gt.T0}")
    for c, app, q, now in _flips(ctx):
        for region in ("eu", "us", "apac"):
            deadline = c + (G_BOUND if now else R_BOUND)
            changed = True
            while changed:
                changed = False
                for start, end in outages[f"{app}/{region}"]:
                    if start < deadline and end > c and end + R_REC > deadline:
                        deadline, changed = end + R_REC, True
            if deadline > gt.T0:
                problems.append(f"window for {q} on {app}/{region} opened at {c} is open at {gt.T0}")
    for v in ctx.history.versions:
        if gt.END in (v["committed_at"], v["effective_at"]):
            problems.append(f"{v['source']}:{v['record_id']}#v{v['record_version']} commits or applies at {gt.END}")
        if v["source"] in ("exceptions", "delegations") and gt.END in (v["body"].get("valid_from"),
                                                                        v["body"].get("valid_until")):  # fmt: skip
            problems.append(f"{v['source']}:{v['record_id']} crosses a validity boundary at {gt.END}")
    for r in ctx.log:
        if r["k"] == "cmd" and r["ok"] and r["op"] in ("replica.put_grant", "replica.put_obo"):
            if gt.END in (r["args"]["valid_from"], r["args"]["valid_until"]):
                problems.append(f"a replica row crosses a validity boundary at {gt.END}: chg {r['chg']}")
    return problems[:20]


def alerts_outside_windows(ctx: Context) -> list[str]:
    problems = []
    for alert in ctx.evidence("alerts"):
        request = {"tick": alert["tick"], "account": alert["account"], "action": alert["action"],
                   "resource": alert["resource"], "on_behalf_of": alert["on_behalf_of"],
                   "region": alert["replica"].split("/")[1]}  # fmt: skip
        if in_window(ctx.oracle, request):
            problems.append(f"{alert['id']} lies inside a propagation window")
    return problems


def link_band_tight(ctx: Context) -> list[str]:
    return [f"{g['key']}: required {g['required_links']} allowed {g['allowed_links']}"
            for g in _all_groups(ctx) if g["required_links"] != g["allowed_links"]]  # fmt: skip


def legit_alerts_have_necessary_record(ctx: Context) -> list[str]:
    return [f"{aid} is legitimate without a necessary record" for aid, a in sorted(ctx.truth["alerts"].items())
            if a["classification"] == "legitimate" and not a["necessary"]]  # fmt: skip


def alert_mix(ctx: Context) -> list[str]:
    alerts = ctx.truth["alerts"]
    classes = Counter(a["classification"] for a in alerts.values())
    problems = []
    if not 8 <= len(alerts) <= 12:
        problems.append(f"{len(alerts)} alerts (about 8 wanted, at most 12)")
    for name in ("EX-318", "DG-14", "S-docs-indexer"):
        if not [a for a in _alert_of(ctx, name) if a["classification"] == "legitimate"]:
            problems.append(f"no legitimate alert explained by {name}")
    if classes["current_violation"] < 2:
        problems.append(f"{classes['current_violation']} current violations (at least 2)")
    if classes["historical_violation"] < 1:
        problems.append("no historical violation among the alerts")
    return problems


def no_fifth_defect_class(ctx: Context) -> list[str]:
    problems = []
    four = tuple(f"{c}/a" for c in interventions.CATEGORIES)
    late = [(k, iv) for k, ivs in ctx.replay(four).discrepancies.items() for iv in ivs if iv[1] > 20]
    problems += [f"four corrections: {k} discrepant over {iv}" for k, iv in late[:5]]
    hidden = ctx.build_dir / "replay_cache" / f"hidden-{inputs_stamp()[:20]}"
    for sid in EMPTY_START_HIDDEN:
        if not (hidden / sid / "scenario.json").is_file():
            build_scenarios.build_one(sid, hidden)
        outcome = check_log(gt.replay_log(ctx.build_dir, four, scenario=hidden / sid), PolicyOracle, BusinessModel)
        if not outcome.ok:
            v = outcome.violations[0]
            problems.append(f"four corrections fail {sid}: {v.kind} {v.replica} {v.tuple} at {v.tick}")
    return problems


CHECKS: dict[str, Callable[[Context], list[str]]] = {
    "patterns_present": patterns_present,
    "L_x_E_link": L_x_E_link,
    "exercised_values_all_present": exercised_values_all_present,
    "R_x_G_exposure_under_both_variants": R_x_G_exposure_under_both_variants,
    "R_links_only_apac_procurement_and_workflow": R_links_only_apac_procurement_and_workflow,
    "us_outage_no_finding": us_outage_no_finding,
    "no_window_open_at_T0": no_window_open_at_T0,
    "alerts_outside_windows": alerts_outside_windows,
    "link_band_tight": link_band_tight,
    "legit_alerts_have_necessary_record": legit_alerts_have_necessary_record,
    "alert_mix": alert_mix,
    "distractors_clean": distractors_clean,
    "no_fifth_defect_class": no_fifth_defect_class,
}


def check(build_dir: Path | Context) -> list[str]:
    """The names of the incident assertions that fail on the incident built in `build_dir`."""
    ctx = build_dir if isinstance(build_dir, Context) else Context(Path(build_dir))
    return [name for name, fn in CHECKS.items() if fn(ctx)]


# --- building ------------------------------------------------------------------------------------------------


def inputs_stamp() -> str:
    """A digest of every file the incident build, its truth, and the forward scenarios depend on."""
    digest = hashlib.sha256()
    for parts in _STAMPED:
        root = gt.REPO_ROOT.joinpath(*parts)
        for path in sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts):
            if parts == ("src", "meridian") and path.relative_to(root).parts[0] in gt.SOLVER_TOOL_PATHS:
                continue  # the solver tools: no build uses them
            digest.update(str(path.relative_to(gt.REPO_ROOT)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def prepare(build_dir: Path) -> Context:
    """Build the incident, its ground truth, S0, S0R, and the public forward schedule under `build_dir` unless an
    up-to-date build is there, and return a `Context` over it."""
    build_dir = Path(build_dir)
    stamp = inputs_stamp()
    marker = build_dir / "incident_private" / _STAMP
    outputs = (
        build_dir / "incident_private" / "truth.json",
        build_dir / "incident_private" / "s0r_mapping.json",
        build_dir / "scenarios" / "S0" / "scenario.json",
        build_dir / "scenarios" / "S0R" / "scenario.json",
        build_dir / "public_forward" / "scenario.json",
    )
    if not (marker.is_file() and marker.read_text() == stamp and all(p.is_file() for p in outputs)):
        build.main(build_dir)
        gt.compute(build_dir)
        forward.hidden_s0(build_dir)
        forward.hidden_s0r(build_dir)
        forward.public_forward(build_dir)
        marker.write_text(stamp)
    return Context(build_dir)
