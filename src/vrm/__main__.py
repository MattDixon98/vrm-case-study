"""Command line: python -m vrm [FILE] [--fund "Fund I"] [--output output/]

Validates the whole upload, then computes IRR, NAV and hedge recommendations for
one fund (Fund I by default, as the brief asks). Prints a report and writes CSV
files for each table to the output folder.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel

from vrm.analytics import FundAnalytics, IrrError, fund_analytics
from vrm.hedging import recommend_hedges
from vrm.ingest import FileRejected, IngestResult, content_hash, ingest
from vrm.models import HedgeTrade, Issue, NavPoint, fund_code

DEFAULT_FILE = Path("data/CST_Case_Study_data_1_1.xlsx")


# --- Printing ----------------------------------------------------------------------


def _table(
  header: list[str], rows: list[list[object]], out: TextIO | None = None, align_right: bool = False
) -> None:
  """Print rows as a plain-text table with each column padded to its widest cell."""
  out = out or sys.stdout

  # Every cell as text, header first
  text_rows = [header]
  for row in rows:
    text_rows.append([str(cell) for cell in row])

  # Each column is as wide as its widest cell
  widths: list[int] = []
  for column in range(len(header)):
    widths.append(max(len(row[column]) for row in text_rows))

  def format_row(row: list[str]) -> str:
    parts: list[str] = []
    for column, cell in enumerate(row):
      # Amounts such as '1,234.00' are right-aligned so their digits line up
      looks_numeric = cell[:1] in "-0123456789" and "," in cell
      if align_right and looks_numeric:
        parts.append(cell.rjust(widths[column]))
      else:
        parts.append(cell.ljust(widths[column]))
    return "  ".join(parts).rstrip()

  print(format_row(text_rows[0]), file=out)
  print("  ".join("-" * width for width in widths), file=out)
  for row in text_rows[1:]:
    print(format_row(row), file=out)


def _print_issues(issues: Iterable[Issue], out: TextIO | None = None) -> None:
  issues = list(issues)
  if not issues:
    return
  header = ["Row", "Field", "Raw value", "Severity", "What happened"]
  rows: list[list[object]] = []
  for issue in issues:
    row_id = issue.row_id or "-"
    rows.append([row_id, issue.field, repr(issue.raw_value), issue.severity.value, issue.message])
  _table(header, rows, out=out)


def _print_ingest(path: Path, result: IngestResult) -> None:
  counts = (
    f"{result.rows_read} rows, {len(result.cashflows)} loaded, "
    f"{len(result.warnings)} repaired, {len(result.errors)} errors"
  )
  print(f"Ingested {path}: {counts}")
  if result.rejected_deals:
    print(f"Deals not loaded: {', '.join(sorted(result.rejected_deals))}")
  _print_issues(result.issues)


def _nav_row(point: NavPoint) -> list[object]:
  return [
    point.valuation_date,
    f"{point.cashflow_local:,.2f}",
    f"{point.nav_local:,.2f}",
    f"{point.nav_base:,.2f}",
  ]


def _print_analytics(analytics: FundAnalytics, snapshot_id: str) -> None:
  print(f"\n{analytics.fund_code} (base {analytics.base_currency.value}, snapshot S{snapshot_id})")
  _table(
    ["Scope", "Currency", "IRR"],
    [[irr.scope.value, irr.currency.value, f"{irr.irr:.4%}"] for irr in analytics.irrs],
  )
  for currency, schedule in analytics.nav_schedules.items():
    print(f"\nNAV schedule, {currency.value} (discounted at {schedule[0].irr_used:.4%})")
    header = ["Date", "Cashflow", "NAV", f"NAV ({analytics.base_currency.value})"]
    rows = [_nav_row(point) for point in schedule]
    _table(header, rows, align_right=True)


def _trade_row(trade: HedgeTrade) -> list[object]:
  return [
    trade.trade_date,
    trade.value_date,
    trade.action.value,
    trade.sell_currency.value,
    f"{trade.notional_sell:,.2f}",
    trade.buy_currency.value,
    trade.trade_ref,
  ]


def _print_trades(trades: list[HedgeTrade]) -> None:
  print(f"\nHedge recommendations: {len(trades)} FX forwards (status: recommended)")
  header = ["Trade date", "Value date", "Action", "Sell", "Notional", "Buy", "Trade ref"]
  rows = [_trade_row(trade) for trade in trades]
  _table(header, rows, align_right=True)


# --- Files -------------------------------------------------------------------------


def _write_csv(path: Path, rows: Sequence[BaseModel]) -> None:
  """Write models as CSV rows, with their field names as the header."""
  path.parent.mkdir(parents=True, exist_ok=True)
  with path.open("w", newline="") as f:
    # No rows still leaves an empty file, so a re-run never keeps stale results
    if not rows:
      return
    records = [row.model_dump(mode="json") for row in rows]
    writer = csv.DictWriter(f, fieldnames=list(records[0]))
    writer.writeheader()
    writer.writerows(records)


# --- Command line ------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
  parser = argparse.ArgumentParser(prog="vrm", description=__doc__.splitlines()[0])
  parser.add_argument("file", nargs="?", type=Path, default=DEFAULT_FILE, help="cashflow upload, .csv or .xlsx")
  parser.add_argument("--fund", default="Fund I", help='fund name or code (default: "Fund I")')
  parser.add_argument("--output", type=Path, default=Path("output"), help="folder for CSV results")
  args = parser.parse_args(argv)

  # Validate the whole upload, stopping if the file is rejected
  try:
    result = ingest(args.file)
  except FileRejected as exc:
    print(f"File rejected: {exc.reason}", file=sys.stderr)
    _print_issues(exc.issues, out=sys.stderr)
    return 2

  _print_ingest(args.file, result)

  # Fund not in the file, or none of its deals loaded
  code = fund_code(args.fund)
  cashflows = result.for_fund(code)
  if not cashflows:
    available = ", ".join(result.fund_codes())
    print(f"\nNo loaded cashflows for {args.fund!r}. Funds available: {available}", file=sys.stderr)
    return 1

  # Analytics for the chosen fund, stopping if a currency has no single IRR
  try:
    analytics = fund_analytics(cashflows)
  except IrrError as exc:
    print(f"\nAnalytics failed: {exc}", file=sys.stderr)
    return 1

  # The snapshot ID comes from the content hash, so a re-run gives the same trade references
  snapshot_id = content_hash(cashflows)[:8]
  trades = recommend_hedges(analytics, snapshot_id)

  # Print the report and write one CSV per table
  _print_analytics(analytics, snapshot_id)
  _print_trades(trades)

  out = args.output / code.lower()
  nav_points: list[NavPoint] = []
  for schedule in analytics.nav_schedules.values():
    nav_points.extend(schedule)
  _write_csv(out / "issues.csv", result.issues)
  _write_csv(out / "irr.csv", analytics.irrs)
  _write_csv(out / "nav.csv", nav_points)
  _write_csv(out / "hedge_trades.csv", trades)
  print(f"\nWrote issues.csv, irr.csv, nav.csv and hedge_trades.csv to {out}/")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
