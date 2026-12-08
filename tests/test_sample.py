"""End to end on the sample file from the brief."""

import csv
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from tests.conftest import SAMPLE_XLSX
from vrm.__main__ import main
from vrm.analytics import fund_analytics
from vrm.hedging import recommend_hedges
from vrm.ingest import content_hash, ingest
from vrm.models import Currency, Severity, TradeAction

# Fund I, method v1 (actual/365), to 4 decimal places of a percent
EXPECTED_IRRS = {
  Currency.GBP: Decimal("0.099507"),
  Currency.EUR: Decimal("0.078870"),
  Currency.USD: Decimal("0.120515"),
}
EXPECTED_FUND_IRR = Decimal("0.100476")


@pytest.fixture(scope="module")
def result():
  return ingest(SAMPLE_XLSX)


@pytest.fixture(scope="module")
def fund_i(result):
  return fund_analytics(result.for_fund("FUND-I"))


def test_every_row_loads_with_three_repairs(result):
  """Part 2 says 123 of 126 rows meet the contract and the other 3 are repaired."""
  assert result.rows_read == 126
  assert len(result.cashflows) == 126
  assert result.errors == []
  assert {(i.row_id, i.field, i.code) for i in result.warnings} == {
    (17, "Local Currency", "currency_transposed"),  # GPB
    (21, "Date", "repaired"),  # ' 30/09/2030  00:00:00'
    (51, "Date", "repaired"),  # '30/09/2027  00:00:00`'
  }
  assert all(i.severity is Severity.WARNING for i in result.issues)


def test_repaired_row_17_joins_the_gbp_deal(result):
  row = next(c for c in result.cashflows if c.id == 17)
  assert row.local_currency is Currency.GBP
  assert row.deal_code == "FUND-I-GBP"


def test_deals(result):
  deals = {c.deal_code for c in result.cashflows}
  assert deals == {f"FUND-{f}-{c}" for f in ("I", "II") for c in ("GBP", "EUR", "USD")}
  assert all(sum(1 for c in result.cashflows if c.deal_code == d) == 21 for d in deals)


def test_fund_i_irrs(fund_i):
  for currency, expected in EXPECTED_IRRS.items():
    assert fund_i.currency_irrs[currency].irr.quantize(Decimal("0.000001")) == expected, currency
  assert fund_i.fund_irr.irr.quantize(Decimal("0.000001")) == EXPECTED_FUND_IRR
  assert fund_i.fund_irr.currency is Currency.EUR


def test_fund_i_nav_schedule(fund_i):
  exits = {Currency.GBP: 100_000_000, Currency.EUR: 150_000_000, Currency.USD: 200_000_000}
  for currency, schedule in fund_i.nav_schedules.items():
    assert len(schedule) == 21  # one per cashflow date
    assert schedule[0].nav_local == 0  # NAV(0) = 0
    assert schedule[-1].nav_local == exits[currency]  # NAV(final) = exit value
    assert all(p.nav_local > 0 for p in schedule[1:])
  # base-currency NAV at the end matches the client's own base amount for the principal
  assert fund_i.nav_schedules[Currency.GBP][-1].nav_base == Decimal("114573786")


def test_fund_i_hedges(result, fund_i):
  trades = recommend_hedges(fund_i, content_hash(result.for_fund("FUND-I"))[:8])
  assert len(trades) == 40  # 20 quarters x GBP and USD; EUR is the base currency
  assert {t.sell_currency for t in trades} == {Currency.GBP, Currency.USD}
  gbp = [t for t in trades if t.sell_currency is Currency.GBP]
  assert gbp[0].action is TradeAction.NEW and gbp[0].notional_sell == Decimal(100_000_000)
  assert gbp[-1].value_date.isoformat() == "2030-09-30"


def test_fund_ii_is_fund_i_scaled_by_1_4(result, fund_i):
    fund_ii = fund_analytics(result.for_fund("FUND-II"))
    for currency in EXPECTED_IRRS:
        assert fund_ii.currency_irrs[currency].irr == fund_i.currency_irrs[currency].irr
        for a, b in zip(fund_i.nav_schedules[currency], fund_ii.nav_schedules[currency]):
            assert abs(b.nav_local - a.nav_local * Decimal("1.4")) < Decimal("0.01")
    # base amounts are rounded to whole euros, so the fund IRR differs in the 8th decimal
    assert abs(fund_ii.fund_irr.irr - fund_i.fund_irr.irr) < Decimal("1e-7")


def test_csv_export_of_the_sample_gives_the_same_cashflows(tmp_path, result):
    """A CSV saved from Excel carries the '#,##0' formatting as text, e.g. '-114,573,786'."""
    def as_excel_shows_it(cell):
        is_formatted_number = cell.number_format == "#,##0" and isinstance(cell.value, int)
        if is_formatted_number:
            return f"{cell.value:,}"
        return cell.value

    ws = load_workbook(SAMPLE_XLSX).active
    path = tmp_path / "sample.csv"
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        for row in ws.iter_rows():
            writer.writerow([as_excel_shows_it(c) for c in row])
    from_csv = ingest(path)
    assert from_csv.cashflows == result.cashflows
    assert content_hash(from_csv.cashflows) == content_hash(result.cashflows)
    separators = [i for i in from_csv.warnings if i.message == "thousands separators removed"]
    # 124 local amounts (rows 27 and 51 are 'General', so no separators) + 126 base amounts
    assert len(separators) == 124 + 126


def test_cli(tmp_path):
    assert main([str(SAMPLE_XLSX), "--output", str(tmp_path)]) == 0
    files = {p.name for p in (tmp_path / "fund-i").iterdir()}
    assert files == {"issues.csv", "irr.csv", "nav.csv", "hedge_trades.csv"}
    with (tmp_path / "fund-i" / "irr.csv").open() as f:
        irrs = {(r["scope"], r["currency"]): Decimal(r["irr"]) for r in csv.DictReader(f)}
    assert irrs[("CURRENCY", "GBP")].quantize(Decimal("0.000001")) == EXPECTED_IRRS[Currency.GBP]
    assert irrs[("FUND", "EUR")].quantize(Decimal("0.000001")) == EXPECTED_FUND_IRR
    with (tmp_path / "fund-i" / "hedge_trades.csv").open() as f:
        assert len(list(csv.DictReader(f))) == 40


def test_cli_other_fund_and_unknown_fund(tmp_path, capsys):
    assert main([str(SAMPLE_XLSX), "--fund", "Fund II", "--output", str(tmp_path)]) == 0
    assert (tmp_path / "fund-ii" / "nav.csv").exists()
    assert main([str(SAMPLE_XLSX), "--fund", "Fund III", "--output", str(tmp_path)]) == 1
