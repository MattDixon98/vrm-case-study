from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from vrm.hedging import add_months

SAMPLE_XLSX = Path(__file__).resolve().parents[1] / "data" / "CST_Case_Study_data_1_1.xlsx"


@pytest.fixture
def sample_xlsx() -> Path:
  return SAMPLE_XLSX


def make_deal(
  start_id: int = 1,
  fund: str = "Fund A",
  currency: str = "GBP",
  base: str = "EUR",
  principal: int = 1_000_000,
  coupon: int = 25_000,
  fx: float = 1.2,
  quarters: int = 4,
  start: date = date(2025, 3, 31),
) -> list[dict[str, Any]]:
  """Raw upload rows for one simple deal: invest, quarterly coupons, principal back with the last coupon."""
  rate = 1.0 if currency == base else fx
  rows = [_row(start_id, fund, start, "Investment", currency, -principal, rate, base)]
  for q in range(1, quarters + 1):
    d = add_months(start, 3 * q)
    rows.append(_row(start_id + len(rows), fund, d, "Interest", currency, coupon, rate, base))
  final_date = add_months(start, 3 * quarters)
  rows.append(_row(start_id + len(rows), fund, final_date, "Principal Repayment", currency, principal, rate, base))
  return rows


def _row(row_id: int, fund: str, d: date, kind: str, ccy: str, amount: int, rate: float, base: str) -> dict[str, Any]:
  return {
    "ID": row_id,
    "Fund Name": fund,
    "Date": f"{d:%d/%m/%Y} 00:00",
    "Cashflow Type": kind,
    "Local Currency": ccy,
    "Cashflow Amount Local": amount,
    "Cashflow Amount Base": round(amount * rate),
    "Base Currency": base,
  }
