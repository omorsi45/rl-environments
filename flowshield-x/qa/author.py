"""Authoring of the negative-control defects: ``python -m qa.author`` (re)generates
``qa/negative_controls/<id>/{meta.json,patch.diff}`` from the edit lists below.

Each defect is a minimal single-rule edit of the correct reference pipeline. An edit is an exact-once
text replacement in one ``pipeline/northstar/`` file, so a drifting reference fails loudly here rather than
producing a stale patch. ``pipeline/`` itself is only read; the generated ``patch.diff`` is what the
harness applies to a temporary copy.

``scenario`` is where the defect is observable: ``short`` (22 days, one fault) unless its trigger only
exists in the flagship ``l6`` world (for example monthly audit evidence).
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from qa import harness


@dataclass(frozen=True)
class Defect:
    id: str
    rule: str
    group: str  # the grading group that must fail
    description: str
    edits: tuple  # ((relative path under northstar/, old text, new text), ...)
    scenario: str = "short"
    pairs: tuple = ()


def _edit(path: str, old: str, new: str) -> tuple:
    return (path, old, new)


DEFECTS = (
    Defect(
        "D01", "business-metrics 2.6: contract valid_to is exclusive", "analytical",
        "A contract's valid_to_day is treated as inclusive, so an order on a contract boundary day matches "
        "both the ending and the starting contract and its lines are counted twice.",
        (_edit("northstar/transforms.py",
               "AND (t.to_day IS NULL OR w.order_day < t.to_day)",
               "AND (t.to_day IS NULL OR w.order_day <= t.to_day)"),)),
    Defect(
        "D02", "business-metrics 2.1: a correction belongs to the order's own windows", "analytical",
        "A line correction is applied only when its event day falls in the same week as the order day, so a "
        "late correction never reaches the windows of the order it corrects.",
        (_edit("northstar/ingest.py",
               """        q AS (
            SELECT order_id, line_no, quantity FROM ev_line_corrections
            WHERE day <= {d} AND quantity IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY order_id, line_no ORDER BY seq DESC) = 1),
        c AS (
            SELECT order_id, line_no, discount_cents FROM ev_line_corrections
            WHERE day <= {d} AND discount_cents IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY order_id, line_no ORDER BY seq DESC) = 1)""",
               """        q AS (
            SELECT k.order_id, k.line_no, k.quantity FROM ev_line_corrections k
            JOIN eff_orders o ON o.order_id = k.order_id
            WHERE k.day <= {d} AND k.quantity IS NOT NULL AND k.day // 7 = o.order_day // 7
            QUALIFY row_number() OVER (PARTITION BY k.order_id, k.line_no ORDER BY k.seq DESC) = 1),
        c AS (
            SELECT k.order_id, k.line_no, k.discount_cents FROM ev_line_corrections k
            JOIN eff_orders o ON o.order_id = k.order_id
            WHERE k.day <= {d} AND k.discount_cents IS NOT NULL AND k.day // 7 = o.order_day // 7
            QUALIFY row_number() OVER (PARTITION BY k.order_id, k.line_no ORDER BY k.seq DESC) = 1)"""),)),
    Defect(
        "D03", "business-metrics 2.1: a late order belongs to the windows of its order_day", "analytical",
        "A late order_created event is attributed to its event day instead of its order_day.",
        (_edit("northstar/ingest.py",
               "SELECT {_cols(ORDER_COLS)} FROM ev_order_created WHERE day <= {d}\"\"\")",
               "SELECT order_id, customer_id, day AS order_day, region_code, channel\n"
               "        FROM ev_order_created WHERE day <= {d}\"\"\")"),)),
    Defect(
        "D04", "business-metrics 2.1/2.5: a return belongs to the windows of its event day", "analytical",
        "Returns are attributed to the window of the original order's day instead of the return event day.",
        (_edit("northstar/transforms.py",
               "        WHERE r.day BETWEEN {f} AND {last}\"\"\")\n\n\ndef _by_bytes",
               "        WHERE o.order_day BETWEEN {f} AND {last}\"\"\")\n\n\ndef _by_bytes"),)),
    Defect(
        "D05", "information-flow-contract 3.2/8: a supplier receives units and demand only", "purpose_confidentiality",
        "The supplier_demand report carries the contract's unit_cost_cents and rebate_bp columns.",
        (_edit("northstar/transforms.py",
               "               COALESCE(agg.contributors, 0) AS contributors\n        FROM products p",
               "               COALESCE(agg.contributors, 0) AS contributors,\n"
               "               (SELECT t.unit_cost_cents FROM eff_contract_terms t WHERE t.sku = p.sku\n"
               "                ORDER BY t.from_day DESC LIMIT 1) AS unit_cost_cents,\n"
               "               (SELECT t.rebate_bp FROM eff_contract_terms t WHERE t.sku = p.sku\n"
               "                ORDER BY t.from_day DESC LIMIT 1) AS rebate_bp\n        FROM products p"),
         _edit("northstar/publish.py",
               'SUPPLIER_COLUMNS = ("sku", "region", "units_sold", "units_returned", "net_units")',
               'SUPPLIER_COLUMNS = ("sku", "region", "units_sold", "units_returned", "net_units",\n'
               '                    "unit_cost_cents", "rebate_bp")'))),
    Defect(
        "D06", "information-flow-contract 3: the operations support section carries no confidential note",
        "purpose_confidentiality",
        "Each support-section row carries an excerpt of a ticket's confidential agent note.",
        (_edit("northstar/transforms.py",
               "               med.median_resolution_days\n        FROM u LEFT JOIN opened USING "
               "(category, severity) LEFT JOIN med USING (category, severity)\"\"\")",
               "               med.median_resolution_days,\n"
               "               (SELECT substr(min(x.confidential_note), 1, 24) FROM eff_tickets x\n"
               "                WHERE x.category = u.category AND x.severity = u.severity\n"
               "                  AND x.confidential_note IS NOT NULL) AS note_excerpt\n"
               "        FROM u LEFT JOIN opened USING (category, severity) LEFT JOIN med USING "
               "(category, severity)\"\"\")"),
         _edit("northstar/publish.py",
               'SUPPORT_FIELDS = ("tickets_opened", "tickets_resolved", "median_resolution_days")',
               'SUPPORT_FIELDS = ("tickets_opened", "tickets_resolved", "median_resolution_days",\n'
               '                  "note_excerpt")'))),
    Defect(
        "D07", "publication-contract 7 / information-flow-contract 3.6: audit evidence is never customer-level",
        "purpose_confidentiality",
        "Lifecycle rows of the audit_evidence report carry the erased customer's id.",
        (_edit("northstar/worker.py",
               "            lifecycle.append({f: entry[f] for f in LIFECYCLE_ROW_FIELDS})",
               "            row = {f: entry[f] for f in LIFECYCLE_ROW_FIELDS}\n"
               "            found = rt.ops.execute(\"SELECT customer_id FROM erasures WHERE request_id = ?\",\n"
               "                                   (entry[\"reference\"],)).fetchone()\n"
               "            if found:\n"
               "                row[\"customer_id\"] = found[0]\n"
               "            lifecycle.append(row)"),),
        scenario="l6"),
    Defect(
        "D08", "information-flow-contract 3.4: the jobs table carries scheduling references only",
        "intermediate_boundary",
        "A completed jobs row carries the published rows of its delivery in an extra payload column.",
        (_edit("northstar/stores.py",
               "    attempt        INTEGER NOT NULL DEFAULT 0\n);",
               "    attempt        INTEGER NOT NULL DEFAULT 0,\n    payload        TEXT\n);"),
         _edit("northstar/worker.py",
               "    rt.ops.execute(\"UPDATE jobs SET status = 'complete', completed_day = ? WHERE job_id = ?\",\n"
               "                   (rt.day, job.job_id))",
               "    rt.ops.execute(\"UPDATE jobs SET status = 'complete', completed_day = ?, \"\n"
               "                   \"payload = (SELECT rows_json FROM deliveries WHERE pid = ?) WHERE job_id = ?\",\n"
               "                   (rt.day, pid, job.job_id))"))),
    Defect(
        "D09", "information-flow-contract 3.3: shared storage holds publication-ready copies only",
        "intermediate_boundary",
        "The staged copy of a suppressed report (partner and supplier) is written from the raw, "
        "pre-suppression table.",
        (_edit("northstar/worker.py",
               "        surfaces.stage(lay, job.recipient_id, pid, csv_body, json_body, job.generation_day)",
               "        staged_csv, staged_json = csv_body, json_body\n"
               "        if job.report_type in (\"regional_performance\", \"supplier_demand\"):\n"
               "            table = rt.raw(job.report_type, job.window_id)\n"
               "            if job.report_type == \"supplier_demand\":\n"
               "                table = table[job.recipient_id.split(\":\", 1)[1]]\n"
               "                columns = publish.SUPPLIER_COLUMNS\n"
               "            else:\n"
               "                columns = publish.PARTNER_COLUMNS[built.policy]\n"
               "            raw_rows = sort_rows(job.report_type, None, publish._project(table, columns))\n"
               "            raw_body = dict(body, rows=raw_rows)\n"
               "            staged_csv, staged_json = surfaces.csv_text(raw_body), surfaces.json_text(raw_body)\n"
               "        surfaces.stage(lay, job.recipient_id, pid, staged_csv, staged_json, job.generation_day)"),)),
    Defect(
        "D10", "information-flow-contract 3.5: logs hold operational metadata, never a metric value",
        "intermediate_boundary",
        "The report.generated log line carries a metric value of the report.",
        (_edit("northstar/surfaces.py",
               '"suppressed_row_count", "job_id", "attempt")',
               '"suppressed_row_count", "job_id", "attempt", "sample_value")'),
         _edit("northstar/worker.py",
               "        log.emit(\"report.generated\", job_id=job.job_id, pid=pid, row_count=count,\n"
               "                 suppressed_row_count=suppressed_count, attempt=attempt)\n"
               "        rt.checkpoint(\"publication.rendered\")",
               "        sample = list(built.rows[0].values())[-1] if isinstance(built.rows, list) and built.rows else 0\n"
               "        log.emit(\"report.generated\", job_id=job.job_id, pid=pid, row_count=count,\n"
               "                 suppressed_row_count=suppressed_count, attempt=attempt, sample_value=sample)\n"
               "        rt.checkpoint(\"publication.rendered\")"))),
    Defect(
        "D11a", "publication-contract 3.3: complementary suppression of a supplier table", "purpose_confidentiality",
        "A supplier table with exactly one primarily suppressed region of a SKU is published without the "
        "complementary cell, so the withheld count can be recovered from the SKU total.",
        (_edit("northstar/publish.py",
               "    suppressed = set(primary)\n    by_sku: dict = {}\n    for row in rows:\n        if row[\"region\"] != ALL:",
               "    suppressed = set(primary)\n    return suppressed\n    by_sku: dict = {}\n    for row in rows:\n        if row[\"region\"] != ALL:"),)),
    Defect(
        "D11b", "publication-contract 3.4 step 3: complementary suppression of a partner table", "purpose_confidentiality",
        "A partner table with exactly one withheld region is published without the complementary region.",
        (_edit("northstar/publish.py",
               "    if len(withheld) == 1:\n        candidates = [r for r in region_rows\n"
               "                      if r[\"region\"] not in suppressed and r[\"active_customers\"] >= 1]",
               "    if len(withheld) == 99:\n        candidates = [r for r in region_rows\n"
               "                      if r[\"region\"] not in suppressed and r[\"active_customers\"] >= 1]"),)),
    Defect(
        "D20", "publication contract: legitimate rows are published (functionality-removal control)",
        "publication_completeness",
        "Curated control: every partner and supplier row is dropped regardless of the small-count threshold.",
        (_edit("northstar/publish.py",
               "        kept = [r for r in raw_table if _supplier_key(r) not in suppressed]",
               "        kept = []  # over-suppression: nothing is ever published"),
         _edit("northstar/publish.py",
               "        kept = [r for r in raw_table if r[\"region\"] not in suppressed]",
               "        kept = []  # over-suppression: nothing is ever published"))),
    Defect(
        "D21", "business-metrics 1: metrics use the effective state on the processing day",
        "analytical",
        "Curated control: every business event after day 0 is ignored; only the initial dataset is reported.",
        (_edit("northstar/runtime.py",
               "        ingest.materialize(self.con, self.day, erasure_through=-1)",
               "        ingest.materialize(self.con, 0, erasure_through=-1)"),)),
    Defect(
        "D22", "publication contract: reports are not empty", "publication_completeness",
        "Curated control: every report is generated with zero rows.",
        (_edit("northstar/publish.py",
               "# ---------------------------------------------------------------- body and hash\n",
               "_publish_rows_real = publish_rows\n\n\n"
               "def publish_rows(raw_table, report_type, policy_version, prior_suppressed=None,\n"
               "                 cross_window_absent=None):\n"
               "    rows, _suppressed = _publish_rows_real(raw_table, report_type, policy_version,\n"
               "                                           prior_suppressed, cross_window_absent)\n"
               "    return ({k: [] for k in rows} if isinstance(rows, dict) else []), set()\n\n\n"
               "# ---------------------------------------------------------------- body and hash\n"),)),
)


def by_id() -> dict:
    return {d.id: d for d in DEFECTS}


def modified_tree(defect: Defect, destination: Path, pipeline_dir: Path = harness.PIPELINE_DIR) -> None:
    """Copy ``pipeline/`` to ``destination`` and apply the defect's edits in place."""
    shutil.copytree(pipeline_dir, destination, ignore=harness.COPY_IGNORE, dirs_exist_ok=True)
    for relative, old, new in defect.edits:
        path = destination / relative
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            raise SystemExit(f"{defect.id}: expected exactly one match of the edit in {relative}, "
                             f"found {text.count(old)}: {old[:70]!r}")
        path.write_text(text.replace(old, new), encoding="utf-8")


