from datetime import date, datetime
from decimal import Decimal

import pytest

from vrm.cleaning import (
  CleaningError,
  clean_amount,
  clean_cashflow_type,
  clean_currency,
  clean_date,
  clean_row_id,
  clean_text,
)
from vrm.models import CashflowType, Currency


class TestDates:
  @pytest.mark.parametrize("raw", ["30/09/2025 00:00", "30/09/2025"])
  def test_contract_format_needs_no_repair(self, raw):
    assert clean_date(raw).value == date(2025, 9, 30)
    assert clean_date(raw).repair is None

  @pytest.mark.parametrize(
    "raw",
    [
      " 30/09/2030  00:00:00",  # row 21 in the sample
      "30/09/2027  00:00:00`",  # row 51 in the sample
      "30/09/2027 00:00:00",
      "'30/09/2027",
      "30/9/2027",
      "2027-09-30",
    ],
  )
  def test_repairable_formats(self, raw):
    result = clean_date(raw)
    assert result.value.month == 9 and result.value.day == 30
    assert result.repair is not None

  def test_excel_date_cells(self):
    assert clean_date(datetime(2025, 9, 30)).value == date(2025, 9, 30)
    assert clean_date(date(2025, 9, 30)).value == date(2025, 9, 30)

  @pytest.mark.parametrize(
    "raw",
    [
      "",
      None,
      "31/02/2025",
      "2025/09/30",
      "Sept 30 2025",
      "30/09/2025 14:00",
      "13/13/2025",
      datetime(2025, 9, 30, 12, 0),
    ],
  )
  def test_rejected(self, raw):
    with pytest.raises(CleaningError):
      clean_date(raw)

  def test_day_first_not_month_first(self):
    assert clean_date("01/02/2026").value == date(2026, 2, 1)


class TestCurrencies:
  def test_valid(self):
    assert clean_currency("GBP").value is Currency.GBP
    assert clean_currency("GBP").repair is None

  @pytest.mark.parametrize("raw", ["gbp", " GBP "])
  def test_tidied(self, raw):
    result = clean_currency(raw)
    assert result.value is Currency.GBP and result.repair

  def test_transposed_letters_repaired_with_its_own_code(self):
    result = clean_currency("GPB")  # row 17 in the sample
    assert result.value is Currency.GBP
    assert result.code == "currency_transposed"

  @pytest.mark.parametrize("raw", ["XYZ", "GB", "POUND", "", None, "BTC"])
  def test_unknown_rejected(self, raw):
    with pytest.raises(CleaningError):
      clean_currency(raw)


class TestAmounts:
  @pytest.mark.parametrize(
    "raw, expected",
    [
      (-100000000, Decimal(-100000000)),
      (2864345.0, Decimal("2864345.0")),
      (0.1, Decimal("0.1")),
      ("3000000", Decimal(3000000)),
      ("-114573786", Decimal(-114573786)),
    ],
  )
  def test_numbers(self, raw, expected):
    result = clean_amount(raw)
    assert result.value == expected and result.repair is None

  @pytest.mark.parametrize(
    "raw, expected",
    [
      ("3,000,000", Decimal(3000000)),
      ("-114,573,786", Decimal(-114573786)),
      (" 1,234.50 ", Decimal("1234.50")),
    ],
  )
  def test_thousands_separators_repaired(self, raw, expected):
    result = clean_amount(raw)
    assert result.value == expected and result.repair

  @pytest.mark.parametrize("raw", ["", None, "abc", "1.2.3", "3,000,000 GBP", float("nan"), True, "--5"])
  def test_rejected(self, raw):
    with pytest.raises(CleaningError):
      clean_amount(raw)


class TestOtherFields:
  def test_row_id(self):
    assert clean_row_id(17).value == 17
    assert clean_row_id("17").value == 17
    assert clean_row_id(17.0).value == 17
    for bad in ("17a", None, 1.5, True):
      with pytest.raises(CleaningError):
        clean_row_id(bad)

  def test_cashflow_type(self):
    assert clean_cashflow_type("Interest").value is CashflowType.INTEREST
    assert clean_cashflow_type("principal repayment").repair
    with pytest.raises(CleaningError):
      clean_cashflow_type("Dividend")

  def test_text_whitespace(self):
    assert clean_text("Fund  I ").value == "Fund I"
    assert clean_text("Fund I").repair is None
