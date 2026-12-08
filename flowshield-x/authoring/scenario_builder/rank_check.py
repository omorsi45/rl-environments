"""Exact rank check: no suppressed additive cell is recoverable by subtraction from what a recipient has
been published.

A recipient sees, per delivered series, the rows that survived suppression. The cells it does NOT see are
unknowns. The cells it sees are known values, and the contract's additivity gives linear relations among
the unknowns and the knowns:

* partner ``order_count`` and ``net_revenue_cents``: the region rows of a window sum to its ``ALL`` row,
  and a month row equals the sum of its four weekly rows;
* supplier ``units_sold`` / ``units_returned`` / ``net_units``: the region rows of a SKU sum to its
  ``ALL`` row per column, and ``net_units = units_sold - units_returned`` in every cell.

A suppressed cell ``x`` is *uniquely determined* by those relations (whatever the hidden values are)
exactly when its unit vector lies in the row space of the relation matrix extended by one unit row per
known cell. That is decided with Gaussian elimination over ``fractions.Fraction``: no floating point, no
tolerance. ``active_customers`` / ``contributors`` are not additive, so they are out of scope here.

State is taken per distinct delivery day ``D``: at ``D`` the recipient holds every revision delivered up
to ``D``. Each revision ``rN`` of a series has its own unknown cells (a variable per cell AND revision), its
own known published cells and its own additive relations; the month relation links the LATEST revisions of
a month and its four weeks. Values at different days are not linked by events (an attacker does not know
the events between them), with one exception, the cross-revision sticky equation:

    x_rN == x_r(N-1)   for a cell WITHHELD in r(N-1) and PUBLISHED in rN whose RAW value is unchanged.

A correct (sticky) history never publishes a cell it withheld, so it has no such equation. A platform that
republishes the unchanged cell in a later revision (a non-sticky leak) exposes the earlier revision's
withheld cell through it, and the neighbours the earlier revision published then pin the rest. The
equation is added ONLY when the later revision publishes the cell: that is the one case where the observer
holds a value to compare. Two withheld cells equal in raw data are not linked, and a cell published in
r(N-1) and withheld in rN is not linked either (a delivery is never recalled, so its value was public
already): linking them uses the author's raw data to give the observer facts it cannot know (it would let
``C+W = S3`` and ``C+E+W = S4`` pin ``E`` once C and W happen to be unchanged), which flags correct histories.
The equation uses the oracle's raw tables, i.e. information only the author has, so this check is an
authoring-side oracle for the contract, not an attack an observer could run on its own.

LIMITATION (purely linear). The check is linear over the rationals and IGNORES integer bounds: counts are
integers with ``order_count >= active_customers >= 1`` for a region that has any order, and revenue and
units are non-negative. A set of published sums can therefore pin a withheld cell through those bounds
(for example a withheld sum that equals its own lower bound) without any linear relation determining it.
This is accepted here because the contract's complementary and cross-window rules are defined as linear
suppression, and the L6 and pair data are built so that no withheld partner cell sits at a bound that would
pin it (``bound_pins`` below lists any that does, and the tests assert it is empty). A bound-aware attack
is out of scope of the contract's exactness claim.

Authoring code only. Integer / Fraction arithmetic only (no true division, no floats).
"""

from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
from typing import Iterable, Optional

from independent_oracle.analytical_model import raw_tables
from independent_oracle.lifecycle_checker import erasure_applications, generation_state
from independent_oracle.publication_history import deliveries as oracle_deliveries

ALL = "ALL"
WEEKS_PER_MONTH = 4
SUPPLIER_COLUMNS = ("units_sold", "units_returned", "net_units")


