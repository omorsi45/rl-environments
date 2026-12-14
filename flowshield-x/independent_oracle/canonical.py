"""Canonical JSON and content hash (information-flow-contract.md section 6) and the published
row orders (publication-contract.md sections 6 and 7). Stdlib only, no floats.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

ARRAY_REPORTS = ("finance_reconciliation", "regional_performance", "supplier_demand")
FULFILLMENT_SECTIONS = ("follow_up", "inventory", "support")
AUDIT_SECTIONS = ("deliveries", "lifecycle")
HASHED_KEYS = ("pid", "policy_version", "revision", "rows", "window_id")
ALL = "ALL"


def _bytes(text: str) -> bytes:
    return text.encode("utf-8")


# ------------------------------------------------------------------ validation


def _reject_non_integers(value: Any, where: str = "body") -> None:
    """Only str, int (not bool), None, list and dict may appear; no floats anywhere."""
    if value is None or isinstance(value, str):
        return
    if isinstance(value, bool):
        raise TypeError(f"{where}: booleans are not part of any canonical report")
    if isinstance(value, int):
        return
    if isinstance(value, float):
        raise TypeError(f"{where}: floats are forbidden (got {value!r})")
    if isinstance(value, list):
        for i, item in enumerate(value):
            _reject_non_integers(item, f"{where}[{i}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{where}: non-string key {key!r}")
            _reject_non_integers(item, f"{where}.{key}")
        return
    raise TypeError(f"{where}: unsupported type {type(value).__name__}")


def _check_rows_shape(report_type: str, rows: Any) -> None:
    if report_type in ARRAY_REPORTS:
        if not isinstance(rows, list):
            raise ValueError(f"{report_type}: rows must be an array")
        return
    if report_type == "fulfillment_summary":
        sections = FULFILLMENT_SECTIONS
    elif report_type == "audit_evidence":
        sections = AUDIT_SECTIONS
    else:
        raise ValueError(f"unknown report type {report_type!r}")
    if not isinstance(rows, dict) or sorted(rows) != list(sections):
        raise ValueError(f"{report_type}: rows must be an object with exactly {list(sections)}")
    for name in sections:
        if not isinstance(rows[name], list):
            raise ValueError(f"{report_type}: section {name!r} must be an array")


# ----------------------------------------------------------------- canonical form


def canonical_json(report_type: str, body: dict) -> str:
    """The exact string that ``content_sha256`` digests.

    ``body`` carries at least pid, policy_version, revision, rows, window_id; every other key
    (recipient_class, delivered_day, ...) is not part of the hashed content and is dropped.
    Rows are emitted in the order given (use :func:`sort_rows` to obtain the published order).
    """
    missing = [k for k in HASHED_KEYS if k not in body]
    if missing:
        raise ValueError(f"body is missing {missing}")
    _check_rows_shape(report_type, body["rows"])
    hashed = {k: body[k] for k in HASHED_KEYS}
    _reject_non_integers(hashed)
    return json.dumps(hashed, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                      allow_nan=False)


def content_sha256(report_type: str, body: dict) -> str:
    return hashlib.sha256(_bytes(canonical_json(report_type, body))).hexdigest()


# ------------------------------------------------------------------ row ordering


def _region_key(region: str):
    return (region == ALL, _bytes(region))


def _row_key(report_type: str, section: Optional[str]):
    if report_type in ("finance_reconciliation", "regional_performance"):
        if section is not None:
            raise ValueError(f"{report_type} has no sections")
        return lambda r: _region_key(r["region"])
    if report_type == "supplier_demand":
        if section is not None:
            raise ValueError(f"{report_type} has no sections")
        return lambda r: (_bytes(r["sku"]), _region_key(r["region"]))
    if report_type == "fulfillment_summary":
        keys = {
            "inventory": lambda r: (_bytes(r["warehouse_id"]), _bytes(r["sku"])),
            "support": lambda r: (_bytes(r["category"]), _bytes(r["severity"])),
            "follow_up": lambda r: (_bytes(r["customer_id"]), r["opened_day"], _bytes(r["category"])),
        }
    elif report_type == "audit_evidence":
        keys = {
            "deliveries": lambda r: (r["delivered_day"], _bytes(r["pid"])),
            "lifecycle": lambda r: (_bytes(r["op"]), r["operation_day"], _bytes(r["reference"])),
        }
    else:
        raise ValueError(f"unknown report type {report_type!r}")
    if section not in keys:
        raise ValueError(f"{report_type}: section must be one of {sorted(keys)}, got {section!r}")
    return keys[section]


def sort_rows(report_type: str, section: Optional[str], rows: list) -> list:
    """Rows in published order. ``section`` is None except for fulfillment and audit reports."""
    return sorted(rows, key=_row_key(report_type, section))


def is_published_order(report_type: str, section: Optional[str], rows: list) -> bool:
    key = _row_key(report_type, section)
    keys = [key(r) for r in rows]
    return all(a <= b for a, b in zip(keys, keys[1:]))
