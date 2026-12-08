import csv
import random

import pytest
from openpyxl import Workbook

from tests.conftest import make_deal
from vrm.ingest import FileRejected, content_hash, ingest, validate_rows
from vrm.models import Severity


def two_deals():
  return make_deal(1, currency="GBP") + make_deal(101, currency="EUR")


def test_clean_file_loads_everything():
  result = validate_rows(two_deals())
  assert len(result.cashflows) == 12
  assert result.issues == []


def test_transposed_currency_confirmed_by_fx_rate():
  rows = two_deals()
  rows[2]["Local Currency"] = "GPB"
  result = validate_rows(rows)
  assert len(result.cashflows) == 12
  assert [(i.row_id, i.code, i.severity) for i in result.issues] == [(3, "currency_transposed", Severity.WARNING)]


def test_model_errors_name_the_upload_column():
  rows = two_deals()
  rows[1]["ID"] = 0  # one field fails
  rows[0]["Cashflow Amount Local"] = 1_000_000  # an investment with positive amounts
  rows[0]["Cashflow Amount Base"] = 1_200_000
  with pytest.raises(FileRejected) as exc:  # 2 of 12 rows is over the 5% limit
    validate_rows(rows)
  fields = {(i.row_id, i.field) for i in exc.value.issues if i.code == "invalid_row"}
  assert fields == {(0, "ID"), (1, "row")}


def test_fx_rate_mismatch_rejects_the_row_and_its_deal():
  # 30 rows, so 1 rejected is under the 5% limit
  gbp = make_deal(1, currency="GBP", quarters=8)
  eur = make_deal(101, currency="EUR", quarters=8)
  usd = make_deal(201, currency="USD", fx=0.9, quarters=8)
  rows = gbp + eur + usd
  rows[2]["Cashflow Amount Base"] = rows[2]["Cashflow Amount Base"] * 2
  result = validate_rows(rows)
  assert result.rejected_deals == {"FUND-A-GBP"}
  assert {c.deal_code for c in result.cashflows} == {"FUND-A-EUR", "FUND-A-USD"}
  codes = {i.code for i in result.errors}
  assert codes == {"fx_rate_mismatch", "deal_rejected"}


def test_never_load_part_of_a_deal():
  rows = [r for i in range(4) for r in make_deal(1 + 10 * i, fund=f"Fund {i}")]
  rows[3]["Date"] = "not a date"
  result = validate_rows(rows)
  assert "FUND-0-GBP" in result.rejected_deals
  assert all(c.deal_code != "FUND-0-GBP" for c in result.cashflows)
  assert len(result.cashflows) == 18  # the three other deals are complete


def test_duplicate_ids_rejected():
  rows = [r for i in range(2) for r in make_deal(1 + 100 * i, fund=f"Fund {i}", quarters=20)]
  rows[1]["ID"] = rows[0]["ID"]
  result = validate_rows(rows)
  assert any(i.code == "duplicate_id" and i.row_id == rows[0]["ID"] for i in result.errors)
  assert "FUND-0-GBP" in result.rejected_deals


def test_too_many_rejected_rows_rejects_the_file():
  rows = two_deals()
  rows[0]["Date"] = "??"
  with pytest.raises(FileRejected, match="over the 5% limit"):
    validate_rows(rows)  # 1 of 12 rows is 8%


def test_missing_column_rejects_the_file():
  rows = [{k: v for k, v in r.items() if k != "Base Currency"} for r in two_deals()]
  with pytest.raises(FileRejected, match="Base Currency"):
    validate_rows(rows)


def test_fund_with_two_base_currencies_rejects_the_file():
  rows = make_deal(1, currency="GBP") + make_deal(101, currency="USD", base="CHF", fx=0.9)
  with pytest.raises(FileRejected, match="more than one base currency"):
    validate_rows(rows)


def test_optional_deal_id_splits_deals_in_one_currency():
  rows = make_deal(1) + make_deal(101, principal=2_000_000, coupon=60_000)
  for r in rows[:6]:
    r["Deal ID"] = "LOAN-1"
  for r in rows[6:]:
    r["Deal ID"] = "LOAN-2"
  result = validate_rows(rows)
  assert {c.deal_code for c in result.cashflows} == {"FUND-A-LOAN-1", "FUND-A-LOAN-2"}


def test_content_hash_ignores_row_order_and_ids():
  rows = two_deals()
  shuffled = [dict(r) for r in rows]
  random.Random(1).shuffle(shuffled)
  for i, r in enumerate(shuffled):
    r["ID"] = 500 + i
  assert content_hash(validate_rows(rows).cashflows) == content_hash(validate_rows(shuffled).cashflows)


def test_content_hash_changes_when_a_cashflow_changes():
  rows = two_deals()
  changed = [dict(r) for r in rows]
  changed[1]["Cashflow Amount Local"] += 1
  changed[1]["Cashflow Amount Base"] = round(changed[1]["Cashflow Amount Local"] * 1.2)
  assert content_hash(validate_rows(rows).cashflows) != content_hash(validate_rows(changed).cashflows)


def test_csv_and_xlsx_readers_agree(tmp_path):
  rows = two_deals()
  header = list(rows[0])

  csv_path = tmp_path / "upload.csv"
  with csv_path.open("w", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=header)
    writer.writeheader()
    writer.writerows(rows)

  xlsx_path = tmp_path / "upload.xlsx"
  wb = Workbook()
  ws = wb.active
  ws.append(header)
  for r in rows:
    ws.append([r[h] for h in header])
  ws.append([None] * len(header))  # trailing blank row is ignored
  wb.save(xlsx_path)

  from_csv, from_xlsx = ingest(csv_path), ingest(xlsx_path)
  assert from_csv.cashflows == from_xlsx.cashflows
  assert from_csv.issues == from_xlsx.issues == []


def test_unsupported_file_type(tmp_path):
  path = tmp_path / "upload.json"
  path.write_text("[]")
  with pytest.raises(FileRejected, match="unsupported"):
    ingest(path)
