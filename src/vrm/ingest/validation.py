"""The order everything runs in: each row on its own, then the checks across rows."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from vrm.ingest.checks import (
  check_base_currency_per_fund,
  drop_incomplete_deals,
  reject_duplicate_ids,
  reject_fx_outliers,
)
from vrm.ingest.results import FileRejected, IngestResult
from vrm.ingest.rows import REQUIRED_COLUMNS, read_row_id, validate_row
from vrm.models import CashflowRecord, Issue

# More rows rejected than this and the whole file is rejected (Part 2).
MAX_REJECTED_SHARE = 0.05


def validate_rows(rows: list[Mapping[str, Any]]) -> IngestResult:
  """Clean and validate rows. Raises FileRejected if the file can't be used."""
  # No data rows
  if not rows:
    raise FileRejected("file has no data rows")

  # A required column is missing
  missing = [c for c in REQUIRED_COLUMNS if c not in rows[0]]
  if missing:
    raise FileRejected(f"missing required columns: {', '.join(missing)}")

  issues: list[Issue] = []
  records: list[CashflowRecord] = []
  rejected_ids: set[int] = set()
  unidentified_rows = 0  # rejected rows with no usable ID

  # Clean and validate each row on its own
  for row in rows:
    record, row_issues = validate_row(row)
    issues.extend(row_issues)
    if record is None:
      row_id = read_row_id(row)
      if row_id is None:
        unidentified_rows += 1
      else:
        rejected_ids.add(row_id)
      continue
    records.append(record)

  # Checks that need every row at once
  records, duplicate_ids = reject_duplicate_ids(records, issues)
  rejected_ids.update(duplicate_ids)

  check_base_currency_per_fund(records)

  records, fx_mismatch_ids = reject_fx_outliers(records, issues)
  rejected_ids.update(fx_mismatch_ids)

  # Too many rows rejected, so the whole file is
  rejected_rows = len(rejected_ids) + unidentified_rows
  if rejected_rows / len(rows) > MAX_REJECTED_SHARE:
    raise FileRejected(
      f"{rejected_rows} of {len(rows)} rows rejected, over the "
      f"{MAX_REJECTED_SHARE:.0%} limit",
      issues,
    )

  # Never load part of a deal
  records, rejected_deals = drop_incomplete_deals(records, rows, issues)
  
  # Same order every time, whatever order the client sent the rows in
  records.sort(key=lambda r: (r.fund_code, r.deal_code, r.cashflow_date, r.id))
  
  return IngestResult(records, issues, len(rows), rejected_deals)