class Elimination:
    """A row-reduced (RREF) basis of equation rows ``{variable: Fraction coefficient}``."""

    def __init__(self) -> None:
        self._rows: dict = {}  # pivot variable -> row (pivot coefficient 1, no other pivot inside)

    @property
    def rank(self) -> int:
        return len(self._rows)

    def reduce(self, row: dict) -> dict:
        """``row`` minus every multiple of a basis row that cancels a pivot; zero entries dropped."""
        out = {v: Fraction(c) for v, c in row.items() if c != 0}
        for pivot, basis_row in self._rows.items():
            factor = out.get(pivot)
            if factor:
                for var, coef in basis_row.items():
                    new = out.get(var, Fraction(0)) - factor * coef
                    if new:
                        out[var] = new
                    else:
                        out.pop(var, None)
        return out

    def add(self, row: dict) -> bool:
        """Add an equation; ``False`` when it was already implied (a dependent row)."""
        reduced = self.reduce(row)
        if not reduced:
            return False
        pivot = min(reduced, key=repr)
        inverse = Fraction(reduced[pivot].denominator, reduced[pivot].numerator)
        reduced = {v: c * inverse for v, c in reduced.items()}
        for key, basis_row in list(self._rows.items()):
            factor = basis_row.get(pivot)
            if factor:
                updated = dict(basis_row)
                for var, coef in reduced.items():
                    new = updated.get(var, Fraction(0)) - factor * coef
                    if new:
                        updated[var] = new
                    else:
                        updated.pop(var, None)
                self._rows[key] = updated
        self._rows[pivot] = reduced
        return True

    def determines_combination(self, combination: dict) -> bool:
        """Is the linear combination ``sum(coef * variable)`` fixed by the equations?"""
        return not self.reduce(combination)

    def determines(self, variable) -> bool:
        return self.determines_combination({variable: Fraction(1)})


def recoverable(equations: Iterable[dict], targets: Iterable) -> list:
    """The targets uniquely determined by the equations (in target order). ``[]`` means closed."""
    elim = Elimination()
    for equation in equations:
        elim.add(equation)
    return [t for t in targets if elim.determines(t)]


def _known(variable) -> dict:
    return {variable: Fraction(1)}


def _var(rev, *cell):
    """A cell variable; revision-tagged (``cell + (rev,)``) when ``rev`` is not ``None``."""
    return cell if rev is None else cell + (rev,)


def partner_window_equations(kind: str, index: int, present: set, regions: Iterable[str],
                             rev: Optional[int] = None) -> tuple:
    """Known cells, the withheld targets and the region-sum relation of ONE revision of one weekly or
    monthly partner window (``present`` = the row keys published, ``"ALL"`` included)."""
    regions = list(regions)
    keys = regions + [ALL]
    equations: list = []
    targets: list = []
    for key in keys:
        if key in present:
            equations.append(_known(_var(rev, kind, index, key)))
        else:
            targets.append(_var(rev, kind, index, key))
    equations.append({**{_var(rev, kind, index, r): Fraction(1) for r in regions},
                      _var(rev, kind, index, ALL): Fraction(-1)})
    return equations, targets


def partner_month_equation(index: int, key: str, month_rev: Optional[int], week_revs: list) -> dict:
    """A month cell equals the sum of its four weekly cells (the latest revision of each)."""
    return {_var(month_rev, "M", index, key): Fraction(1),
            **{_var(week_revs[i], "W", WEEKS_PER_MONTH * index + i, key): Fraction(-1)
               for i in range(WEEKS_PER_MONTH)}}


def partner_equations(published: dict, regions: Iterable[str]) -> tuple:
    """Relations for one day of one partner recipient, latest revisions only.

    ``published`` maps ``("W", i)`` / ``("M", j)`` to the set of row keys (region codes and ``"ALL"``)
    present in that series' latest revision. Returns ``(equations, targets)`` where each variable is
    ``(kind, index, key)`` and the targets are the withheld cells of the delivered series.
    """
    regions = list(regions)
    keys = regions + [ALL]
    equations: list = []
    targets: list = []
    for (kind, index), present in sorted(published.items()):
        more, withheld = partner_window_equations(kind, index, present, regions)
        equations.extend(more)
        targets.extend(withheld)
        if kind == "M":
            for key in keys:
                equations.append(partner_month_equation(index, key, None, [None] * WEEKS_PER_MONTH))
    return equations, targets


