"""Pydantic models for the cashflow upload contract and the analytics outputs.

The input models follow docs/cashflow-upload-v1.json. The output models
mirror the `irr`, `nav` and `fx_hedge_trade` tables in docs/part1-schema.md,
using natural keys (fund code, currency code, dates) in place of the
warehouse's surrogate keys.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "v1"

# decimal(20,4) in the warehouse
AMOUNT_PLACES = Decimal("0.0001")
# decimal(12,10) in the warehouse
RATE_PLACES = Decimal("0.0000000001")


class Currency(StrEnum):
  """Currencies the platform supports (the `currency` enum in the contract)."""

  EUR = "EUR"
  GBP = "GBP"
  USD = "USD"
  CHF = "CHF"
  JPY = "JPY"
  CAD = "CAD"
  AUD = "AUD"
  SEK = "SEK"
  NOK = "NOK"
  DKK = "DKK"


# Decimal places per currency (dim_currency.minor_units), used to round trade notionals.
MINOR_UNITS: dict[Currency, int] = {c: 2 for c in Currency} | {Currency.JPY: 0}


class CashflowType(StrEnum):
  INVESTMENT = "Investment"
  INTEREST = "Interest"
  PRINCIPAL_REPAYMENT = "Principal Repayment"

  @property
  def is_outflow(self) -> bool:
    return self is CashflowType.INVESTMENT


def _to_amount(value: Decimal) -> Decimal:
  return value.quantize(AMOUNT_PLACES)


Amount = Annotated[Decimal, AfterValidator(_to_amount)]


def fund_code(fund_name: str) -> str:
  """'Fund I' -> 'FUND-I'. The sample has no fund codes, so they are derived from the name."""
  return "-".join(fund_name.upper().split())


# --- Input ------------------------------------------------------------------


class Severity(StrEnum):
  WARNING = "warning"  # repaired and loaded
  ERROR = "error"  # row (and its deal) not loaded


class Issue(BaseModel):
  """One problem found in an upload. One row of the `data_issue` table in Part 2."""

  model_config = ConfigDict(frozen=True)

  row_id: int | None = Field(description="The client's row ID, or None for file-level issues.")
  field: str
  raw_value: str
  severity: Severity
  code: str
  message: str


class CashflowRecord(BaseModel):
  """One projected cashflow that meets the v1 contract. Cleaning has already repaired what it can, so anything rejected here is a real error."""

  model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

  id: int = Field(ge=1)
  fund_name: str = Field(min_length=1)
  deal_id: str | None = None
  cashflow_date: date
  cashflow_type: CashflowType
  local_currency: Currency
  amount_local: Amount
  amount_base: Amount
  base_currency: Currency

  @model_validator(mode="after")
  def _check_amounts(self) -> CashflowRecord:
    """Both amounts are non-zero and signed by direction: outflows negative, inflows positive."""
    local, base = self.amount_local, self.amount_base
    kind = self.cashflow_type.value

    # Zero amount
    if local == 0 or base == 0:
      raise ValueError("amounts must not be zero")

    # Investments are money going out, so both amounts must be negative
    if self.cashflow_type.is_outflow:
      if local > 0 or base > 0:
        raise ValueError(f"{kind} amounts must be negative")
    # Interest and repayments are money coming in, so both amounts must be positive
    else:
      if local < 0 or base < 0:
        raise ValueError(f"{kind} amounts must be positive")

    # Same currency means no conversion, so the two amounts must match
    if self.local_currency == self.base_currency and self.amount_local != self.amount_base:
      raise ValueError("local and base amounts differ but the currencies are the same")
    return self

  @property
  def fund_code(self) -> str:
    return fund_code(self.fund_name)

  @property
  def deal_code(self) -> str:
    """The deal's natural key. Without a Deal ID, fund + currency is the deal (Part 1)."""
    return f"{self.fund_code}-{self.deal_id or self.local_currency.value}"

  @property
  def implied_fx_rate(self) -> Decimal:
    """Base per unit of local currency, at the client's projected rate."""
    return self.amount_base / self.amount_local


# --- Output -----------------------------------------------------------------


class IrrScope(StrEnum):
  CURRENCY = "CURRENCY"  # local-currency cashflows of one currency
  FUND = "FUND"  # all cashflows, in the fund's base currency


class IrrResult(BaseModel):
  """One row of the `irr` table."""

  model_config = ConfigDict(frozen=True)

  fund_code: str
  currency: Currency
  scope: IrrScope
  irr: Decimal = Field(gt=-1)
  method_version: str = SCHEMA_VERSION


class NavPoint(BaseModel):
  """One row of the `nav` table. A list of these for one currency is the NAV schedule."""

  model_config = ConfigDict(frozen=True)

  fund_code: str
  currency: Currency
  valuation_date: date
  cashflow_local: Amount
  nav_local: Amount
  nav_base: Amount
  irr_used: Decimal
  method_version: str = SCHEMA_VERSION

  @property
  def exposure_after_cashflow(self) -> Decimal:
    """NAV once that day's cashflow has been paid or received: what a hedge should cover."""
    return self.nav_local - self.cashflow_local


class TradeAction(StrEnum):
  NEW = "NEW"
  ROLL = "ROLL"
  INCREASE = "INCREASE"
  DECREASE = "DECREASE"
  CLOSE = "CLOSE"


class HedgeTrade(BaseModel):
  """One recommended FX forward, selling the exposure currency for the base currency. One row of `fx_hedge_trade`."""

  model_config = ConfigDict(frozen=True)

  trade_ref: str
  fund_code: str
  sell_currency: Currency
  buy_currency: Currency
  trade_date: date
  value_date: date
  action: TradeAction
  rolled_from_trade_ref: str | None = None
  nav_hedged: Amount
  hedge_ratio: Decimal = Field(ge=0, le=1)
  notional_sell: Amount = Field(gt=0)
  status: Literal["recommended"] = "recommended"
  # Set from the market when the trade is executed, so empty in a recommendation
  notional_buy: Decimal | None = None
  forward_rate: Decimal | None = None

  @model_validator(mode="after")
  def _check(self) -> HedgeTrade:
    # A forward settles after the day it's traded
    if self.value_date <= self.trade_date:
      raise ValueError("value_date must be after trade_date")

    # A hedge sells the exposure currency for the base currency, so the two can't match
    if self.sell_currency == self.buy_currency:
      raise ValueError("a hedge must sell a non-base currency")

    # Only a ROLL replaces an earlier forward, so only a ROLL points back to one
    if (self.action is TradeAction.ROLL) != (self.rolled_from_trade_ref is not None):
      raise ValueError("rolled_from_trade_ref is required for ROLL and only for ROLL")
    return self
