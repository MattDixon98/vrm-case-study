"""Command line: python -m vrm [FILE] [--fund "Fund I"] [--output output/]

Validates the whole upload, then computes IRR, NAV and hedge recommendations for
one fund (Fund I by default, as the brief asks) and writes each table as a CSV
file to the output folder.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import pandas as pd
from pydantic import BaseModel

from vrm.analytics import IrrError, fund_analytics
from vrm.hedging import recommend_hedges
from vrm.ingest import FileRejected, content_hash, ingest
from vrm.models import fund_code

DEFAULT_FILE = Path("data/CST_Case_Study_data_1_1.xlsx")


def _write_csv(path: Path, rows: Sequence[BaseModel]) -> None:
  # JSON mode writes Decimals as exact strings rather than rounding them through floats
  records = [row.model_dump(mode="json") for row in rows]
  frame = pd.DataFrame(records)
  frame.to_csv(path, index=False)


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
    for issue in exc.issues:
      print(f"  {issue.field}: {issue.message}", file=sys.stderr)
    return 2

  # Fund not in the file, or none of its deals loaded
  code = fund_code(args.fund)
  cashflows = result.for_fund(code)
  if not cashflows:
    available = ", ".join(result.fund_codes())
    print(f"No loaded cashflows for {args.fund!r}. Funds available: {available}", file=sys.stderr)
    return 1

  # Analytics for the chosen fund, stopping if a currency has no single IRR
  try:
    analytics = fund_analytics(cashflows)
  except IrrError as exc:
    print(f"Analytics failed: {exc}", file=sys.stderr)
    return 1

  # The snapshot ID comes from the content hash, so a re-run gives the same trade references
  snapshot_id = content_hash(cashflows)[:8]
  trades = recommend_hedges(analytics, snapshot_id)

  # One CSV per table
  out = args.output / code.lower()
  out.mkdir(parents=True, exist_ok=True)
  nav_points = [point for schedule in analytics.nav_schedules.values() for point in schedule]
  _write_csv(out / "issues.csv", result.issues)
  _write_csv(out / "irr.csv", analytics.irrs)
  _write_csv(out / "nav.csv", nav_points)
  _write_csv(out / "hedge_trades.csv", trades)

  print(f"{args.file}: {len(result.cashflows)} of {result.rows_read} rows loaded, {len(result.issues)} issues")
  print(f"Wrote issues.csv, irr.csv, nav.csv and hedge_trades.csv to {out}/")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
