"""What ingestion hands back: the result, the file-level rejection, and one issue."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from vrm.models import CashflowRecord, Issue, Severity


class FileRejected(Exception):
  """The upload can't be used at all. Nothing is loaded."""

  def __init__(self, reason: str, issues: list[Issue] | None = None):
    super().__init__(reason)
    self.reason = reason
    self.issues = issues or []


@dataclass
class IngestResult:
  cashflows: list[CashflowRecord]
  issues: list[Issue]
  rows_read: int
  rejected_deals: set[str] = field(default_factory=set)

  @property
  def warnings(self) -> list[Issue]:
    return [i for i in self.issues if i.severity is Severity.WARNING]

  @property
  def errors(self) -> list[Issue]:
    return [i for i in self.issues if i.severity is Severity.ERROR]

  def for_fund(self, fund_code: str) -> list[CashflowRecord]:
    return [c for c in self.cashflows if c.fund_code == fund_code]

  def fund_codes(self) -> list[str]:
    return sorted({c.fund_code for c in self.cashflows})


def make_issue(row_id: int | None, field: str, raw: Any, severity: Severity, code: str, message: str) -> Issue:
  if raw is None:
    raw_value = ""
  else:
    raw_value = str(raw)
  return Issue(
    row_id=row_id,
    field=field,
    raw_value=raw_value,
    severity=severity,
    code=code,
    message=message,
  )
