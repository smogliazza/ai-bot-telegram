"""Turn what a person types into a field value."""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from invoices.models import Invoice
from invoices.services import normalize_rut

AMOUNTS = {"subtotal", "vat_basic", "vat_minimum", "exempt", "total"}
CLEAR = "-"

_CURRENCIES = {
    "uyu": "UYU", "$": "UYU", "$u": "UYU", "pesos": "UYU", "peso": "UYU",
    "usd": "USD", "u$s": "USD", "us$": "USD", "dolares": "USD", "dólares": "USD",
}  # fmt: skip
_TYPES = {
    "e-factura": "e_factura", "efactura": "e_factura",
    "e-ticket": "e_ticket", "eticket": "e_ticket",
    "factura en papel": "paper_invoice", "factura": "paper_invoice", "papel": "paper_invoice",
    "ticket": "ticket",
}  # fmt: skip


class InvalidValue(ValueError):
    """The message is shown to the user."""


def parse_amount(text: str) -> Decimal:
    """Accept 1.234,50 / 1234,50 / 1234.50 / 1,234.50. As people write here, '1.234' is 1234."""
    raw = re.sub(r"[\s$]|U\$S|UYU|USD", "", text, flags=re.IGNORECASE)
    if not re.fullmatch(r"-?\d[\d.,]*", raw):
        raise InvalidValue("No entendí el importe. Ejemplo: 1.234,50")
    comma, dot = raw.rfind(","), raw.rfind(".")
    if comma > dot:
        raw = raw.replace(".", "").replace(",", ".")
    elif comma >= 0:
        raw = raw.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", raw):
        raw = raw.replace(".", "")
    try:
        value = Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise InvalidValue("No entendí el importe. Ejemplo: 1.234,50") from None
    if abs(value) >= Decimal(10) ** 12:
        raise InvalidValue("El importe es demasiado grande.")
    return value


def parse_date(text: str) -> date:
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()  # noqa: DTZ007 - a calendar date
        except ValueError:
            continue
    raise InvalidValue("No entendí la fecha. Ejemplo: 25/12/2026")


def parse_value(field: str, text: str) -> Any:
    text = text.replace("\x00", "").strip()
    if text == CLEAR:
        return None if field in AMOUNTS or field == "issue_date" else ""
    if field in AMOUNTS:
        return parse_amount(text)
    if field == "issue_date":
        return parse_date(text)
    if field == "currency":
        if text.lower() not in _CURRENCIES:
            raise InvalidValue("Moneda desconocida. Escribí UYU o USD.")
        return _CURRENCIES[text.lower()]
    if field == "document_type":
        if text.lower() not in _TYPES:
            raise InvalidValue("Escribí: e-Factura, e-Ticket, factura en papel o ticket.")
        return _TYPES[text.lower()]
    if field in ("issuer_rut", "recipient_rut"):
        rut = normalize_rut(text)
        if len(rut) != 12:
            raise InvalidValue("El RUT tiene 12 dígitos.")
        return rut
    max_length = Invoice._meta.get_field(field).max_length  # type: ignore[union-attr]
    if max_length and len(text) > max_length:
        raise InvalidValue(f"Es demasiado largo (máximo {max_length} caracteres).")
    return text
