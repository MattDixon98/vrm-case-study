"""A hash of the cleaned cashflows, so the same projections uploaded twice are spotted (idempotency)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

from vrm.models import CashflowRecord


def _canonical_row(record: CashflowRecord) -> list[str]:
  """The fields that define a cashflow, as text. The client's row ID is left out."""
  return [
    record.fund_code,
    record.deal_code,
    record.cashflow_date.isoformat(),
    record.cashflow_type.value,
    record.local_currency.value,
    str(record.amount_local),
    str(record.amount_base),
    record.base_currency.value,
  ]


def content_hash(cashflows: Iterable[CashflowRecord]) -> str:
  """SHA-256 of the cleaned cashflows, the same whatever the row order or file format (`dim_snapshot.content_hash`)."""
  # Sorted so that reordered rows give the same hash
  canonical = sorted(_canonical_row(r) for r in cashflows)
  encoded = json.dumps(canonical).encode()
  return hashlib.sha256(encoded).hexdigest()
