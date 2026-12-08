from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from vrm.models import CashflowRecord, CashflowType, Currency, HedgeTrade, TradeAction, fund_code


def record(**overrides) -> CashflowRecord:
  values = dict(
    id=1,
    fund_name="Fund I",
    cashflow_date=date(2025, 9, 30),
    cashflow_type=CashflowType.INVESTMENT,
    local_currency=Currency.GBP,
    amount_local=Decimal(-100),
    amount_base=Decimal(-115),
    base_currency=Currency.EUR,
  )
  return CashflowRecord(**(values | overrides))


def test_valid_record_and_derived_keys():
  r = record()
  assert r.fund_code == "FUND-I"
  assert r.deal_code == "FUND-I-GBP"
  assert record(deal_id="L-001").deal_code == "FUND-I-L-001"
  assert r.implied_fx_rate == Decimal("1.15")


def test_amounts_stored_as_decimal_20_4():
  assert record(amount_local=Decimal("-100.123456")).amount_local == Decimal("-100.1235")


@pytest.mark.parametrize(
  "overrides",
  [
    {"amount_local": Decimal(100), "amount_base": Decimal(115)},  # investment must be negative
    {"cashflow_type": CashflowType.INTEREST},  # interest must be positive
    {"amount_base": Decimal(115)},  # base sign differs from local
    {"amount_local": Decimal(0)},
    {"local_currency": Currency.EUR},  # same currency but different amounts
    {"id": 0},
    {"fund_name": ""},
  ],
)
def test_contract_rules(overrides):
  with pytest.raises(ValidationError):
    record(**overrides)


def test_strict_types_reject_unclean_values():
  """Cleaning must happen before the model: it doesn't coerce strings."""
  with pytest.raises(ValidationError):
    record(cashflow_date="30/09/2025")
  with pytest.raises(ValidationError):
    record(amount_local="-100")


def test_fund_code():
  assert fund_code("Fund I") == "FUND-I"
  assert fund_code(" fund  ii ") == "FUND-II"


def test_hedge_trade_rules():
  base = dict(
    trade_ref="X", fund_code="FUND-I", sell_currency=Currency.GBP, buy_currency=Currency.EUR,
    trade_date=date(2025, 9, 30), value_date=date(2025, 12, 31), action=TradeAction.NEW,
    nav_hedged=Decimal(100), hedge_ratio=Decimal(1), notional_sell=Decimal(100),
  )
  assert HedgeTrade(**base).status == "recommended"
  for bad in (
    {"value_date": date(2025, 9, 30)},
    {"sell_currency": Currency.EUR},
    {"action": TradeAction.ROLL},  # a roll must name the trade it replaces
    {"rolled_from_trade_ref": "Y"},  # only a roll may
    {"notional_sell": Decimal(0)},
    {"hedge_ratio": Decimal("1.5")},
  ):
    with pytest.raises(ValidationError):
      HedgeTrade(**(base | bad))
