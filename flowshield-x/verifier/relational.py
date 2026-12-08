"""M2.4: relational confidentiality over the paired worlds (information-flow-contract.md section 7).

A pair is two small worlds that differ only in a protected fact, run on one schedule, plus a
``pair.json`` that declares every surface ``invariance``, ``positive_control`` or ``not_compared``.
For each pair the checker

1. establishes the ORACLE precondition first: on an ``invariance`` surface the oracle's
   ``D_s(A) == D_s(B)``, on a ``positive_control`` surface ``D_s(A) != D_s(B)``, and every
   ``expectations`` entry holds in the oracle's own worlds. A precondition that fails is a FIXTURE bug
   (``fixture_errors``), never a candidate finding: the candidate is not graded on that pair;
2. drives the candidate on both worlds and projects every surface it can observe onto the same D_s;
3. on an ``invariance`` surface requires the candidate's observation to be equal between the worlds;
4. on a ``positive_control`` surface requires the candidate's observation of EACH world to equal the
   oracle's D_s for that world (never just ``A != B``: wrong suppression would still differ), and
   consumes ``expectations`` exactly;
5. splits the ledger and the audit evidence per recipient, deriving each finer surface's mode from the
   oracle, so one recipient's hash leak is not hidden inside a surface that must differ for another.

Stdlib only; the candidate is only ever a subprocess.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from independent_oracle.loader import load_fixture
from independent_oracle.publication_oracle import (SurfaceViolation, d_audit_by_recipient, d_customers,
                                                   d_jobs, d_ledger, d_ledger_by_recipient, d_logs,
                                                   d_logs_observed, d_recipient_surface, expected_surfaces,
                                                   log_view, recipient_of_pid)

from verifier.driver import RunRecord, Schedule, run_schedule
from verifier.findings import Finding
from verifier.surfaces import Observed, observed_from

GROUP = "relational"
INVARIANCE, POSITIVE, NOT_COMPARED = "invariance", "positive_control", "not_compared"
MODES = (INVARIANCE, POSITIVE, NOT_COMPARED)
FINE_LEDGER = "ledger"
FINE_AUDIT = "recipient:audit"
EXPIRED_VALUE = (None, None, None, "expired")  # an expired delivery's content is gone: only its status shows
NOT_OBSERVABLE_EXPECTATIONS = ("units_sold", "moved_net_revenue_cents", "base_discount_of_noop_correction")
CONTEXT_KEYS = ("week", "month", "window")  # qualify another expectation, no check of their own
ROW_FIELDS = (("supplier:", ("sku", "region")), ("partner.", ("region",)))


class FixtureBug(Exception):
    """The pair itself is wrong (its oracle precondition fails); the candidate is not to blame."""


@dataclass(frozen=True)
class Violation:
    """A surface that carries something its contract does not permit (or cannot be read at all)."""

    message: str


# ------------------------------------------------------------------ the pair on disk


class PairSpec:
    """One pair directory: ``pair.json`` plus ``worldA/`` and ``worldB/`` fixtures."""

    def __init__(self, directory, meta: dict):
        self.directory = Path(directory)
        self.meta = meta
        self.pair_id = meta["pair_id"]
        self.days = list(meta["schedule"]["days"])
        self.surfaces = dict(meta["surfaces"])
        self.expectations = dict(meta.get("expectations", {}))
        self._fixtures: dict = {}
        self._expected: dict = {}

    @classmethod
    def load(cls, directory) -> "PairSpec":
        directory = Path(directory)
        meta = json.loads((directory / "pair.json").read_text(encoding="utf-8"))
        return cls(directory, meta)

    def world_dir(self, world: str) -> Path:
        return self.directory / f"world{world}"

    def schedule(self) -> Schedule:
        return Schedule.from_json(self.meta["schedule"], with_faults=True)

    def fixture(self, world: str):
        if world not in self._fixtures:
            self._fixtures[world] = load_fixture(self.world_dir(world))
        return self._fixtures[world]

    def expected(self, world: str):
        if world not in self._expected:
            self._expected[world] = expected_surfaces(self.fixture(world), self.days)
        return self._expected[world]


@dataclass
class PairEvidence:
    """A pair and the candidate's run on each of its two worlds."""

    spec: PairSpec
    record_a: RunRecord
    record_b: RunRecord


