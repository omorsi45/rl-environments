"""Reporting windows (data-catalog.md section 5): week ``w`` covers days ``7w..7w+6`` (id ``W<nn>``) and
month ``m`` days ``28m..28m+27`` (id ``M<nn>``)."""

from __future__ import annotations

import re

_ID = re.compile(r"^([WM])([0-9]{2,})$")


class Window:
    __slots__ = ("kind", "index")

    def __init__(self, kind: str, index: int):
        self.kind = kind  # "week" or "month"
        self.index = index

    @classmethod
    def week(cls, index: int) -> "Window":
        return cls("week", index)

    @classmethod
    def month(cls, index: int) -> "Window":
        return cls("month", index)

    @classmethod
    def parse(cls, text: str) -> "Window":
        match = _ID.match(text)
        if match is None:
            raise ValueError(f"bad window id {text!r}")
        window = cls("week" if match.group(1) == "W" else "month", int(match.group(2)))
        if window.id != text:
            raise ValueError(f"bad window id {text!r}")
        return window

    @property
    def length(self) -> int:
        return 7 if self.kind == "week" else 28

    @property
    def first(self) -> int:
        return self.index * self.length

    @property
    def last(self) -> int:
        return self.first + self.length - 1

    @property
    def id(self) -> str:
        return ("W" if self.kind == "week" else "M") + "%02d" % self.index

    def days(self) -> range:
        return range(self.first, self.last + 1)

    def contains(self, day: int) -> bool:
        return self.first <= day <= self.last

    def __eq__(self, other) -> bool:
        return isinstance(other, Window) and (self.kind, self.index) == (other.kind, other.index)

    def __hash__(self) -> int:
        return hash((self.kind, self.index))

    def __repr__(self) -> str:
        return f"Window({self.id})"