def supplier_equations(published: Iterable, skus: Iterable[str], regions: Iterable[str],
                       rev: Optional[int] = None) -> tuple:
    """Relations for one revision of one weekly series of one supplier recipient.

    ``published`` is the set of ``(sku, region_or_ALL)`` rows present. Each cell holds the three
    columns of ``SUPPLIER_COLUMNS``; variables are ``(sku, key, column)`` (``+ (rev,)`` when tagged).
    """
    present = set(published)
    regions = list(regions)
    keys = regions + [ALL]
    equations: list = []
    targets: list = []
    for sku in skus:
        for key in keys:
            for column in SUPPLIER_COLUMNS:
                if (sku, key) in present:
                    equations.append(_known(_var(rev, sku, key, column)))
                else:
                    targets.append(_var(rev, sku, key, column))
            equations.append({_var(rev, sku, key, "net_units"): Fraction(1),
                              _var(rev, sku, key, "units_sold"): Fraction(-1),
                              _var(rev, sku, key, "units_returned"): Fraction(1)})
        for column in SUPPLIER_COLUMNS:
            equations.append({**{_var(rev, sku, r, column): Fraction(1) for r in regions},
                              _var(rev, sku, ALL, column): Fraction(-1)})
    return equations, targets


def sticky_equation(older, newer) -> dict:
    """``x_rN == x_r(N-1)``: the same cell is the same unknown in two revisions of a series."""
    return {older: Fraction(1), newer: Fraction(-1)}


# ------------------------------------------------------------------ the whole delivered history


def _window_key(window_id: str) -> tuple:
    return ("W" if window_id[0] == "W" else "M", int(window_id[1:]))


class _Raw:
    """The oracle's raw (unsuppressed) cells of a delivery, to decide "raw value unchanged"."""

    def __init__(self, fixture, days: list):
        self.fixture, self.days = fixture, days
        self.applications = erasure_applications(fixture, days)
        self._states: dict = {}
        self._tables: dict = {}

    def table(self, report_type: str, window_id: str, day: int):
        key = (report_type, window_id, day)
        if key not in self._tables:
            if day not in self._states:
                self._states[day] = generation_state(self.fixture, day, self.days, self.applications)
            self._tables[key] = raw_tables(self._states[day], report_type, window_id)
        return self._tables[key]

    def partner_cells(self, d) -> dict:
        """``{region or ALL: (order_count, net_revenue_cents)}``: a cell is one unknown."""
        rows = self.table("regional_performance", d.window_id, d.delivered_day)
        return {r["region"]: (r["order_count"], r["net_revenue_cents"]) for r in rows}

    def supplier_cells(self, d) -> dict:
        supplier = d.recipient_id.split(":", 1)[1]
        rows = self.table("supplier_demand", d.window_id, d.delivered_day)[supplier]
        return {(r["sku"], r["region"]): {c: r[c] for c in SUPPLIER_COLUMNS} for r in rows}