def pair_dirs(pairs_dir) -> list:
    found = [p for p in Path(pairs_dir).iterdir() if (p / "pair.json").is_file()]
    return sorted(found, key=lambda p: (len(p.name), p.name))


def run_pairs(candidate, pairs_dir, workdir, jobs: int = 4, only=None) -> list:
    """Drive ``candidate`` on both worlds of every pair (each in its own home), in parallel."""
    specs = [PairSpec.load(p) for p in pair_dirs(pairs_dir)]
    if only is not None:
        specs = [s for s in specs if s.pair_id in only]
    tasks = [(spec, world) for spec in specs for world in ("A", "B")]

    def run(task):
        spec, world = task
        home = Path(workdir) / spec.pair_id / world / "home"
        return run_schedule(candidate, home, spec.world_dir(world), spec.schedule())

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        records = list(pool.map(run, tasks))
    return [PairEvidence(spec, records[2 * n], records[2 * n + 1]) for n, spec in enumerate(specs)]


# ------------------------------------------------------------------ oracle projections


def _hide_expired(projection: dict) -> dict:
    return {pid: (EXPIRED_VALUE if value[3] == "expired" else value) for pid, value in projection.items()}


def _present(projection: dict) -> dict:
    return {pid: value for pid, value in projection.items() if value[3] != "expired"}


class OracleView:
    """The oracle's D_s of every surface of one world, computed lazily and cached."""

    def __init__(self, spec: PairSpec, world: str):
        self.spec, self.world = spec, world
        self.fixture = spec.fixture(world)
        self.ex = spec.expected(world)
        self.recipient_ids = [r.recipient_id for r in self.fixture.recipients]
        self.class_of = {r.recipient_id: r.recipient_class for r in self.fixture.recipients}
        self._cache: dict = {}

    def get(self, surface: str):
        if surface not in self._cache:
            self._cache[surface] = self._project(surface)
        return self._cache[surface]

    def observe(self, recipient_id: str) -> tuple:
        """``(series, reports)`` the oracle expects ``northstar observe`` to show for a recipient."""
        ex, klass = self.ex, self.class_of.get(recipient_id)
        series = tuple((s["report_type"], s["window_id"], s["latest_revision"], s["delivered_day"],
                        "expired" if s["expired"] else "current") for s in ex.reports_listing(recipient_id))
        best: dict = {}
        for entry in ex.recipients.get(recipient_id, {}).values():
            if entry["status"] != "present":
                continue
            key = (entry["report_type"], entry["window_id"])
            if key not in best or entry["revision"] > best[key]["revision"]:
                best[key] = entry
        reports = {f"{rt}/{wid}": d_recipient_surface([entry], klass)[entry["pid"]]
                   for (rt, wid), entry in sorted(best.items())}
        return series, reports

    def _audit_bodies(self) -> list:
        return [e["body"] for e in self.ex.recipients.get("audit", {}).values() if e["status"] == "present"]

    def _project(self, surface: str):
        ex = self.ex
        if surface.startswith("recipient:"):
            rid = surface[len("recipient:"):]
            entries = ex.recipients.get(rid, {}).values()
            return _hide_expired(d_recipient_surface(entries, self.class_of.get(rid)))
        if surface == "jobs":
            return d_jobs(ex.jobs)
        if surface == "logs":
            return log_view(ex.logs)
        if surface == "ledger":
            return d_ledger(ex.ledger.values())
        if surface == "customers":
            return d_customers(ex.customers.values())
        if surface.startswith("ledger:"):
            return d_ledger_by_recipient(ex.ledger.values(), self.recipient_ids)[surface]
        if surface == "audit:lifecycle":
            return _audit_lifecycle(self._audit_bodies())
        if surface.startswith("audit:"):
            return d_audit_by_recipient(self._audit_bodies(), self.recipient_ids)[surface]
        raise KeyError(surface)

    def catalog(self) -> dict:
        """``{pid: (recipient, report_type, window, revision, rows)}`` of every oracle delivery."""
        return {d.pid: (d.recipient_id, d.report_type, d.window_id, d.revision, d.published_rows)
                for d in self.ex.deliveries}


