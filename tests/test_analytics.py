from datetime import date
from decimal import Decimal

import pytest

from tests.conftest import make_deal
from vrm.analytics import IrrError, fund_analytics, nav_schedule, present_value, xirr
from vrm.ingest import validate_rows
from vrm.models import Currency, IrrScope

D0, D1, D2 = date(2025, 1, 1), date(2026, 1, 1), date(2027, 1, 1)  # both years are 365 days


class TestXirr:
  def test_one_year_ten_percent(self):
    assert xirr([(D0, -100), (D1, 110)]) == pytest.approx(0.10, abs=1e-12)

  def test_two_years_compounded(self):
    assert xirr([(D0, -100), (D2, 121)]) == pytest.approx(0.10, abs=1e-12)

  def test_coupon_bond_at_par(self):
    # 10 coupon each year and 100 back: earns exactly 10% a year
    assert xirr([(D0, -100), (D1, 10), (D2, 110)]) == pytest.approx(0.10, abs=1e-12)

  def test_loss_and_zero_return(self):
    assert xirr([(D0, -100), (D1, 90)]) == pytest.approx(-0.10, abs=1e-12)
    assert xirr([(D0, -100), (D1, 100)]) == pytest.approx(0.0, abs=1e-12)

  def test_very_high_return_widens_the_search(self):
    assert xirr([(D0, -100), (D1, 1000)]) == pytest.approx(9.0, abs=1e-9)

  def test_borrowing_shape_also_works(self):
    assert xirr([(D0, 100), (D1, -110)]) == pytest.approx(0.10, abs=1e-12)

  def test_same_day_flows_are_netted_and_order_doesnt_matter(self):
    flows = [(D1, 60), (D0, -100), (D1, 50)]
    assert xirr(flows) == pytest.approx(0.10, abs=1e-12)

  def test_scaling_doesnt_change_irr(self):
    flows = [(D0, -100), (date(2025, 7, 1), 5), (D1, 104)]
    assert xirr(flows) == pytest.approx(xirr([(d, a * 1.4) for d, a in flows]), abs=1e-12)

  @pytest.mark.parametrize(
    "flows",
    [
      [(D0, -100)],
      [(D0, 100), (D1, 10)],  # never negative
      [(D0, -100), (D1, 230), (D2, -132)],  # two sign changes: 10% and 20% both fit
    ],
  )
  def test_no_single_irr(self, flows):
    with pytest.raises(IrrError):
      xirr(flows)


class TestNav:
  FLOWS = [(D0, -100.0), (D1, 10.0), (D2, 110.0)]

  def test_nav_by_hand(self):
    schedule = nav_schedule("F", Currency.GBP, self.FLOWS, 0.10)
    assert [p.nav_local for p in schedule] == [Decimal("0.0000"), Decimal("110.0000"), Decimal("110.0000")]
    # NAV on D1 = 10 today + 110 / 1.1 next year
    assert [p.cashflow_local for p in schedule] == [Decimal("-100.0000"), Decimal("10.0000"), Decimal("110.0000")]
    assert schedule[1].exposure_after_cashflow == Decimal(100)

  def test_nav_between_cashflow_dates(self):
    mid = date(2025, 7, 2)  # 182 days after D0
    (point,) = nav_schedule("F", Currency.GBP, self.FLOWS, 0.10, dates=[mid])
    expected = present_value(self.FLOWS, 0.10, mid)
    assert float(point.nav_local) == pytest.approx(expected, abs=1e-4)
    assert point.cashflow_local == 0

  def test_nav_base_uses_projection_rate(self):
    schedule = nav_schedule("F", Currency.GBP, self.FLOWS, 0.10, projection_rate=Decimal("1.2"))
    assert schedule[-1].nav_base == Decimal("132.0000")

  def test_scaling_the_cashflows_scales_nav(self):
    flows = [(D0, -100.0), (date(2025, 7, 1), 5.0), (D1, 104.0)]
    scaled = [(d, a * 3) for d, a in flows]
    original = nav_schedule("F", Currency.GBP, flows, xirr(flows))
    tripled = nav_schedule("F", Currency.GBP, scaled, xirr(scaled))
    for a, b in zip(original, tripled, strict=True):
      assert b.nav_local == pytest.approx(a.nav_local * 3, abs=Decimal("0.0001"))

  def test_no_negative_zero(self):
    schedule = nav_schedule("F", Currency.GBP, self.FLOWS, xirr(self.FLOWS))
    assert str(schedule[0].nav_local) == "0.0000"


class TestFundAnalytics:
  def setup_method(self):
    gbp = make_deal(1, currency="GBP", fx=1.2)
    eur = make_deal(101, currency="EUR", principal=2_000_000, coupon=30_000)
    rows = gbp + eur
    self.cashflows = validate_rows(rows).cashflows
    self.result = fund_analytics(self.cashflows)

  def test_irrs_per_currency_and_fund(self):
    r = self.result
    assert set(r.currency_irrs) == {Currency.GBP, Currency.EUR}
    assert r.fund_irr.scope is IrrScope.FUND and r.fund_irr.currency is Currency.EUR
    # Fund IRR is a blend, so it lies between the currency IRRs
    low, high = sorted(i.irr for i in r.currency_irrs.values())
    assert low < r.fund_irr.irr < high

  def test_nav_sanity_checks_from_the_brief(self):
    for currency, schedule in self.result.nav_schedules.items():
      assert abs(schedule[0].nav_local) < Decimal("0.01"), currency  # NAV(0) = 0
      final_cashflow = schedule[-1].cashflow_local
      assert schedule[-1].nav_local == final_cashflow  # NAV at the end = exit value
      dates = [p.valuation_date for p in schedule]
      assert dates == sorted({c.cashflow_date for c in self.cashflows if c.local_currency == currency})

  def test_rejects_mixed_funds(self):
    other = validate_rows(make_deal(1, fund="Fund B")).cashflows
    with pytest.raises(ValueError, match="one fund"):
      fund_analytics(self.cashflows + other)
