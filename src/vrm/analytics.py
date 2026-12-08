"""IRR and NAV schedule per fund (method v1).

Method v1, as recorded in `method_version` (Part 1):

* Day count is actual/365: a cashflow d days after the start is t = d / 365 years away.
* The IRR is the annual effective rate r at which the discounted cashflows sum to zero,
  sum(amount / (1 + r) ** t) = 0, also known as XIRR.
* NAV(t) is the present value at t of every cashflow on or after t, discounted at the
  currency's IRR. It includes that day's cashflow, so NAV on the first date is 0 (that
  is what the IRR means) and NAV on the last date is the final (exit) cashflow.

Amounts come in and go out as Decimal. The maths in between uses float, because the
fractional powers don't suit Decimal and the IRR is an estimate to 10 places anyway.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from vrm.models import (
  AMOUNT_PLACES,
  RATE_PLACES,
  CashflowRecord,
  Currency,
  IrrResult,
  IrrScope,
  NavPoint,
)

METHOD_VERSION = "v1"
DAYS_PER_YEAR = 365

Flow = tuple[date, float]


class IrrError(ValueError):
  """The cashflows have no single IRR."""


# --- Core maths ------------------------------------------------------------------


def year_fraction(start: date, end: date) -> float:
  return (end - start).days / DAYS_PER_YEAR


def net_by_date(flows: Iterable[Flow]) -> list[Flow]:
  """Add up cashflows that fall on the same date, and sort by date."""
  totals: dict[date, float] = defaultdict(float)
  for flow_date, amount in flows:
    totals[flow_date] += amount
  return sorted(totals.items())


def present_value(flows: Sequence[Flow], rate: float, on_date: date) -> float:
  """Value on `on_date` of every flow dated on or after it, discounted at `rate`."""
  total = 0.0
  for flow_date, amount in flows:
    if flow_date >= on_date:
      total += amount / (1 + rate) ** year_fraction(on_date, flow_date)
  return total


def xirr(flows: Iterable[Flow], tolerance: float = 1e-13, max_iterations: int = 300) -> float:
  """Find the rate at which the flows' present value is zero, by bisection."""
  # Drop dates where the cashflows cancel out
  netted: list[Flow] = []
  for flow_date, amount in net_by_date(flows):
    if amount != 0:
      netted.append((flow_date, amount))

  # Fewer than two dates, so there's nothing to solve
  if len(netted) < 2:
    raise IrrError("need at least two dated cashflows")

  # The flows must change sign exactly once (money out then money back, or the reverse).
  # Otherwise there may be no IRR or several, and choosing one would be a guess
  changes = 0
  for i in range(len(netted) - 1):
    previous = netted[i][1]
    current = netted[i + 1][1]
    if (previous > 0) != (current > 0):
      changes += 1
  if changes != 1:
    raise IrrError(f"cashflows change sign {changes} times, so there is no single IRR")

  start = netted[0][0]

  def pv(rate: float) -> float:
    return present_value(netted, rate, start)

  def is_bracketed(lo: float, hi: float) -> bool:
    """Check whether lo and hi sit either side of the IRR."""
    return (pv(lo) > 0) != (pv(hi) > 0)

  # Widen the range until the IRR is inside it
  lo, hi = -0.99, 1.0
  while not is_bracketed(lo, hi):
    hi *= 2
    if hi > 1e6:
      raise IrrError("no IRR below 100,000,000%")

  # Halve the range each step, keeping the half the IRR is in. A present value above zero
  # means the rate is too low and below zero too high. About 50 steps give 13 decimal
  # places, and unlike Newton's method it can't fail to converge
  lo_positive = pv(lo) > 0
  for _ in range(max_iterations):
    mid = (lo + hi) / 2
    is_precise = hi - lo < tolerance
    is_float_limit = mid in (lo, hi)  # no float left between lo and hi
    
    if is_precise or is_float_limit:
      break
    
    mid_positive = pv(mid) > 0
    if mid_positive == lo_positive:
      lo = mid
    else:
      hi = mid
  
  return (lo + hi) / 2


# --- Rounding --------------------------------------------------------------------


def _clean_zero(value: Decimal) -> Decimal:
  """Turn a negative zero into zero, so output never shows '-0.0000'."""
  if value == 0:
    return abs(value)
  return value


def to_amount(x: float) -> Decimal:
  """Float -> decimal(20,4)."""
  return _clean_zero(Decimal(f"{x:.4f}"))


