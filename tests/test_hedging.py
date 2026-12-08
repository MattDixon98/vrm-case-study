from datetime import date
from decimal import Decimal

import pytest

from tests.conftest import make_deal
from vrm.analytics import fund_analytics
from vrm.hedging import add_months, decide_action, make_trade_ref, recommend_hedges, roll_dates
from vrm.ingest import validate_rows
from vrm.models import Currency, TradeAction


@pytest.mark.parametrize(
  "start, months, expected",
  [
    (date(2025, 9, 30), 3, date(2025, 12, 31)),  # month-end stays month-end
    (date(2025, 12, 31), 3, date(2026, 3, 31)),
    (date(2025, 11, 30), 3, date(2026, 2, 28)),
    (date(2027, 11, 30), 3, date(2028, 2, 29)),  # leap year
    (date(2025, 1, 15), 3, date(2025, 4, 15)),
    (date(2025, 11, 29), 3, date(2026, 2, 28)),  # clipped
    (date(2025, 10, 31), 12, date(2026, 10, 31)),
  ],
)
def test_add_months(start, months, expected):
  assert add_months(start, months) == expected


def test_roll_dates_dont_drift():
  dates = list(roll_dates(date(2025, 11, 29), date(2026, 12, 31)))
  assert dates == [
    date(2025, 11, 29),
    date(2026, 2, 28),
    date(2026, 5, 29),
    date(2026, 8, 29),
    date(2026, 11, 29),
  ]


class TestDecideAction:
  D = Decimal

  def test_first_hedge(self):
    assert decide_action(self.D(100), self.D(0), maturing=False) == (TradeAction.NEW, 100)

  def test_roll(self):
    assert decide_action(self.D(100), self.D(0), maturing=True) == (TradeAction.ROLL, 100)

  def test_top_up_and_reduce(self):
    assert decide_action(self.D(120), self.D(100), maturing=False) == (TradeAction.INCREASE, 20)
    assert decide_action(self.D(80), self.D(100), maturing=False) == (TradeAction.DECREASE, 20)

  def test_close_when_exposure_gone(self):
    assert decide_action(self.D(0), self.D(100), maturing=False) == (TradeAction.CLOSE, 100)
    assert decide_action(self.D(0), self.D(0), maturing=True) == (None, 0)

  def test_below_minimum_trade_size_does_nothing(self):
    assert decide_action(self.D(101), self.D(100), False, min_trade=self.D(5)) == (None, 0)
    assert decide_action(self.D(3), self.D(0), False, min_trade=self.D(5)) == (None, 0)

  def test_negative_exposure_not_supported(self):
    with pytest.raises(ValueError):
      decide_action(self.D(-1), self.D(0), False)


class TestRecommendHedges:
  def setup_method(self):
    gbp = make_deal(1, currency="GBP", fx=1.2, quarters=4)
    eur = make_deal(101, currency="EUR")
    usd = make_deal(201, currency="USD", fx=0.9, quarters=4)
    rows = gbp + eur + usd
    self.analytics = fund_analytics(validate_rows(rows).cashflows)
    self.trades = recommend_hedges(self.analytics, snapshot_id="abc")

  def test_one_forward_per_quarter_per_non_base_currency(self):
    assert {t.sell_currency for t in self.trades} == {Currency.GBP, Currency.USD}
    assert all(t.buy_currency is Currency.EUR for t in self.trades)
    assert len(self.trades) == 2 * 4  # 4 quarters, no trade on the final date

  def test_sized_at_nav_after_the_days_cashflow(self):
    nav = {(p.currency, p.valuation_date): p for s in self.analytics.nav_schedules.values() for p in s}
    for t in self.trades:
      point = nav[(t.sell_currency, t.trade_date)]
      assert t.nav_hedged == point.nav_local - point.cashflow_local
      assert t.notional_sell == t.nav_hedged.quantize(Decimal("0.01"))
    first = self.trades[0]
    assert first.notional_sell == Decimal(1_000_000)  # not NAV(0) = 0

  def test_new_then_chained_rolls(self):
    gbp = [t for t in self.trades if t.sell_currency is Currency.GBP]
    assert [t.action for t in gbp] == [TradeAction.NEW] + [TradeAction.ROLL] * 3
    for prev, cur in zip(gbp, gbp[1:]):
      assert cur.rolled_from_trade_ref == prev.trade_ref
      assert cur.trade_date == prev.value_date
    assert gbp[-1].value_date == date(2026, 3, 31)  # the final cashflow date

  def test_recommendations_leave_market_fields_empty(self):
    for t in self.trades:
      assert t.status == "recommended"
      assert t.forward_rate is None
      assert t.notional_buy is None

  def test_trade_refs_are_stable(self):
    again = recommend_hedges(self.analytics, snapshot_id="abc")
    assert [t.trade_ref for t in again] == [t.trade_ref for t in self.trades]
    assert len({t.trade_ref for t in self.trades}) == len(self.trades)
    assert make_trade_ref("FUND-I", Currency.GBP, date(2027, 3, 31), "42") == "FUND-I-GBP-20270331-S42"

  def test_hedge_ratio(self):
    half = recommend_hedges(self.analytics, "abc", hedge_ratio=Decimal("0.5"))
    assert half[0].notional_sell == Decimal(500_000)

  def test_missing_nav_on_roll_date_is_an_error(self):
    """Hedging uses the NAV analytics stored. It never values a date itself."""
    with pytest.raises(ValueError, match="no NAV on roll date"):
      recommend_hedges(self.analytics, "abc", tenor_months=2)
