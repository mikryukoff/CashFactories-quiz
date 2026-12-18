"""Canonical comparison without losing date precision or quantity units."""

import calendar
import unicodedata
from datetime import date
from decimal import Decimal

from backend.app.domain.models.generation_materials import (
    DateValue,
    EntityValue,
    MaterialValue,
    QuantityValue,
    TextValue,
)

type ValueKey = tuple[str, ...]
type QualifierKey = tuple[tuple[str, ValueKey], ...]


def clean_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def name_key(text: str) -> str:
    return unicodedata.normalize("NFC", clean_text(text).casefold())


def canonical_amount(amount: Decimal) -> Decimal:
    # Decimal.normalize() uses the active arithmetic precision and may round.
    if amount.is_zero():
        return Decimal(0)
    sign, digits, exponent = amount.as_tuple()
    assert isinstance(exponent, int)
    end = len(digits)
    while digits[end - 1] == 0:
        end -= 1
    return Decimal((sign, digits[:end], exponent + len(digits) - end))


def normalize_value(value: MaterialValue) -> MaterialValue:
    if isinstance(value, TextValue):
        return TextValue("text", clean_text(value.text))
    if isinstance(value, QuantityValue):
        return QuantityValue("quantity", canonical_amount(value.amount), value.unit)
    return value


def value_key(value: MaterialValue, *, case_insensitive: bool = False) -> ValueKey:
    if isinstance(value, EntityValue):
        return ("entity", value.entity_id)
    if isinstance(value, DateValue):
        return ("date", value.precision, value.value)
    if isinstance(value, QuantityValue):
        return ("quantity", value.unit, str(canonical_amount(value.amount)))
    text = name_key(value.text) if case_insensitive else clean_text(value.text)
    return ("text", text)


def date_bounds(value: DateValue) -> tuple[date, date]:
    """Inclusive comparison bounds, never replacement values for display."""
    if value.precision == "year":
        year = int(value.value)
        return date(year, 1, 1), date(year, 12, 31)
    if value.precision == "month":
        year, month = map(int, value.value.split("-"))
        return date(year, month, 1), date(
            year, month, calendar.monthrange(year, month)[1]
        )
    day = date.fromisoformat(value.value)
    return day, day


def dates_overlap(left: DateValue, right: DateValue) -> bool:
    left_start, left_end = date_bounds(left)
    right_start, right_end = date_bounds(right)
    return left_start <= right_end and right_start <= left_end
