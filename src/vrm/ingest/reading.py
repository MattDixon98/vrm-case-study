"""Read a .csv or .xlsx upload into one dict per row, with every cell left as it came."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from vrm.cleaning import is_blank
from vrm.ingest.results import FileRejected


def _rows_from_table(rows: list[list[Any]]) -> list[dict[str, Any]]:
  """Turn a table into one dict per row, keyed by the header row's column names."""
  # Empty file
  if not rows:
    raise FileRejected("file is empty")

  # Every other row becomes a dict, skipping blank lines such as those at the end of a sheet
  header: list[str] = []
  for cell in rows[0]:
    if cell is None:
      header.append("")
    else:
      header.append(str(cell).strip())

  out: list[dict[str, Any]] = []
  for values in rows[1:]:
    if all(is_blank(v) for v in values):
      continue
    out.append(dict(zip(header, values)))

  return out


def _read_csv(path: Path) -> list[dict[str, Any]]:
  with path.open(newline="", encoding="utf-8-sig") as f:
    reader = csv.reader(f)
    rows = list(reader)
  return _rows_from_table(rows)


def _read_xlsx(path: Path) -> list[dict[str, Any]]:
  # heavy import, only needed for Excel
  from openpyxl import load_workbook

  wb = load_workbook(path, read_only=True, data_only=True)
  try:
    rows = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
  finally:
    wb.close()
  return _rows_from_table(rows)


def read_rows(path: str | Path) -> list[dict[str, Any]]:
  """Read a .csv or .xlsx upload into one dict per row, keyed by column name."""
  path = Path(path)
  suffix = path.suffix.lower()

  # CSV
  if suffix == ".csv":
    return _read_csv(path)

  # Excel
  if suffix in (".xlsx", ".xlsm"):
    return _read_xlsx(path)

  # Any other file type
  raise FileRejected(f"unsupported file type {suffix!r}: send .csv or .xlsx")