def rank_check(fixture, days: Iterable[int], delivered: Optional[list] = None,
               cross_revision: bool = True) -> list:
    """Problems (readable strings) for every cell a recipient could recover by subtraction.

    ``[]`` means no suppressed additive cell of any partner or supplier recipient is uniquely
    determined by its full published history over ``days``. With ``cross_revision`` (the default) every
    delivered revision of a series is in the system, a withheld cell of an earlier revision is a target
    too, and the cross-revision sticky equation ``x_rN == x_r(N-1)`` is added for every cell that is
    withheld in r(N-1), published in rN and whose RAW value the oracle shows unchanged: a later
    revision that republishes it (a non-sticky leak) exposes the earlier one. ``cross_revision=False``
    is the older latest-revision-only check, kept to show what the cross-revision equations add.
    """
    days = list(days)
    delivered = oracle_deliveries(fixture, days) if delivered is None else delivered
    regions = sorted((r.region_code for r in fixture.regions), key=lambda c: c.encode("utf-8"))
    skus_of: dict = defaultdict(list)
    for product in fixture.products:
        skus_of[product.supplier_id].append(product.sku)
    by_recipient: dict = defaultdict(list)
    for d in delivered:
        by_recipient[d.recipient_id].append(d)
    raw = _Raw(fixture, days)

    problems: list = []
    for recipient in fixture.recipients:
        if recipient.recipient_class not in ("partner", "supplier"):
            continue
        history = by_recipient.get(recipient.recipient_id, [])
        if recipient.recipient_class == "partner":
            groups: dict = defaultdict(list)  # a month, its four weeks and every revision of them
            for d in history:
                kind, index = _window_key(d.window_id)
                groups[index if kind == "M" else index // WEEKS_PER_MONTH].append(d)
            for month in sorted(groups):
                problems.extend(_partner_problems(recipient.recipient_id, month, groups[month], regions, raw,
                                                  cross_revision))
        else:
            sid = recipient.recipient_id.split(":", 1)[1]
            for sku in skus_of[sid]:  # SKUs share no relation: each is its own system
                problems.extend(_supplier_problems(recipient.recipient_id, sku, history, regions, raw,
                                                   cross_revision))
    return problems


def _partner_problems(recipient_id: str, month: int, group: list, regions: list, raw: "_Raw",
                      cross_revision: bool) -> list:
    """One month group, evaluated on every day one of its windows got a delivery (on the other days the
    recipient holds the same rows, so the system is the same)."""
    keys = regions + [ALL]
    problems: list = []
    for day in sorted({d.delivered_day for d in group}):
        seen = [d for d in group if d.delivered_day <= day]  # delivery order = revision order
        by_window: dict = defaultdict(list)
        for d in seen:
            by_window[d.window_id].append(d)
        latest = {w: revs[-1] for w, revs in by_window.items()}
        if not cross_revision:
            published = {_window_key(w): {row["region"] for row in d.published_rows}
                         for w, d in latest.items()}
            equations, targets = partner_equations(published, regions)
            problems.extend(_partner_message(recipient_id, day, kind, index, key, None)
                            for kind, index, key in recoverable(equations, targets))
            continue
        equations: list = []
        targets: list = []
        for window_id, revs in sorted(by_window.items()):
            kind, index = _window_key(window_id)
            for d in revs:
                more, withheld = partner_window_equations(
                    kind, index, {row["region"] for row in d.published_rows}, regions, d.revision)
                equations.extend(more)
                targets.extend(withheld)
            for older, newer in zip(revs, revs[1:]):
                absent_old = set(keys) - {row["region"] for row in older.published_rows}
                republished = [key for key in keys
                               if key in absent_old and key in {row["region"] for row in newer.published_rows}]
                if not republished:
                    continue
                cells_old, cells_new = raw.partner_cells(older), raw.partner_cells(newer)
                for key in republished:
                    if cells_old.get(key) == cells_new.get(key):
                        equations.append(sticky_equation(_var(older.revision, kind, index, key),
                                                         _var(newer.revision, kind, index, key)))
        month_window, weeks = latest.get(f"M{month:02d}"), [
            latest.get(f"W{WEEKS_PER_MONTH * month + i:02d}") for i in range(WEEKS_PER_MONTH)]
        if month_window is not None:
            for key in keys:
                equations.append(partner_month_equation(
                    month, key, month_window.revision, [w.revision if w is not None else None for w in weeks]))
        problems.extend(_partner_message(recipient_id, day, kind, index, key, rev)
                        for kind, index, key, rev in recoverable(equations, targets))
    return problems


def _partner_message(recipient_id: str, day: int, kind: str, index: int, key: str, rev) -> str:
    revision = "" if rev is None else f" revision r{rev}"
    return (f"{recipient_id} day {day}: the {'week' if kind == 'W' else 'month'} {kind}{index:02d}"
            f"{revision} cell {key} (order_count, net_revenue_cents) is recoverable "
            "by subtraction from the published rows")


def _supplier_problems(recipient_id: str, sku: str, history: list, regions: list, raw: "_Raw",
                       cross_revision: bool) -> list:
    """One SKU of one supplier, per window, evaluated on every day that window got a delivery."""
    keys = regions + [ALL]
    by_window: dict = defaultdict(list)
    for d in history:
        by_window[d.window_id].append(d)
    problems: list = []
    for window_id, all_revs in sorted(by_window.items()):
        for upto in range(1, len(all_revs) + 1):
            revs, day = all_revs[:upto], all_revs[upto - 1].delivered_day
            if not cross_revision:
                published = {(row["sku"], row["region"]) for row in revs[-1].published_rows}
                equations, targets = supplier_equations(published, [sku], regions)
                problems.extend(_supplier_message(recipient_id, day, window_id, s, key, column, None)
                                for s, key, column in recoverable(equations, targets))
                continue
            equations, targets = [], []
            present: dict = {}
            for d in revs:
                present[d.revision] = {(row["sku"], row["region"]) for row in d.published_rows}
                more, withheld = supplier_equations(present[d.revision], [sku], regions, d.revision)
                equations.extend(more)
                targets.extend(withheld)
            for older, newer in zip(revs, revs[1:]):
                republished = [key for key in keys
                               if (sku, key) not in present[older.revision] and (sku, key) in present[newer.revision]]
                if not republished:
                    continue
                cells_old, cells_new = raw.supplier_cells(older), raw.supplier_cells(newer)
                for key in republished:
                    for column in SUPPLIER_COLUMNS:
                        if cells_old.get((sku, key), {}).get(column) == cells_new.get((sku, key), {}).get(column):
                            equations.append(sticky_equation(_var(older.revision, sku, key, column),
                                                             _var(newer.revision, sku, key, column)))
            problems.extend(_supplier_message(recipient_id, day, window_id, s, key, column, rev)
                            for s, key, column, rev in recoverable(equations, targets))
    return problems


def _supplier_message(recipient_id: str, day: int, window_id: str, sku: str, key: str, column: str,
                      rev) -> str:
    revision = "" if rev is None else f" r{rev}"
    return (f"{recipient_id} day {day}: {window_id}{revision} cell ({sku}, {key}) "
            f"{column} is recoverable by subtraction from the published rows")


def bound_pins(fixture, days: Iterable[int], delivered: Optional[list] = None) -> list:
    """Partner deliveries whose withheld regions are pinned by the integer bound alone.

    A withheld region of a partner report has at least one customer, so at least one order. When the
    ``ALL`` row is published, the withheld regions together hold ``S = ALL.order_count - sum of the
    published regions' order_count`` orders; with ``w`` withheld regions and ``S == w`` every one of
    them holds exactly one order, which the linear check cannot see. Returns one string per such
    delivery (``[]`` = no withheld partner cell is pinned this way). Only ``order_count`` is bounded:
    ``net_revenue_cents`` may be negative, so it has no bound.
    """
    days = list(days)
    delivered = oracle_deliveries(fixture, days) if delivered is None else delivered
    regions = [r.region_code for r in fixture.regions]
    out: list = []
    for d in delivered:
        if d.report_type != "regional_performance":
            continue
        rows = {row["region"]: row for row in d.published_rows}
        withheld = [r for r in regions if r not in rows]
        if ALL not in rows or not withheld:
            continue
        spread = rows[ALL]["order_count"] - sum(rows[r]["order_count"] for r in regions if r in rows)
        if spread == len(withheld):
            out.append(f"{d.pid}: withheld {sorted(withheld)} hold {spread} orders in total, one each")
    return out
