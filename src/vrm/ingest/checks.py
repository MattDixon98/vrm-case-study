"""Checks that need every row at once: duplicates, base currencies, FX rates and whole deals."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from decimal import Decimal
from statistics import median
from typing import Any

from vrm.ingest.results import FileRejected, make_issue
from vrm.ingest.rows import read_deal_code, read_row_id
from vrm.models import CashflowRecord, Issue, Severity

# A row whose FX rate (base / local) differs from its deal's rate by
# more than 0.01% is rejected as converted at the wrong rate.
FX_RATE_TOLERANCE = Decimal("0.0001")  # 0.01%


def reject_duplicate_ids(
  records: list[CashflowRecord], issues: list[Issue]
) -> tuple[list[CashflowRecord], set[int]]:
  """An ID that appears twice is rejected both times: we can't tell which row is right.

  Returns the records that are kept and the duplicated IDs.
  """
  # How many times each ID appears
  counts = Counter(r.id for r in records)

  # IDs that appear more than once
  dupes: set[int] = set()
  for row_id, count in counts.items():
    if count > 1:
      dupes.add(row_id)

  # One error per duplicated ID, in ID order
  for row_id in sorted(dupes):
    message = f"ID {row_id} appears {counts[row_id]} times"
    issues.append(make_issue(row_id, "ID", row_id, Severity.ERROR, "duplicate_id", message))

  # Keep only the records whose ID is unique
  kept: list[CashflowRecord] = []
  for record in records:
    if record.id not in dupes:
      kept.append(record)
  return kept, dupes


def check_base_currency_per_fund(records: list[CashflowRecord]) -> None:
  """A fund with two base currencies can't be valued, so the file is rejected."""
  by_fund: dict[str, set[str]] = defaultdict(set)
  for record in records:
    by_fund[record.fund_name].add(record.base_currency.value)
  
  for fund, currencies in by_fund.items():
    if len(currencies) > 1:
      raise FileRejected(f"{fund} has more than one base currency: {', '.join(sorted(currencies))}")


def reject_fx_outliers(
  records: list[CashflowRecord], issues: list[Issue]
) -> tuple[list[CashflowRecord], set[int]]:
  """Every row in a deal should convert at the client's one projected rate.

  Returns the records that are kept and the IDs of the rows rejected.
  """
  by_deal: dict[str, list[CashflowRecord]] = defaultdict(list)
  for record in records:
    by_deal[record.deal_code].append(record)

  bad: set[int] = set()
  for deal, deal_rows in by_deal.items():
    # Get the deal's rate is the median of its rows, so a single bad row can't move it
    deal_rate = Decimal(median(r.implied_fx_rate for r in deal_rows))

    # A row off by more than the tolerance is rejected. This is also what confirms a
    # transposed currency code, because if 'GPB' really is GBP its rate matches the GBP deal
    for row in deal_rows:
      deviation = abs(row.implied_fx_rate / deal_rate - 1)
      if deviation > FX_RATE_TOLERANCE:
        bad.add(row.id)
        message = (
          f"implied FX rate {row.implied_fx_rate:.6f} differs from the deal's "
          f"{deal_rate:.6f} ({deal})"
        )
        issue = make_issue(row.id, "Cashflow Amount Base", row.amount_base, Severity.ERROR, "fx_rate_mismatch", message)
        issues.append(issue)

  # Keep only the records whose rate matches their deal
  kept: list[CashflowRecord] = []
  for record in records:
    if record.id not in bad:
      kept.append(record)
  return kept, bad


def drop_incomplete_deals(
  records: list[CashflowRecord], rows: list[Mapping[str, Any]], issues: list[Issue]
) -> tuple[list[CashflowRecord], set[str]]:
  """Never load part of a deal. A deal with any rejected row is dropped entirely."""
  # Find the deal of every row that wasn't loaded
  loaded_ids = {r.id for r in records}
  rejected_deals: set[str] = set()
  for row in rows:
    row_id = read_row_id(row)
    if row_id is not None and row_id in loaded_ids:
      continue
    deal = read_deal_code(row)
    if deal is not None:
      rejected_deals.add(deal)

  # Nothing rejected, so every deal is complete
  if not rejected_deals:
    return records, rejected_deals

  # How many rows of each rejected deal did load, and so are about to be dropped
  dropped: Counter[str] = Counter()
  for record in records:
    if record.deal_code in rejected_deals:
      dropped[record.deal_code] += 1

  # One error per rejected deal, in deal order
  for deal in sorted(rejected_deals):
    message = f"{deal} has rejected rows, so its other {dropped[deal]} rows are not loaded"
    issues.append(make_issue(None, "Deal", deal, Severity.ERROR, "deal_rejected", message))

  # Keep only the records from deals with no rejected rows
  complete: list[CashflowRecord] = []
  for record in records:
    if record.deal_code not in rejected_deals:
      complete.append(record)
  return complete, rejected_deals
