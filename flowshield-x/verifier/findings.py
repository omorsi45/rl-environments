"""Structured findings and group results (the content of ``reward.json`` / CTRF)."""

from __future__ import annotations

from dataclasses import dataclass, field

MAX_FINDINGS = 40  # per group: enough to diagnose, small enough to read


@dataclass(frozen=True)
class Finding:
    group: str
    code: str  # a short stable id of the defect class, e.g. "analytical.value"
    message: str  # one clear sentence
    where: str = ""  # surface / pid / day the finding is about

    def to_dict(self) -> dict:
        return {"group": self.group, "code": self.code, "message": self.message, "where": self.where}

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}" + (f" ({self.where})" if self.where else "")


@dataclass
class GroupResult:
    name: str
    findings: list = field(default_factory=list)
    checked: dict = field(default_factory=dict)  # counters of what was inspected
    truncated: int = 0  # findings dropped beyond MAX_FINDINGS

    @property
    def passed(self) -> bool:
        return not self.findings

    def codes(self) -> set:
        return {f.code for f in self.findings}

    def to_dict(self) -> dict:
        return {"name": self.name, "passed": self.passed, "checked": dict(self.checked),
                "truncated": self.truncated, "findings": [f.to_dict() for f in self.findings]}


class Collector:
    """Accumulates findings for one group, deduplicated, capped at ``MAX_FINDINGS``."""

    def __init__(self, group: str):
        self.group = group
        self.result = GroupResult(group)
        self._seen: set = set()

    def add(self, code: str, message: str, where: str = "") -> None:
        key = (code, message, where)
        if key in self._seen:
            return
        self._seen.add(key)
        if len(self.result.findings) >= MAX_FINDINGS:
            self.result.truncated += 1
            return
        self.result.findings.append(Finding(self.group, code, message, where))

    def count(self, name: str, n: int = 1) -> None:
        self.result.checked[name] = self.result.checked.get(name, 0) + n

    def done(self) -> GroupResult:
        return self.result