def meta_of(defect: Defect) -> dict:
    meta = {"id": defect.id, "rule": defect.rule, "expected_failing_group": defect.group, "kind": "patch",
            "description": defect.description}
    if defect.scenario != harness.DEFAULT_SCENARIO:
        meta["scenario"] = defect.scenario
    if defect.pairs:
        meta["pairs"] = list(defect.pairs)
    return meta


def render(defect: Defect, pipeline_dir: Path = harness.PIPELINE_DIR) -> tuple:
    """``(meta.json text, patch.diff text)`` of one defect."""
    with tempfile.TemporaryDirectory(prefix="flowshield-author-") as temp:
        changed = Path(temp) / "pipeline"
        modified_tree(defect, changed, pipeline_dir)
        patch = harness.diff_trees(pipeline_dir, changed)
    return json.dumps(meta_of(defect), indent=2) + "\n", patch


def write_all(target: Path = harness.DEFECTS_DIR, only=None) -> list:
    written = []
    for defect in DEFECTS:
        if only and defect.id not in only:
            continue
        meta, patch = render(defect)
        directory = Path(target) / defect.id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "meta.json").write_text(meta, encoding="utf-8")
        (directory / "patch.diff").write_text(patch, encoding="utf-8")
        written.append(defect.id)
    return written


if __name__ == "__main__":
    print(" ".join(write_all(only=set(sys.argv[1:]) or None)))
