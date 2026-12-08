"""Field-level cleaning: turn one raw cell into a typed value.

Each function returns a `Cleaned` value. If the raw cell had to be changed to get
there, `repair` says how, and the caller logs a warning. If the value can't be
read without guessing, the function raises `CleaningError` and the row is rejected.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Generic, TypeVar

from vrm.models import CashflowType, Currency

T = TypeVar("T")


@dataclass(frozen=True)
class Cleaned(Generic[T]):
  value: T
  repair: str | None = None  # how the raw value was changed, if it was
  code: str = "repaired"  # issue code logged with the repair


class CleaningError(ValueError):
  def __init__(self, code: str, message: str):
    super().__init__(message)
    self.code = code


def is_blank(raw: Any) -> bool:
  return raw is None or (isinstance(raw, str) and raw.strip() == "")


# --- Text --------------------------------------------------------------------


def clean_text(raw: Any) -> Cleaned[str]:
  # Empty cell
  if is_blank(raw):
    raise CleaningError("missing_value", "value is empty")

  # Trim the ends and collapse runs of whitespace, logging a repair only if that changed anything
  text = str(raw)
  tidy = " ".join(text.split())
  if tidy == text:
    return Cleaned(tidy)
  return Cleaned(tidy, "whitespace trimmed")


def clean_optional_text(raw: Any) -> Cleaned[str | None]:
  # Empty cell is allowed and means the value wasn't given
  if is_blank(raw):
    return Cleaned(None)

  # Otherwise cleaned the same way as required text
  return clean_text(raw)


# --- Dates -------------------------------------------------------------------

# The contract: day first, optionally followed by ' 00:00'.
_CONTRACT_DATE = re.compile(r"^\d{2}/\d{2}/\d{4}( 00:00)?$")
_DAY_FIRST = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?: (\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T]00:00(?::00)?)?$")
# Characters that can't be part of a date and only ever arrive by accident.
_STRAY = re.compile(r"[`'\"]")


def _make_date(year: int, month: int, day: int, raw: str) -> date:
  try:
    return date(year, month, day)
  except ValueError as exc:
    raise CleaningError("invalid_date", f"{raw!r} is not a real date: {exc}") from None


def _day_first(text: str) -> date:
  day_first_match = _DAY_FIRST.match(text)
  if not day_first_match:
    raise CleaningError("invalid_date", f"not a DD/MM/YYYY date: {text!r}")
  
  # The time is optional, so a part that wasn't given counts as 0
  hours = int(day_first_match[4] or 0)
  minutes = int(day_first_match[5] or 0)
  seconds = int(day_first_match[6] or 0)
  if (hours, minutes, seconds) != (0, 0, 0):
    raise CleaningError("invalid_date", f"date has a time of day: {text!r}")
  day, month, year = int(day_first_match[1]), int(day_first_match[2]), int(day_first_match[3])
  
  return _make_date(year, month, day, text)


def clean_date(raw: Any) -> Cleaned[date]:
  """Read a cashflow date. The contract is DD/MM/YYYY with an optional ' 00:00'."""
  # Excel date cell with a time. Only midnight is allowed, since a cashflow has no time of day
  if isinstance(raw, datetime):
    if raw.time() != time(0, 0):
      raise CleaningError("invalid_date", f"date has a time of day: {raw}")
    return Cleaned(raw.date(), "Excel date cell read as a date")

  # Excel date cell without a time
  if isinstance(raw, date):
    return Cleaned(raw, "Excel date cell read as a date")

  # Empty cell
  if is_blank(raw):
    raise CleaningError("missing_value", "date is empty")

  # Already matches the contract exactly, so no repair is logged
  text = str(raw)
  if _CONTRACT_DATE.match(text):
    return Cleaned(_day_first(text))

  # ISO date (YYYY-MM-DD) once stray quotes, backticks and extra spaces are removed
  tidy = " ".join(_STRAY.sub("", text).split())
  iso_match = _ISO.match(tidy)
  if iso_match:
    year, month, day = int(iso_match[1]), int(iso_match[2]), int(iso_match[3])
    return Cleaned(_make_date(year, month, day, text), "ISO date read as YYYY-MM-DD")

  # Anything else must be a day-first date once tidied, such as one with a ':00'
  # seconds part, or it's rejected
  return Cleaned(_day_first(tidy), "date reformatted to DD/MM/YYYY")


# --- Currencies --------------------------------------------------------------


def clean_currency(raw: Any) -> Cleaned[Currency]:
  """Read an ISO currency code."""
  text = clean_text(raw).value
  code = text.upper()

  # Supported code once upper-cased and trimmed, such as 'gbp' or ' GBP'
  if code in Currency.__members__:
    currency = Currency(code)
    if code == str(raw):
      return Cleaned(currency)
    return Cleaned(currency, "currency code tidied")

  # Transposed letters such as 'GPB', repaired only when exactly one supported code has
  # the same letters. It's still a guess, so ingest/checks.py confirms it against the deal's FX rate
  anagrams = [c for c in Currency if sorted(c.value) == sorted(code)]
  if len(anagrams) == 1:
    return Cleaned(
      anagrams[0], f"{text!r} read as {anagrams[0].value} (letters transposed)", "currency_transposed"
    )

  # Anything else isn't a currency we support
  raise CleaningError("unknown_currency", f"{text!r} is not a supported currency")


# --- Amounts -----------------------------------------------------------------

_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def clean_amount(raw: Any) -> Cleaned[Decimal]:
  """Read a money amount as an exact Decimal."""
  # True/False from Excel. Checked first because bool is a subclass of int
  if isinstance(raw, bool):
    raise CleaningError("invalid_amount", f"not a number: {raw!r}")

  # Whole number or Decimal, already exact
  if isinstance(raw, (int, Decimal)):
    return Cleaned(Decimal(raw))

  # Excel number cell. Goes through str() so a float like 0.1 doesn't carry binary noise
  if isinstance(raw, float):
    if not math.isfinite(raw):
      raise CleaningError("invalid_amount", f"not a finite number: {raw!r}")
    return Cleaned(Decimal(str(raw)))

  # Empty cell
  if is_blank(raw):
    raise CleaningError("missing_value", "amount is empty")

  # Number stored as text, with thousands separators and spaces removed, such as '3,000,000'
  text = str(raw).strip()
  compact = text.replace(",", "").replace(" ", "")
  if not _NUMBER.match(compact):
    raise CleaningError("invalid_amount", f"not a number: {text!r}")
  try:
    value = Decimal(compact)
  except InvalidOperation:  # pragma: no cover - the regex already guards this
    raise CleaningError("invalid_amount", f"not a number: {text!r}") from None
  if compact == text:
    return Cleaned(value)
  return Cleaned(value, "thousands separators removed")


# --- Other fields ------------------------------------------------------------


def clean_row_id(raw: Any) -> Cleaned[int]:
  # True/False from Excel. Checked first because bool is a subclass of int
  if isinstance(raw, bool):
    raise CleaningError("invalid_id", f"not a row ID: {raw!r}")

  # Whole number cell
  if isinstance(raw, int):
    return Cleaned(raw)

  # Excel number cell holding a whole number, such as 17.0
  if isinstance(raw, float) and raw.is_integer():
    return Cleaned(int(raw))

  # Digits stored as text, such as '17'
  text = clean_text(raw).value
  if text.isdigit():
    return Cleaned(int(text))

  # Anything else, such as 17.5 or 'abc'
  raise CleaningError("invalid_id", f"not a row ID: {raw!r}")


def clean_cashflow_type(raw: Any) -> Cleaned[CashflowType]:
  # Supported type ignoring case and extra spaces, such as 'interest' or ' Interest '
  text = clean_text(raw).value
  for member in CashflowType:
    if text.casefold() == member.value.casefold():
      if member.value == raw:
        return Cleaned(member)
      return Cleaned(member, "cashflow type tidied")

  # Anything else isn't a cashflow type
  raise CleaningError("unknown_cashflow_type", f"{text!r} is not a cashflow type")