def to_rate(x: float) -> Decimal:
  """Float -> decimal(12,10)."""
  rate = Decimal(f"{x:.10f}").quantize(RATE_PLACES)
  return _clean_zero(rate)


# --- Fund analytics --------------------------------------------------------------


@dataclass(frozen=True)
class FundAnalytics:
  fund_code: str
  base_currency: Currency
  currency_irrs: dict[Currency, IrrResult]
  fund_irr: IrrResult
  nav_schedules: dict[Currency, list[NavPoint]]

  @property
  def irrs(self) -> list[IrrResult]:
    return [*self.currency_irrs.values(), self.fund_irr]


def _projection_rate(rows: Sequence[CashflowRecord]) -> Decimal:
  """The client's projected FX rate for a currency, base per unit of local."""
  # Taken from the row with the largest local cashflow, because the client rounds base 
  # amounts to whole units, which distorts exchange rates. Less impact on larger cashflow
  largest = max(rows, key=lambda r: abs(r.amount_local))
  return largest.implied_fx_rate


def nav_schedule(
  fund: str,
  currency: Currency,
  flows: Sequence[Flow],
  rate: float,
  projection_rate: Decimal = Decimal(1),
  dates: Iterable[date] | None = None,
) -> list[NavPoint]:
  """NAV on each valuation date (by default, each cashflow date) at the given IRR."""
  netted = net_by_date(flows)
  cash_on = dict(netted)
  if dates is None:
    valuation_dates = sorted(cash_on)
  else:
    valuation_dates = sorted(set(dates))
  irr_used = to_rate(rate)
  schedule: list[NavPoint] = []
  for valuation_date in valuation_dates:
    nav = to_amount(present_value(netted, rate, valuation_date))
    # Base-currency NAV at the client's projected FX rate is for reporting only, since hedging uses the local NAV
    nav_base = (nav * projection_rate).quantize(AMOUNT_PLACES)
    cashflow = to_amount(cash_on.get(valuation_date, 0.0))
    
    schedule.append(
      NavPoint(
        fund_code=fund,
        currency=currency,
        valuation_date=valuation_date,
        cashflow_local=cashflow,
        nav_local=nav,
        nav_base=_clean_zero(nav_base),
        irr_used=irr_used,
        method_version=METHOD_VERSION,
      )
    )
  return schedule


def fund_analytics(cashflows: Sequence[CashflowRecord]) -> FundAnalytics:
  """IRR per currency, the fund IRR in base currency, and a NAV schedule per currency."""
  # Must be the cashflows of exactly one fund
  funds = {c.fund_code for c in cashflows}
  if len(funds) != 1:
    raise ValueError(f"expected the cashflows of one fund, got {sorted(funds) or 'none'}")
  fund = funds.pop()
  base = cashflows[0].base_currency

  by_currency: dict[Currency, list[CashflowRecord]] = defaultdict(list)
  for cashflow in cashflows:
    by_currency[cashflow.local_currency].append(cashflow)

  # IRR and NAV schedule per currency, from the local amounts
  currency_irrs: dict[Currency, IrrResult] = {}
  nav_schedules: dict[Currency, list[NavPoint]] = {}
  for currency in sorted(by_currency):
    flows: list[Flow] = []
    for row in by_currency[currency]:
      flows.append((row.cashflow_date, float(row.amount_local)))

    try:
      rate = xirr(flows)
    except IrrError as exc:
      raise IrrError(f"{fund} {currency.value}: {exc}") from None
    
    currency_irrs[currency] = IrrResult(
      fund_code=fund,
      currency=currency,
      scope=IrrScope.CURRENCY,
      irr=to_rate(rate),
      method_version=METHOD_VERSION,
    )
    
    nav_schedules[currency] = nav_schedule(
      fund, currency, flows, rate, projection_rate=_projection_rate(by_currency[currency])
    )

  # Fund IRR from the base amounts of every currency together
  base_flows: list[Flow] = []
  for cashflow in cashflows:
    base_flows.append((cashflow.cashflow_date, float(cashflow.amount_base)))
  
  try:
    fund_rate = xirr(base_flows)
  except IrrError as exc:
    raise IrrError(f"{fund} (fund level): {exc}") from None
  
  fund_irr = IrrResult(
    fund_code=fund,
    currency=base,
    scope=IrrScope.FUND,
    irr=to_rate(fund_rate),
    method_version=METHOD_VERSION,
  )
  
  return FundAnalytics(fund, base, currency_irrs, fund_irr, nav_schedules)
