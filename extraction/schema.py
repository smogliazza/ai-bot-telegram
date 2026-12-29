"""Shape of the model's answer. Missing values are "" (see ADR 4)."""

import json
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    WithJsonSchema,
)

MAX_AMOUNT = Decimal("999999999999.99")


def _parse_decimal(value: Any, places: int) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool | float) or not isinstance(value, str | int | Decimal):
        raise ValueError("must be a string such as '1234.50'")
    try:
        number = Decimal(value.strip() if isinstance(value, str) else value)
    except InvalidOperation:
        raise ValueError(
            "must be a plain number such as '1234.50', without thousands separators"
        ) from None
    if not number.is_finite() or abs(number) > MAX_AMOUNT:
        raise ValueError("is out of range")
    return number.quantize(Decimal(1).scaleb(-places))


def _parse_money(value: Any) -> Decimal | None:
    return _parse_decimal(value, 2)


def _parse_quantity(value: Any) -> Decimal | None:
    return _parse_decimal(value, 3)


def _parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("must be a date formatted as YYYY-MM-DD") from None


def _wire(description: str) -> WithJsonSchema:
    return WithJsonSchema({"type": "string", "description": description})


Money = Annotated[
    Decimal | None,
    BeforeValidator(_parse_money),
    _wire("Amount with a dot as decimal separator and no thousands separator, or '' if absent"),
]
Quantity = Annotated[
    Decimal | None, BeforeValidator(_parse_quantity), _wire("Plain number, or '' if absent")
]
IsoDate = Annotated[
    date | None, BeforeValidator(_parse_date), _wire("YYYY-MM-DD, or '' if absent or unreadable")
]


def _text(limit: int) -> Any:
    return StringConstraints(strip_whitespace=True, max_length=limit)


# NUL is valid JSON but Postgres rejects it.
def _no_nul(value: Any) -> Any:
    return value.replace("\x00", "") if isinstance(value, str) else value


Clean = BeforeValidator(_no_nul)
Score = Annotated[float, Field(ge=0, le=1)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExtractedLine(_Strict):
    description: Annotated[str, _text(300), Clean]
    quantity: Quantity
    unit_price: Money
    amount: Money


class FieldConfidence(_Strict):
    """How sure the reading of each field is, from 0 (guess) to 1 (perfectly legible)."""

    document_type: Score
    series: Score
    number: Score
    issue_date: Score
    issuer_rut: Score
    issuer_name: Score
    recipient_rut: Score
    currency: Score
    subtotal: Score
    vat_basic: Score
    vat_minimum: Score
    exempt: Score
    total: Score


class ExtractedInvoice(_Strict):
    document_type: Literal["e_factura", "e_ticket", "paper_invoice", "ticket", ""]
    series: Annotated[str, _text(10), Clean]
    number: Annotated[str, _text(30), Clean]
    issue_date: IsoDate
    issuer_rut: Annotated[str, _text(20), Clean]
    issuer_name: Annotated[str, _text(200), Clean]
    recipient_rut: Annotated[str, _text(20), Clean]
    currency: Literal["UYU", "USD", ""]
    subtotal: Money
    vat_basic: Money
    vat_minimum: Money
    exempt: Money
    total: Money
    payment_method: Annotated[str, _text(50), Clean]
    notes: Annotated[str, _text(1000), Clean]
    lines: list[ExtractedLine]
    confidence: FieldConfidence

    def invoice_data(self) -> dict[str, Any]:
        return self.model_dump(exclude={"lines", "confidence"})


class InvalidOutput(Exception):
    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__("Model output does not match the schema")
        self.errors = errors


def parse_output(raw: str) -> ExtractedInvoice:
    try:
        payload = json.loads(raw)
    except ValueError:
        raise InvalidOutput([{"field": "", "error": "Output is not valid JSON"}]) from None
    try:
        parsed = ExtractedInvoice.model_validate(payload)
    except ValidationError as exc:
        # Never include the input: errors are stored and sent back, but must stay value-free.
        raise InvalidOutput(
            [
                {"field": ".".join(str(p) for p in e["loc"]), "error": e["msg"]}
                for e in exc.errors(include_input=False, include_url=False, include_context=False)
            ]
        ) from None
    for field in ("issuer_rut", "recipient_rut"):
        digits = "".join(c for c in getattr(parsed, field) if c.isdigit())
        if len(digits) > 12:
            raise InvalidOutput([{"field": field, "error": "A RUT has at most 12 digits"}])
    return parsed
