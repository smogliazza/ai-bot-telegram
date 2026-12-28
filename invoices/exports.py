"""Monthly CSV for the accountant: one row per confirmed invoice, totals per currency."""

import csv
import io
import re
from collections.abc import Callable, Iterable
from datetime import date
from decimal import Decimal

from django.conf import settings

from accounts.models import User
from invoices.models import Invoice, InvoiceQuerySet

BOM = "\ufeff"  # makes Excel read the file as UTF-8
AMOUNT_FIELDS = ("subtotal", "vat_basic", "vat_minimum", "exempt", "total")
MONTH_PATTERN = re.compile(r"(\d{4})-(\d{2})")


class InvalidMonth(ValueError):
    pass


def parse_month(value: str) -> tuple[int, int]:
    match = MONTH_PATTERN.fullmatch(value.strip())
    if match:
        year, month = int(match[1]), int(match[2])
        if 2000 <= year <= 2100 and 1 <= month <= 12:
            return year, month
    raise InvalidMonth("Mes inválido. Usá el formato AAAA-MM, por ejemplo 2026-12.")


def _text(value: str) -> str:
    """Neutralise spreadsheet formulas: invoice text comes from outside and is not trusted."""
    value = " ".join(value.split())
    return f"'{value}" if value.startswith(("=", "+", "-", "@")) else value


def _amount(value: Decimal | None) -> str:
    return "" if value is None else f"{value:.2f}".replace(".", settings.CSV_DECIMAL_SEPARATOR)


def _date(value: date | None) -> str:
    return value.strftime("%d/%m/%Y") if value else ""


COLUMNS: tuple[tuple[str, Callable[[Invoice], str]], ...] = (
    ("ID", lambda i: str(i.pk)),
    ("Fecha de emisión", lambda i: _date(i.issue_date)),
    ("Tipo de comprobante", lambda i: i.get_document_type_display()),
    ("Serie", lambda i: _text(i.series)),
    ("Número", lambda i: _text(i.number)),
    ("RUT emisor", lambda i: i.issuer_rut),
    ("Razón social emisor", lambda i: _text(i.issuer_name)),
    ("RUT receptor", lambda i: i.recipient_rut),
    ("Moneda", lambda i: i.currency),
    ("Subtotal gravado", lambda i: _amount(i.subtotal)),
    ("IVA básico 22%", lambda i: _amount(i.vat_basic)),
    ("IVA mínimo 10%", lambda i: _amount(i.vat_minimum)),
    ("Exento", lambda i: _amount(i.exempt)),
    ("Total", lambda i: _amount(i.total)),
    ("Forma de pago", lambda i: _text(i.payment_method)),
    ("Observaciones", lambda i: _text(i.notes)),
)


def totals_by_currency(invoices: Iterable[Invoice]) -> dict[str, dict[str, Decimal]]:
    totals: dict[str, dict[str, Decimal]] = {}
    for invoice in invoices:
        row = totals.setdefault(invoice.currency, dict.fromkeys(AMOUNT_FIELDS, Decimal(0)))
        for field in AMOUNT_FIELDS:
            row[field] += getattr(invoice, field) or Decimal(0)
    return dict(sorted(totals.items()))


def build_csv(invoices: Iterable[Invoice], *, include_totals: bool = True) -> bytes:
    rows = list(invoices)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=settings.CSV_DELIMITER, lineterminator="\r\n")
    writer.writerow([title for title, _ in COLUMNS])
    for invoice in rows:
        writer.writerow([render(invoice) for _, render in COLUMNS])
    if include_totals and rows:
        titles = [title for title, _ in COLUMNS]
        writer.writerow([])
        for currency, amounts in totals_by_currency(rows).items():
            row = [""] * len(COLUMNS)
            row[0] = f"TOTAL {currency}"
            row[titles.index("Moneda")] = currency
            start = titles.index("Subtotal gravado")
            row[start : start + len(AMOUNT_FIELDS)] = [_amount(amounts[f]) for f in AMOUNT_FIELDS]
            writer.writerow(row)
    return (BOM + buffer.getvalue()).encode("utf-8")


def confirmed_for_month(user: User, month: str) -> InvoiceQuerySet:
    year, number = parse_month(month)
    return (
        Invoice.objects.visible_to(user)
        .filter(status=Invoice.Status.CONFIRMED)
        .in_month(year, number)
        .order_by("issue_date", "pk")
    )


def export_filename(month: str) -> str:
    year, number = parse_month(month)
    return f"facturas-{year:04d}-{number:02d}.csv"
