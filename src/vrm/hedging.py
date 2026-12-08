"""FX hedge recommendations: 3-month rolling forwards at 100% of NAV.

This is step 5 of the pipeline in docs/part2-pipeline.md. For each currency other
than the fund's base currency, the fund sells that currency forward for its base
currency, so a fall in the currency doesn't reduce the fund's value in base terms.

* Roll dates are every 3 months from the first cashflow date, and each forward
  settles (its value date) on the next roll date, or on the final cashflow date if
  that comes first.
* Each forward is sized at the hedge ratio times NAV after that day's cashflow. On
  the first date NAV is 0 because it includes the investment going out, so hedging
  NAV as-is would hedge nothing (Part 2, "Where each piece of logic lives").
* Hedging reads the NAV schedule that analytics produced and never computes its own.
* The forward rate, and so the base amount received, come from the market when the
  trade is executed. A recommendation leaves them empty.
"""

from __future__ import annotations

import calendar
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

from vrm.analytics import FundAnalytics
from vrm.models import MINOR_UNITS, Currency, HedgeTrade, NavPoint, TradeAction

HEDGE_RATIO = Decimal("1.00")  # 100% of NAV
TENOR_MONTHS = 3


def add_months(d: date, months: int) -> date:
  """Add calendar months."""
  month_index = d.month - 1 + months
  year = d.year + month_index // 12
  month = month_index % 12 + 1
  last_day = calendar.monthrange(year, month)[1]

  # A month-end stays a month-end (30 Sep + 3 months = 31 Dec)
  if d.day == calendar.monthrange(d.year, d.month)[1]:
    return date(year, month, last_day)

  # Otherwise the same day (15 Nov + 3 months = 15 Feb), cut short only if that day
  # doesn't exist in the target month (29 Nov + 3 months = 28 Feb)
  return date(year, month, min(d.day, last_day))


def roll_dates(first: date, final: date, tenor_months: int = TENOR_MONTHS) -> Iterator[date]:
  """Trade dates from `first` until before `final`, every `tenor_months`."""
  # Counted from `first` each time rather than from the previous date, so a day cut
  # short by a short month (29 Nov + 3 months = 28 Feb) doesn't carry into later dates
  step = 0
  roll_date = first
  while roll_date < final:
    yield roll_date
    step += 1
    roll_date = add_months(first, step * tenor_months)


def decide_action(
  target: Decimal, live: Decimal, maturing: bool, min_trade: Decimal = Decimal(0)
) -> tuple[TradeAction | None, Decimal]:
  """The trade that moves the hedge from `live` (forwards still open) to `target`.

  `maturing` means a forward settles today, so a new one replacing it is a ROLL.
  """
  # Negative exposure would need a forward buying the currency, which isn't supported
  if target < 0:
    raise ValueError("a negative exposure would need a forward buying the currency, not supported")

  # Nothing to hedge, so close whatever is still open
  if target == 0:
    if live > 0:
      return TradeAction.CLOSE, live
    return None, Decimal(0)

  # No hedge open, so trade the whole target. 
  # It's a ROLL if it replaces a forward settling today, otherwise NEW.
  # Every quarter of a projected schedule lands here
  if live == 0:
    if target < min_trade:
      return None, Decimal(0)
    if maturing:
      return TradeAction.ROLL, target
    return TradeAction.NEW, target

  # A forward is still open, which happens when projections are
  # revised mid-forward, so trade only the gap unless it's too small
  gap = target - live
  if abs(gap) < min_trade or gap == 0:
    return None, Decimal(0)
  if gap > 0:
    return TradeAction.INCREASE, gap
  return TradeAction.DECREASE, -gap


def make_trade_ref(fund_code: str, currency: Currency, trade_date: date, snapshot_id: str) -> str:
  """Fund + currency + trade date + snapshot, e.g. FUND-I-GBP-20270331-S1a2b3c4d, so a re-run gives the same reference."""
  return f"{fund_code}-{currency.value}-{trade_date:%Y%m%d}-S{snapshot_id}"


def _currency_schedule(
  analytics: FundAnalytics,
  currency: Currency,
  schedule: list[NavPoint],
  snapshot_id: str,
  hedge_ratio: Decimal,
  tenor_months: int,
  min_trade: Decimal,
) -> list[HedgeTrade]:
  """The chain of forwards for one currency, one on each roll date."""
  # NAV point for each valuation date, to look up roll dates directly
  nav_on: dict[date, NavPoint] = {}
  for nav_point in schedule:
    nav_on[nav_point.valuation_date] = nav_point

  # The schedule is sorted, so these are the first and final cashflow dates
  first: date = schedule[0].valuation_date
  final: date = schedule[-1].valuation_date

  # A list rather than a generator, because the loop needs the next date for each value date
  dates: list[date] = list(roll_dates(first, final, tenor_months))

  # Smallest unit of the currency (0.01 for GBP, 1 for JPY), to round the target to
  decimal_places = MINOR_UNITS[currency]
  minor: Decimal = Decimal(1).scaleb(-decimal_places)

  trades: list[HedgeTrade] = []
  previous: HedgeTrade | None = None
  for i, trade_date in enumerate(dates):
    # Hedging never values anything itself, so analytics must have valued every roll date
    point = nav_on.get(trade_date)
    if point is None:
      raise ValueError(
        f"{analytics.fund_code} {currency.value}: no NAV on roll date {trade_date}. "
        "Analytics must value every roll date."
      )
    # Settles on the next roll date, or on the final cashflow date for the last forward
    if (i + 1) == len(dates):
      value_date = final
    else:
      value_date = dates[i + 1]

    exposure = point.exposure_after_cashflow # NAV after today's cashflow (NAV on the first date is 0)
    target = (hedge_ratio * exposure).quantize(minor) # amount to hedge, rounded to minor units
    maturing = (previous is not None and previous.value_date == trade_date) # previous forward settles today

    # Nothing to trade, which breaks the chain of rolls
    action, notional = decide_action(target, Decimal(0), maturing, min_trade)
    if action is None:
      previous = None
      continue

    # A ROLL points back to the forward it replaces
    rolled_from = None
    if action is TradeAction.ROLL and previous is not None:
      rolled_from = previous.trade_ref
    trade_ref = make_trade_ref(analytics.fund_code, currency, trade_date, snapshot_id)
    
    trade = HedgeTrade(
      trade_ref=trade_ref,
      fund_code=analytics.fund_code,
      sell_currency=currency,
      buy_currency=analytics.base_currency,
      trade_date=trade_date,
      value_date=value_date,
      action=action,
      rolled_from_trade_ref=rolled_from,
      nav_hedged=exposure,
      hedge_ratio=hedge_ratio,
      notional_sell=notional,
    )
    
    trades.append(trade)
    previous = trade
  return trades


def recommend_hedges(
  analytics: FundAnalytics,
  snapshot_id: str,
  hedge_ratio: Decimal = HEDGE_RATIO,
  tenor_months: int = TENOR_MONTHS,
  min_trade: Decimal = Decimal(0),
) -> list[HedgeTrade]:
  """The projected schedule of forwards for every non-base currency in the fund."""
  trades: list[HedgeTrade] = []
  for currency, schedule in analytics.nav_schedules.items():
    # The base currency has no FX exposure to hedge
    if currency == analytics.base_currency:
      continue
    trades.extend(
      _currency_schedule(analytics, currency, schedule, snapshot_id, hedge_ratio, tenor_months, min_trade)
    )
  return trades
