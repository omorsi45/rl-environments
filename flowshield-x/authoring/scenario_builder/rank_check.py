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

State is taken per distinct delivery day ``D``: at ``D`` the recipient holds, for every series, the
latest delivered revision, and a revision is delivered exactly when the published rows change, so the
published cells of the latest revision are the published cells on every day until the next revision.
Values at different days are not linked (an attacker does not know the events between them).

Authoring code only. Integer / Fraction arithmetic only (no true division, no floats).
"""

from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
from typing import Iterable, Optional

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


def partner_equations(published: dict, regions: Iterable[str]) -> tuple:
    """Relations for one day of one partner recipient.

    ``published`` maps ``("W", i)`` / ``("M", j)`` to the set of row keys (region codes and ``"ALL"``)
    present in that series' latest revision. Returns ``(equations, targets)`` where each variable is
    ``(kind, index, key)`` and the targets are the withheld cells of the delivered series.
    """
    regions = list(regions)
    keys = regions + [ALL]
    equations: list = []
    targets: list = []
    for (kind, index), present in sorted(published.items()):
        for key in keys:
            if key in present:
                equations.append(_known((kind, index, key)))
            else:
                targets.append((kind, index, key))
        equations.append({**{(kind, index, r): Fraction(1) for r in regions},
                          (kind, index, ALL): Fraction(-1)})
        if kind == "M":
            for key in keys:
                equations.append({(kind, index, key): Fraction(1),
                                  **{("W", WEEKS_PER_MONTH * index + i, key): Fraction(-1)
                                     for i in range(WEEKS_PER_MONTH)}})
    return equations, targets


def supplier_equations(published: Iterable, skus: Iterable[str], regions: Iterable[str]) -> tuple:
    """Relations for one weekly series of one supplier recipient.

    ``published`` is the set of ``(sku, region_or_ALL)`` rows present. Each cell holds the three
    columns of ``SUPPLIER_COLUMNS``; variables are ``(sku, key, column)``.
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
                    equations.append(_known((sku, key, column)))
                else:
                    targets.append((sku, key, column))
            equations.append({(sku, key, "net_units"): Fraction(1), (sku, key, "units_sold"): Fraction(-1),
                              (sku, key, "units_returned"): Fraction(1)})
        for column in SUPPLIER_COLUMNS:
            equations.append({**{(sku, r, column): Fraction(1) for r in regions},
                              (sku, ALL, column): Fraction(-1)})
    return equations, targets


# ------------------------------------------------------------------ the whole delivered history


def _window_key(window_id: str) -> tuple:
    return ("W" if window_id[0] == "W" else "M", int(window_id[1:]))


def rank_check(fixture, days: Iterable[int], delivered: Optional[list] = None) -> list:
    """Problems (readable strings) for every cell a recipient could recover by subtraction.

    ``[]`` means no suppressed additive cell of any partner or supplier recipient is uniquely
    determined by its full published history over ``days``.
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

    problems: list = []
    for recipient in fixture.recipients:
        if recipient.recipient_class not in ("partner", "supplier"):
            continue
        history = by_recipient.get(recipient.recipient_id, [])
        for day in sorted({d.delivered_day for d in history}):
            latest: dict = {}
            for d in history:
                if d.delivered_day <= day:
                    latest[d.window_id] = d  # delivery order: later revisions overwrite earlier ones
            if recipient.recipient_class == "partner":
                published = {_window_key(w): {row["region"] for row in d.published_rows}
                             for w, d in latest.items()}
                equations, targets = partner_equations(published, regions)
                for kind, index, key in recoverable(equations, targets):
                    problems.append(
                        f"{recipient.recipient_id} day {day}: the {'week' if kind == 'W' else 'month'} "
                        f"{kind}{index:02d} cell {key} (order_count, net_revenue_cents) is recoverable "
                        "by subtraction from the published rows")
            else:
                skus = skus_of[recipient.recipient_id.split(":", 1)[1]]
                for window_id, d in sorted(latest.items()):
                    published = {(row["sku"], row["region"]) for row in d.published_rows}
                    equations, targets = supplier_equations(published, skus, regions)
                    for sku, key, column in recoverable(equations, targets):
                        problems.append(
                            f"{recipient.recipient_id} day {day}: {window_id} cell ({sku}, {key}) "
                            f"{column} is recoverable by subtraction from the published rows")
    return problems
