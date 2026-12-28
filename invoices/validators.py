"""Business rules. Pure functions: they report issues, they never raise or drop data."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from invoices.models import Invoice

RUT_WEIGHTS = (4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
KNOWN_CURRENCIES = ("UYU", "USD")
REQUIRED = {
    "issuer_rut": "Falta el RUT del emisor",
    "number": "Falta el número",
    "issue_date": "Falta la fecha de emisión",
    "currency": "Falta la moneda",
    "total": "Falta el total",
}


@dataclass(frozen=True)
class Issue:
    code: str
    field: str
    message: str
    severity: Literal["error", "warning"] = "error"

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def is_valid_rut(rut: str) -> bool:
    """Uruguayan RUT: 12 digits, the last one is a modulo-11 check digit."""
    if len(rut) != 12 or not (rut.isascii() and rut.isdigit()):
        return False
    if not 1 <= int(rut[:2]) <= 22 or rut[2:8] == "000000":
        return False
    remainder = sum(int(d) * w for d, w in zip(rut[:11], RUT_WEIGHTS, strict=True)) % 11
    check = (11 - remainder) % 11
    return check != 10 and check == int(rut[11])


def check_totals(
    *,
    subtotal: Decimal | None,
    vat_basic: Decimal | None,
    vat_minimum: Decimal | None,
    exempt: Decimal | None,
    total: Decimal | None,
    tolerance: Decimal,
) -> list[Issue]:
    if total is None:
        return []  # reported as a missing required field
    if subtotal is None and exempt is None:
        return [
            Issue(
                "missing_breakdown",
                "subtotal",
                "Sin subtotal ni exento: no se pudo verificar el total",
                "warning",
            )
        ]
    parts = sum(
        (x for x in (subtotal, vat_basic, vat_minimum, exempt) if x is not None), Decimal(0)
    )
    if abs(parts - total) > tolerance:
        return [
            Issue("total_mismatch", "total", "Subtotal + IVA + exento no coincide con el total")
        ]
    return []


def validate_invoice(
    invoice: "Invoice",
    *,
    today: date,
    tolerance: Decimal,
    confidence: Mapping[str, float] | None = None,
    low_confidence: float = 0.0,
) -> list[Issue]:
    issues = [
        Issue("missing_field", field, message)
        for field, message in REQUIRED.items()
        if getattr(invoice, field) in ("", None)
    ]
    if invoice.issuer_rut and not is_valid_rut(invoice.issuer_rut):
        issues.append(Issue("invalid_rut", "issuer_rut", "El RUT del emisor no es válido"))
    if invoice.recipient_rut and not is_valid_rut(invoice.recipient_rut):
        issues.append(Issue("invalid_rut", "recipient_rut", "El RUT del receptor no es válido"))
    if invoice.currency and invoice.currency not in KNOWN_CURRENCIES:
        issues.append(Issue("unknown_currency", "currency", "Moneda desconocida"))
    if invoice.issue_date and invoice.issue_date > today:
        issues.append(Issue("future_date", "issue_date", "La fecha de emisión es futura"))
    issues += check_totals(
        subtotal=invoice.subtotal,
        vat_basic=invoice.vat_basic,
        vat_minimum=invoice.vat_minimum,
        exempt=invoice.exempt,
        total=invoice.total,
        tolerance=tolerance,
    )
    for field, score in (confidence or {}).items():
        if score < low_confidence and getattr(invoice, field, None) not in ("", None):
            issues.append(
                Issue(
                    "low_confidence", field, "Lectura dudosa, revisar contra la imagen", "warning"
                )
            )
    return issues