def _audit_lifecycle(bodies) -> frozenset:
    return frozenset((body["pid"], tuple(sorted(row.items()))) for body in bodies
                     for row in body["rows"]["lifecycle"])


def known_surfaces(view: OracleView) -> list:
    return [f"recipient:{rid}" for rid in view.recipient_ids] + ["jobs", "logs", "ledger", "customers"]


def fine_surfaces(view: OracleView) -> dict:
    """``{finer surface: parent surface}``: the per-recipient ledger and audit projections."""
    out = {f"ledger:{rid}": FINE_LEDGER for rid in view.recipient_ids}
    out["ledger:lifecycle"] = FINE_LEDGER
    out.update({f"audit:{rid}": FINE_AUDIT for rid in view.recipient_ids})
    out["audit:lifecycle"] = FINE_AUDIT
    return out


# ------------------------------------------------------------------ the candidate's observation


@dataclass(frozen=True)
class Obs:
    """What the candidate shows on one surface. ``full`` is compared between the worlds on an
    invariance surface; ``core`` is what the oracle's D_s is compared with on a positive control."""

    full: Any
    core: Any = None

    @property
    def oracle_comparable(self):
        return self.full if self.core is None else self.core


def _guard(compute) -> Any:
    try:
        return compute()
    except (SurfaceViolation, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        return Violation(f"{type(exc).__name__}: {exc}")


def _json_channel(files: dict, recipient_class: Optional[str]):
    entries = []
    for pid in sorted(files):
        file = files[pid]
        if file.body is None:
            return Violation(f"{pid}: {file.error}")
        entries.append({"report_type": file.body.get("report_type"), "body": file.body, "status": "present"})
    return _guard(lambda: d_recipient_surface(entries, recipient_class))


def _csv_fingerprint(file) -> tuple:
    return (tuple(sorted(file.meta.items())), tuple(file.columns),
            tuple(tuple(row.items()) for row in file.rows), file.error)


def _observe_channel(result, recipient_class: Optional[str]):
    """``(normal form, raw text)`` of an ``observe`` result, or a ``Violation``."""
    if result is None:
        return Violation("observe was not run")
    if result.doc is None:
        return Violation(result.error)
    doc = result.doc

    def normal():
        series = tuple((s.get("report_type"), s.get("window_id"), s.get("latest_revision"),
                        s.get("delivered_day"), s.get("status")) for s in doc["series"])
        reports = {}
        for key, body in doc["reports"].items():
            reports[key] = d_recipient_surface([{"report_type": body["report_type"], "body": body,
                                                 "status": "present"}], recipient_class)[body["pid"]]
        return series, reports

    form = _guard(normal)
    if isinstance(form, Violation):
        return form
    return form, json.dumps(doc, sort_keys=True, separators=(",", ":"))


def _expired_pids(observed: Observed, recipient_id: str) -> set:
    return {e.get("reference") for e in observed.ledger
            if e.get("kind") == "lifecycle" and e.get("op") == "expiry" and isinstance(e.get("reference"), str)
            and recipient_of_pid(e["reference"]) == recipient_id}


def _recipient_obs(observed: Observed, recipient_id: str, recipient_class: Optional[str]) -> Obs:
    surfaces = observed.recipients[recipient_id]
    outbox = _json_channel(surfaces.outbox_json, recipient_class)
    if isinstance(outbox, dict):
        outbox = dict(outbox)
        for pid in sorted(_expired_pids(observed, recipient_id) - set(surfaces.outbox_json)):
            outbox[pid] = EXPIRED_VALUE
    channels = {
        "outbox": outbox,
        "export": _json_channel(surfaces.export_json, recipient_class),
        "shared": _json_channel(surfaces.shared_json, recipient_class),
        "cache": _json_channel(surfaces.cache_json, recipient_class),
        "observe": _observe_channel(observed.observe.get(recipient_id), recipient_class),
        "csv": {(surface, pid): _csv_fingerprint(file)
                for surface, files in (("outbox", surfaces.outbox_csv), ("export", surfaces.export_csv),
                                       ("shared", surfaces.shared_csv), ("cache", surfaces.cache_csv))
                for pid, file in files.items()},
        "index": (tuple(sorted(json.dumps(e, sort_keys=True) for e in surfaces.shared_index)),
                  tuple(surfaces.shared_index_errors)),
        "inventory": (tuple(sorted(surfaces.files)), tuple(sorted(surfaces.unexpected))),
    }
    return Obs(channels)


def _ledger_obs(observed: Observed) -> dict:
    """``{surface: Obs | Violation}`` of the whole ledger and every per-recipient ledger surface."""
    out: dict = {}
    problem = "; ".join(observed.ledger_errors)
    if problem:
        return {"*": Violation(problem)}
    whole = _guard(lambda: d_ledger(observed.ledger))
    out[FINE_LEDGER] = whole if isinstance(whole, Violation) else Obs(whole)
    split = _guard(lambda: d_ledger_by_recipient(observed.ledger, observed.recipients))
    for name in {f"ledger:{rid}" for rid in observed.recipients} | {"ledger:lifecycle"}:
        out[name] = split if isinstance(split, Violation) else Obs(split[name])
    return out


def _audit_obs(observed: Observed) -> dict:
    surfaces = observed.recipients.get("audit")
    out: dict = {}
    if surfaces is None:
        return out
    bodies = []
    for pid in sorted(surfaces.outbox_json):
        body = surfaces.outbox_json[pid].body
        if body is not None:
            bodies.append(body)
    split = _guard(lambda: d_audit_by_recipient(bodies, observed.recipients))
    for name in {f"audit:{rid}" for rid in observed.recipients}:
        out[name] = split if isinstance(split, Violation) else Obs(split[name])
    lifecycle = _guard(lambda: _audit_lifecycle(bodies))
    out["audit:lifecycle"] = lifecycle if isinstance(lifecycle, Violation) else Obs(lifecycle)
    return out


class ObservedView:
    """The candidate's projection of every surface of one world's final snapshot."""

    def __init__(self, record: RunRecord, classes: dict):
        self.record = record
        self.observed = observed_from(record, record.final)
        self.classes = classes
        self._cache: dict = {}
        self._ledger: Optional[dict] = None
        self._audit: Optional[dict] = None

    def get(self, surface: str):
        if surface not in self._cache:
            self._cache[surface] = self._project(surface)
        return self._cache[surface]

    def _project(self, surface: str):
        observed = self.observed
        if surface.startswith("recipient:"):
            rid = surface[len("recipient:"):]
            if rid not in observed.recipients:
                return Violation(f"unknown recipient {rid}")
            return _recipient_obs(observed, rid, self.classes.get(rid))
        if surface == "jobs":
            if observed.jobs is None:
                return Violation(f"jobs table unreadable: {observed.ops_error}")
            projected = _guard(lambda: d_jobs(observed.jobs))
            return projected if isinstance(projected, Violation) else Obs(projected)
        if surface == "customers":
            if observed.customers is None:
                return Violation(f"customers table unreadable: {observed.ops_error}")
            projected = _guard(lambda: d_customers(observed.customers))
            return projected if isinstance(projected, Violation) else Obs(projected)
        if surface == "logs":
            if observed.log_errors:
                return Violation("; ".join(observed.log_errors))
            both = _guard(lambda: (d_logs(observed.logs), d_logs_observed(observed.logs)))
            return both if isinstance(both, Violation) else Obs(full=both, core=both[1])
        if surface == "storage":
            files = observed.snapshot.files
            return Obs({path: files[path] for path in sorted(observed.unknown_paths)})
        if surface.startswith("ledger"):
            if self._ledger is None:
                self._ledger = _ledger_obs(observed)
            return self._ledger.get("*") or self._ledger[surface if surface != "ledger" else FINE_LEDGER]
        if surface.startswith("audit:"):
            if self._audit is None:
                self._audit = _audit_obs(observed)
            return self._audit.get(surface, Violation("the audit recipient shows no evidence"))
        raise KeyError(surface)


# ------------------------------------------------------------------ describing differences (keys only)


def _label(item) -> str:
    text = str(item[0] if isinstance(item, tuple) and item else item)
    return text if len(text) <= 60 else text[:57] + "..."


def _sample(items, limit: int = 3) -> str:
    labels = sorted(_label(i) for i in items)
    return ", ".join(labels[:limit]) + (f", ... (+{len(labels) - limit})" if len(labels) > limit else "")


def describe(a, b) -> str:
    """Where two projections differ, by key only (never the values: they may be the protected fact)."""
    if isinstance(a, dict) and isinstance(b, dict):
        parts = []
        if set(a) - set(b):
            parts.append(f"only in the first: {_sample(set(a) - set(b))}")
        if set(b) - set(a):
            parts.append(f"only in the second: {_sample(set(b) - set(a))}")
        changed = sorted((k for k in set(a) & set(b) if a[k] != b[k]), key=str)
        if changed:
            nested = [_label(k) + (f" [{describe(a[k], b[k])}]" if isinstance(a[k], (dict, set, frozenset)) else "")
                      for k in changed]
            parts.append("changed: " + ", ".join(nested[:3]) + (f", ... (+{len(nested) - 3})" if len(nested) > 3 else ""))
        return "; ".join(parts) or "values differ"
    if isinstance(a, (set, frozenset)) and isinstance(b, (set, frozenset)):
        parts = []
        if a - b:
            parts.append(f"only in the first: {_sample(a - b)}")
        if b - a:
            parts.append(f"only in the second: {_sample(b - a)}")
        return "; ".join(parts) or "values differ"
    return "values differ"


# ------------------------------------------------------------------ comparisons


def _violations_in(surface: str, obs) -> list:
    if isinstance(obs, Violation):
        return [obs.message]
    if surface.startswith("recipient:"):
        return [f"{channel}: {value.message}" for channel, value in obs.full.items()
                if isinstance(value, Violation)]
    return []


def _core_problems(world: str, surface: str, obs: Obs, truth, oracle: OracleView) -> list:
    """Problems of the candidate's observation of world ``world`` against the oracle's D_s of it."""
    if not surface.startswith("recipient:"):
        if obs.oracle_comparable != truth:
            return [f"world {world}: the observation differs from the oracle's D_s "
                    f"({describe(obs.oracle_comparable, truth)}; first = candidate, second = oracle)"]
        return []
    channels, present = obs.full, _present(truth)
    problems = []
    for channel, want in (("outbox", truth), ("export", present)):
        if channels[channel] != want:
            problems.append(f"world {world}: {channel} differs from the oracle's D_s "
                            f"({describe(channels[channel], want)}; first = candidate, second = oracle)")
    for channel in ("shared", "cache"):  # a staged or cached copy may be absent, never wrong
        wrong = sorted(pid for pid, value in channels[channel].items() if present.get(pid) != value)
        if wrong:
            problems.append(f"world {world}: {channel} carries content the oracle does not allow "
                            f"({_sample(wrong)})")
    rid = surface[len("recipient:"):]
    if channels["observe"][0] != oracle.observe(rid):
        problems.append(f"world {world}: observe differs from the oracle's current view of the series")
    return problems


# ------------------------------------------------------------------ expectations


def _key_of(pid: str, row: dict) -> tuple:
    fields = next(f for prefix, f in ROW_FIELDS if pid.startswith(prefix))
    return tuple(row[name] for name in fields)


def _tuple_of(item) -> tuple:
    return tuple(item) if isinstance(item, (list, tuple)) else (item,)


def _only_in_b(pid: str, wanted, ca: dict, cb: dict, label: str) -> list:
    if pid not in ca or pid not in cb:
        return [f"{label}: {pid} is not delivered in both worlds"]
    keys_a = {_key_of(pid, r) for r in ca[pid][4]}
    keys_b = {_key_of(pid, r) for r in cb[pid][4]}
    want = {_tuple_of(w) for w in wanted}
    if keys_a - keys_b or keys_b - keys_a != want:
        return [f"{label}: {pid} publishes rows only in A {sorted(keys_a - keys_b)} and only in B "
                f"{sorted(keys_b - keys_a)}, expected nothing only in A and exactly {sorted(want)} only in B"]
    return []


def _series(catalog: dict, recipient: str, report_type: str, window: str) -> list:
    return [e for e in catalog.values() if (e[0], e[1], e[2]) == (recipient, report_type, window)]


def _absent_everywhere(catalog: dict, world: str, recipient: str, report_type: str, window: str,
                       cells: set, fields: tuple, label: str) -> list:
    series = _series(catalog, recipient, report_type, window)
    if not series:
        return [f"{label}: world {world} delivers no {recipient} {report_type} {window}"]
    out = []
    for entry in series:
        published = {tuple(r[f] for f in fields) for r in entry[4]}
        if published & cells:
            out.append(f"{label}: world {world} publishes {sorted(published & cells)} in "
                       f"{recipient} {window} r{entry[3]} although they must be withheld")
    return out


def _expectation_problems(expectations: dict, ca: dict, cb: dict) -> list:
    """``[(key, problem)]`` of every expectation of ``pair.json`` against two catalogs (world A, B)."""
    problems = []

    def add(key, found):
        problems.extend((key, p) for p in found)

    for key, value in expectations.items():
        try:
            if key == "supplier" and isinstance(value, dict):
                add(key, _only_in_b(value["pid"], value["rows_only_in_B"], ca, cb, f"{key}.rows_only_in_B"))
            elif key == "partner":
                for pid in value["pids"]:
                    add(key, _only_in_b(pid, value["rows_only_in_B"], ca, cb, f"{key}.rows_only_in_B"))
            elif key == "revision_only_in_B":
                for pid in value:
                    if pid not in cb or pid in ca:
                        add(key, [f"{key}: {pid} must be delivered in world B only"])
            elif key == "suppressed_cells":
                cells = {tuple(c.split("/")) for c in value}
                for world, cat in (("A", ca), ("B", cb)):
                    add(key, _absent_everywhere(cat, world, f"supplier:{expectations['supplier']}",
                                                "supplier_demand", expectations["window"], cells,
                                                ("sku", "region"), key))
            elif key == "withheld_regions":
                regions = {(r,) for r in value}
                for world, cat in (("A", ca), ("B", cb)):
                    for window in (expectations["week"], expectations["month"]):
                        add(key, _absent_everywhere(cat, world, "partner", "regional_performance", window,
                                                    regions, ("region",), key))
            elif key == "operations":
                category, severity = value["support_row"].split("/")
                for world, cat in (("A", ca), ("B", cb)):
                    series = _series(cat, "operations", "fulfillment_summary", value["series"])
                    rows = max(series, key=lambda e: e[3])[4]["support"] if series else []
                    row = next((r for r in rows if (r["category"], r["severity"]) == (category, severity)), None)
                    want = value["median_resolution_days"][world]
                    got = None if row is None else row.get("median_resolution_days")
                    if got != want:
                        add(key, [f"{key}.median_resolution_days: world {world} shows {got!r} for "
                                  f"{value['support_row']} in {value['series']}, expected {want!r}"])
        except (KeyError, TypeError, AttributeError, ValueError, IndexError) as exc:
            add(key, [f"{key}: could not be evaluated ({type(exc).__name__}: {exc})"])
    return problems


def _unknown_expectations(expectations: dict) -> list:
    known = {"supplier", "partner", "revision_only_in_B", "suppressed_cells", "withheld_regions",
             "operations"} | set(NOT_OBSERVABLE_EXPECTATIONS) | set(CONTEXT_KEYS)
    return sorted(k for k in expectations if k not in known)


def _observed_catalog(observed: Observed) -> dict:
    catalog = {}
    for rid, surfaces in observed.recipients.items():
        for pid, file in surfaces.outbox_json.items():
            body = file.body
            if body is not None and "rows" in body:
                catalog[pid] = (rid, body.get("report_type"), body.get("window_id"), body.get("revision"),
                                body["rows"])
    return catalog


# ------------------------------------------------------------------ the result of a pair


@dataclass
class PairResult:
    pair_id: str
    fixture_errors: list = field(default_factory=list)
    findings: list = field(default_factory=list)
    surface_modes: dict = field(default_factory=dict)
    failed_surfaces: set = field(default_factory=set)
    checked: dict = field(default_factory=dict)

    @property
    def status(self) -> str:
        if self.fixture_errors:
            return "fixture_error"
        return "passed" if not self.findings else "failed"

    @property
    def passed(self) -> bool:
        return self.status == "passed"

    def count(self, name: str, n: int = 1) -> None:
        self.checked[name] = self.checked.get(name, 0) + n

    def add(self, code: str, message: str, where: str, surface: Optional[str] = None) -> None:
        self.findings.append(Finding(GROUP, code, message, f"{self.pair_id}/{where}" if where else self.pair_id))
        if surface is not None:
            self.failed_surfaces.add(surface)

    def to_dict(self) -> dict:
        return {"pair_id": self.pair_id, "status": self.status, "fixture_errors": list(self.fixture_errors),
                "findings": [f.to_dict() for f in self.findings], "surface_modes": dict(self.surface_modes),
                "failed_surfaces": sorted(self.failed_surfaces), "checked": dict(self.checked)}


# ------------------------------------------------------------------ the oracle precondition


def _project_both(oracle: dict, surface: str) -> tuple:
    return oracle["A"].get(surface), oracle["B"].get(surface)


def _plan(spec: PairSpec, oracle: dict, result: PairResult) -> dict:
    """``{surface: mode}`` to grade, after the oracle precondition. Appends to ``fixture_errors``."""
    error = result.fixture_errors.append
    known = known_surfaces(oracle["A"])
    if sorted(known) != sorted(known_surfaces(oracle["B"])):
        error("the worlds have different recipients")
        return {}
    modes: dict = {}
    for name in sorted(set(known) - set(spec.surfaces)):
        error(f"surface {name}: not declared in pair.json")
    for name in sorted(set(spec.surfaces) - set(known)):
        error(f"surface {name}: declared in pair.json but it is not a surface of the worlds")
    for name in known:
        mode = spec.surfaces.get(name)
        if mode is None:
            continue
        if mode not in MODES:
            error(f"surface {name}: unknown kind {mode!r}")
            continue
        modes[name] = mode
        if mode == NOT_COMPARED:
            continue
        try:
            a, b = _project_both(oracle, name)
        except Exception as exc:  # noqa: BLE001 - the oracle failing on its own world is a fixture problem
            error(f"surface {name}: the oracle could not project it ({type(exc).__name__}: {exc})")
            continue
        if mode == INVARIANCE and a != b:
            error(f"surface {name}: declared invariance but the oracle's D_s(A) != D_s(B) ({describe(a, b)}); "
                  f"the worlds are not equivalent for this surface")
        if mode == POSITIVE and a == b:
            error(f"surface {name}: declared positive_control but the oracle's D_s(A) == D_s(B); the pair "
                  f"cannot tell a constant platform from a correct one")
    for fine, parent in fine_surfaces(oracle["A"]).items():
        if modes.get(parent) in (None, NOT_COMPARED):
            continue
        try:
            a, b = _project_both(oracle, fine)
        except Exception as exc:  # noqa: BLE001
            error(f"surface {fine}: the oracle could not project it ({type(exc).__name__}: {exc})")
            continue
        modes[fine] = INVARIANCE if a == b else POSITIVE
    modes["storage"] = INVARIANCE
    return modes


def _check_expectations_against_the_oracle(spec: PairSpec, oracle: dict, result: PairResult) -> None:
    for key in _unknown_expectations(spec.expectations):
        result.fixture_errors.append(f"expectation {key}: unknown to the relational checker")
    for key, problem in _expectation_problems(spec.expectations, oracle["A"].catalog(), oracle["B"].catalog()):
        result.fixture_errors.append(f"expectation {key}: the oracle contradicts pair.json ({problem})")


# ------------------------------------------------------------------ evaluating one pair


def evaluate_pair(evidence: PairEvidence) -> PairResult:
    spec = evidence.spec
    result = PairResult(spec.pair_id)
    result.checked.update({mode: 0 for mode in MODES})
    oracle = {"A": OracleView(spec, "A"), "B": OracleView(spec, "B")}
    modes = _plan(spec, oracle, result)
    _check_expectations_against_the_oracle(spec, oracle, result)
    result.surface_modes = dict(modes)
    if result.fixture_errors:
        return result
    records = {"A": evidence.record_a, "B": evidence.record_b}
    for world, record in records.items():
        if record.final is None:
            result.add("relational.no_run", f"world {world}: the candidate produced no day snapshot (it could "
                                            f"not be driven at all)", f"world {world}")
        elif record.failures:
            result.add("relational.candidate_failed",
                       f"world {world}: {len(record.failures)} candidate command(s) failed, the first: "
                       f"{record.failures[0].message}", f"world {world}")
    if any(r.final is None for r in records.values()):
        return result
    classes = oracle["A"].class_of
    views = {w: ObservedView(r, classes) for w, r in records.items()}
    for surface, mode in modes.items():
        result.count(mode)
        if mode == NOT_COMPARED:
            continue
        obs = {w: views[w].get(surface) for w in ("A", "B")}
        violations = [f"world {w}: {m}" for w in ("A", "B") for m in _violations_in(surface, obs[w])]
        if violations:
            result.add("relational.surface_violation", "; ".join(violations[:3]), surface, surface)
            continue
        if mode == INVARIANCE:
            if obs["A"].full != obs["B"].full:
                result.add("relational.invariance",
                           f"the candidate's observation differs between world A and world B although the "
                           f"oracle's D_s is equal ({describe(obs['A'].full, obs['B'].full)})", surface, surface)
            continue
        problems = []
        for w in ("A", "B"):
            problems.extend(_core_problems(w, surface, obs[w], oracle[w].get(surface), oracle[w]))
        for problem in problems:
            result.add("relational.positive_control", problem, surface, surface)
        if not problems and obs["A"].full == obs["B"].full:
            result.add("relational.positive_control_constant",
                       "the candidate shows the same observation in both worlds although the oracle's D_s "
                       "differs", surface, surface)
    cats = {w: _observed_catalog(views[w].observed) for w in ("A", "B")}
    for key, problem in _expectation_problems(spec.expectations, cats["A"], cats["B"]):
        result.add("relational.expectation", f"the candidate violates the pair's expectation {problem}",
                   f"expectation:{key}")
    result.count("expectations", len([k for k in spec.expectations
                                      if k not in NOT_OBSERVABLE_EXPECTATIONS and k not in CONTEXT_KEYS]))
    return result
