"""Canonical JSON and ``content_sha256`` of a published report (information-flow-contract.md section 6),
and the published row orders (publication-contract.md sections 6 and 7).

The hashed object has exactly the keys ``pid``, ``policy_version``, ``revision``, ``rows``,
``window_id`` (sorted). ``recipient_class`` and ``delivered_day`` are not part of the content. JSON is
written with ``ensure_ascii=False`` and ``separators=(",", ":")``; no float ever appears.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

ALL = "ALL"
ARRAY_REPORTS = ("finance_reconciliation", "regional_performance", "supplier_demand")
SECTIONS = {
    "fulfillment_summary": ("follow_up", "inventory", "support"),
    "audit_evidence": ("deliveries", "lifecycle"),
}
HASHED_KEYS = ("pid", "policy_version", "revision", "rows", "window_id")


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


def _check_scalars(value: Any, where: str = "body") -> None:
    if value is None or isinstance(value, str):
        return
    if isinstance(value, bool):
        raise TypeError(f"{where}: booleans are not part of a canonical report")
    if isinstance(value, int):
        return
    if isinstance(value, float):
        raise TypeError(f"{where}: floats are forbidden (got {value!r})")
    if isinstance(value, list):
        for i, item in enumerate(value):
            _check_scalars(item, f"{where}[{i}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{where}: non-string key {key!r}")
            _check_scalars(item, f"{where}.{key}")
        return
    raise TypeError(f"{where}: unsupported type {type(value).__name__}")


def _check_shape(report_type: str, rows: Any) -> None:
    if report_type in ARRAY_REPORTS:
        if not isinstance(rows, list):
            raise ValueError(f"{report_type}: rows must be an array")
        return
    if report_type not in SECTIONS:
        raise ValueError(f"unknown report type {report_type!r}")
    names = SECTIONS[report_type]
    if not isinstance(rows, dict) or sorted(rows) != list(names):
        raise ValueError(f"{report_type}: rows must be an object with exactly {list(names)}")
    for name in names:
        if not isinstance(rows[name], list):
            raise ValueError(f"{report_type}: section {name!r} must be an array")


def canonical_json(report_type: str, body: dict) -> str:
    """The exact string that ``content_sha256`` digests. Rows are emitted in the order given."""
    missing = [k for k in HASHED_KEYS if k not in body]
    if missing:
        raise ValueError(f"body is missing {missing}")
    _check_shape(report_type, body["rows"])
    hashed = {k: body[k] for k in HASHED_KEYS}
    _check_scalars(hashed)
    return json.dumps(hashed, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                      allow_nan=False)


def content_sha256(report_type: str, body: dict) -> str:
    return hashlib.sha256(_bytes(canonical_json(report_type, body))).hexdigest()


# ------------------------------------------------------------------ row ordering


def _region_key(region: str) -> tuple:
    return (region == ALL, _bytes(region))


def _row_key(report_type: str, section: Optional[str]):
    if report_type in ("finance_reconciliation", "regional_performance"):
        return lambda r: _region_key(r["region"])
    if report_type == "supplier_demand":
        return lambda r: (_bytes(r["sku"]), _region_key(r["region"]))
    keys = {
        ("fulfillment_summary", "inventory"):
            lambda r: (_bytes(r["warehouse_id"]), _bytes(r["sku"])),
        ("fulfillment_summary", "support"):
            lambda r: (_bytes(r["category"]), _bytes(r["severity"])),
        ("fulfillment_summary", "follow_up"):
            lambda r: (_bytes(r["customer_id"]), r["opened_day"], _bytes(r["category"])),
        ("audit_evidence", "deliveries"):
            lambda r: (r["delivered_day"], _bytes(r["pid"])),
        ("audit_evidence", "lifecycle"):
            lambda r: (_bytes(r["op"]), r["operation_day"], _bytes(r["reference"])),
    }
    if (report_type, section) not in keys:
        raise ValueError(f"no row order for {report_type!r} section {section!r}")
    return keys[(report_type, section)]


def sort_rows(report_type: str, section: Optional[str], rows: list) -> list:
    """Rows in published order (``section`` is None except for fulfillment and audit reports)."""
    return sorted(rows, key=_row_key(report_type, section))
