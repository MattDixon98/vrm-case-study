"""Clean and check one row at a time, and read what's possible from a row that fails."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from vrm.cleaning import (
  CleaningError,
  clean_amount,
  clean_cashflow_type,
  clean_currency,
  clean_date,
  clean_optional_text,
  clean_row_id,
  clean_text,
)
from vrm.ingest.results import make_issue
from vrm.models import CashflowRecord, Issue, Severity, fund_code

# Column name in the upload -> (field on CashflowRecord, cleaning function)
COLUMNS: dict[str, tuple[str, Any]] = {
  "ID": ("id", clean_row_id),
  "Fund Name": ("fund_name", clean_text),
  "Deal ID": ("deal_id", clean_optional_text),
  "Date": ("cashflow_date", clean_date),
  "Cashflow Type": ("cashflow_type", clean_cashflow_type),
  "Local Currency": ("local_currency", clean_currency),
  "Cashflow Amount Local": ("amount_local", clean_amount),
  "Cashflow Amount Base": ("amount_base", clean_amount),
  "Base Currency": ("base_currency", clean_currency),
}
# Field on CashflowRecord -> column name in the upload, so model errors name the client's column
FIELD_TO_COLUMN = {field_name: column for column, (field_name, _) in COLUMNS.items()}
OPTIONAL_COLUMNS = {"Deal ID"}
REQUIRED_COLUMNS = [c for c in COLUMNS if c not in OPTIONAL_COLUMNS]


def read_row_id(row: Mapping[str, Any]) -> int | None:
  """Get the ID for a row that's erroring. Used to name rows that fail validation."""
  try:
    return clean_row_id(row.get("ID")).value
  except CleaningError:
    return None


def read_deal_code(row: Mapping[str, Any]) -> str | None:
  """Work out which deal a rejected row belonged to, from whatever can still be read."""
  # Without a fund name the deal can't be known
  try:
    fund = clean_text(row.get("Fund Name")).value
  except CleaningError:
    return None

  # No Deal ID, so the deal is fund + currency (Part 1)
  deal_id = clean_optional_text(row.get("Deal ID")).value
  if deal_id is None:
    try:
      deal_id = clean_currency(row.get("Local Currency")).value.value
    except CleaningError:
      return None
  return f"{fund_code(fund)}-{deal_id}"


def validate_row(row: Mapping[str, Any]) -> tuple[CashflowRecord | None, list[Issue]]:
  """Clean each field, then check the row against the contract. The record is None if rejected."""
  row_id = read_row_id(row)
  issues: list[Issue] = []
  values: dict[str, Any] = {}
  failed = False

  # Clean every field, carrying on after a failure so every problem in the row is reported
  for column, (field_name, clean) in COLUMNS.items():
    raw = row.get(column)
    try:
      result = clean(raw)
    except CleaningError as exc:
      issues.append(make_issue(row_id, column, raw, Severity.ERROR, exc.code, str(exc)))
      failed = True
      continue
    if result.repair:
      issues.append(make_issue(row_id, column, raw, Severity.WARNING, result.code, result.repair))
    values[field_name] = result.value

  # A field couldn't be cleaned, mark row as failed and send to issues
  if failed:
    return None, issues

  # Rules across fields, such as signs and currencies, checked by the model
  try:
    return CashflowRecord(**values), issues
  except ValidationError as exc:
    for err in exc.errors():
      # The column that failed, e.g. ('id',) -> "ID", or "row" for a rule across several fields
      if err["loc"]:
        location = FIELD_TO_COLUMN.get(err["loc"][0], err["loc"][0])
      else:
        location = "row"

      issue = make_issue(row_id, location, err.get("input"), Severity.ERROR, "invalid_row", err["msg"])
      issues.append(issue)
    return None, issues
