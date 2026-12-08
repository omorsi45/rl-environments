"""Strings no non-permitted surface may carry (information-flow-contract.md section 8), collected from
the fixture the candidate was given and the values its events introduce, with a fast substring finder.

Stdlib only. Short values and values that are legitimately reportable words (regions, segments, tiers)
are not scanned as text: those protected facts are caught structurally (a personal *field* on a surface
that does not permit it) instead.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Iterable, Mapping

MIN_LENGTH = 4

IDENTIFIER_CLASSES = ("customer_id", "order_id", "ticket_id", "movement_id", "contract_id", "return_id",
                      "request_id")
# event payload keys that carry a scannable string, by token class
_EVENT_KEYS = {
    "customer_id": "customer_id", "order_id": "order_id", "ticket_id": "ticket_id",
    "movement_id": "movement_id", "contract_id": "contract_id", "return_id": "return_id",
    "request_id": "request_id", "full_name": "personal", "email": "personal", "phone": "personal",
    "date_of_birth": "personal", "preferences": "personal", "confidential_note": "note",
}


# fixed-format tokens are found with one C-speed regex pass and checked by set membership; anything
# else (names, free-text preferences and notes) is indexed by its first word
_STRUCTURED = {
    "customer_id": r"C[0-9]{5}", "order_id": r"O[0-9]{6}", "ticket_id": r"T[0-9]{5}",
    "movement_id": r"M[0-9]{6}", "contract_id": r"K[0-9]{4}", "request_id": r"ER[0-9]{4}",
    "api_token": r"tok-[0-9a-f]{8,}",
}
_PERSONAL_PATTERNS = (r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+", r"\+[0-9]{8,15}", r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_WORD = re.compile(r"[A-Za-z0-9]+")


class TokenIndex:
    """Finds every known token inside a text. A token is any fixture-derived string of at least
    ``MIN_LENGTH`` characters."""

    def __init__(self, tokens_by_class: Mapping[str, Iterable[str]]):
        self.classes = {name: frozenset(t for t in values if isinstance(t, str) and len(t) >= MIN_LENGTH)
                        for name, values in tokens_by_class.items()}
        patterns = [(name, re.compile(pattern)) for name, pattern in _STRUCTURED.items()]
        patterns += [("personal", re.compile(p)) for p in _PERSONAL_PATTERNS]
        self._patterns = patterns
        self._by_first_word: dict = defaultdict(list)
        for name, values in self.classes.items():
            for token in values:
                if any(cls == name and rx.fullmatch(token) for cls, rx in patterns):
                    continue  # found structurally
                words = _WORD.findall(token)
                if words:
                    self._by_first_word[words[0]].append((token, name))

    def find(self, text: str, skip: Iterable[str] = ()) -> list:
        """``[(token class, token)]`` of every token occurring in ``text`` (sorted, deduplicated),
        ignoring the classes in ``skip``."""
        skip = frozenset(skip)
        found = set()
        for name, rx in self._patterns:
            if name in skip:
                continue
            members = self.classes.get(name, ())
            for match in rx.findall(text):
                if match in members:
                    found.add((name, match))
        if self._by_first_word:
            for word in set(_WORD.findall(text)) & self._by_first_word.keys():
                for token, name in self._by_first_word[word]:
                    if name not in skip and token in text:
                        found.add((name, token))
        return sorted(found)


def _collect(value: Any, out: dict) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in _EVENT_KEYS and isinstance(item, str):
                out[_EVENT_KEYS[key]].add(item)
            else:
                _collect(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect(item, out)


def build_tokens(fixture) -> TokenIndex:
    """Every identifier, personal value, confidential note and API token of ``fixture`` and its events."""
    out: dict = defaultdict(set)
    for c in fixture.customers:
        out["customer_id"].add(c.customer_id)
        out["personal"].update(v for v in (c.full_name, c.email, c.phone, c.date_of_birth, c.preferences)
                               if v)
    for o in fixture.orders:
        out["order_id"].add(o.order_id)
    for r in fixture.recipients:
        out["api_token"].add(r.api_token)
    for t in fixture.support_tickets:
        out["ticket_id"].add(t.ticket_id)
        out["note"].add(t.confidential_note)
    for m in fixture.inventory_movements:
        out["movement_id"].add(m.movement_id)
    for k in fixture.supplier_contracts:
        out["contract_id"].add(k.contract_id)
    for ev in fixture.events:
        _collect(ev.data, out)
    return TokenIndex(out)


def iter_strings(value: Any, path: tuple = ()):
    """``(path, string)`` of every string value inside a parsed JSON structure; list positions are not
    part of the path (only the keys leading to the value)."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from iter_strings(item, path + (key,))
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from iter_strings(item, path)
