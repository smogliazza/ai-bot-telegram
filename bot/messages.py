"""Texts and keyboards. Plain text only, so invoice contents can never inject markup."""

from datetime import date
from decimal import Decimal
from typing import Any

from accounts.models import User
from bot.client import Button, Keyboard
from invoices.exports import totals_by_currency
from invoices.models import Invoice, InvoiceQuerySet
from invoices.services import ESSENTIAL_FOR_EXPORT, can_edit

HELP = """Mandame una foto o un PDF de una factura y yo extraigo los datos.

/pendientes: facturas por revisar
/mes 2026-12: resumen del mes
/exportar 2026-12: CSV del mes (administración y contador)
/cancelar: dejar una corrección a medias
/ayuda: este mensaje"""
RECEIVED = "📥 Recibida, procesando…"
UNKNOWN = "No te entendí. Mandame una foto o un PDF de una factura, o usá /ayuda."

LABELS = {
    "document_type": "Tipo",
    "series": "Serie",
    "number": "Número",
    "issue_date": "Fecha",
    "issuer_rut": "RUT emisor",
    "issuer_name": "Emisor",
    "recipient_rut": "RUT receptor",
    "currency": "Moneda",
    "subtotal": "Subtotal",
    "vat_basic": "IVA 22%",
    "vat_minimum": "IVA 10%",
    "exempt": "Exento",
    "total": "Total",
    "payment_method": "Forma de pago",
    "notes": "Observaciones",
}
STATUS_ICONS = {
    Invoice.Status.RECEIVED: "📥",
    Invoice.Status.PROCESSING: "⏳",
    Invoice.Status.NEEDS_REVIEW: "🔎",
    Invoice.Status.CONFIRMED: "✅",
    Invoice.Status.REJECTED: "🗑",
}


def format_amount(value: Decimal) -> str:
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,"))


def format_value(invoice: Invoice, field: str) -> str:
    value: Any = getattr(invoice, field)
    if value in ("", None):
        return "-"
    if isinstance(value, Decimal):
        return format_amount(value)
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if field == "document_type":
        return invoice.get_document_type_display()
    return " ".join(str(value).split())[:200]


def invoice_summary(invoice: Invoice) -> str:
    icon = STATUS_ICONS[Invoice.Status(invoice.status)]
    lines = [f"{icon} Factura #{invoice.pk} · {invoice.get_status_display()}", ""]
    if invoice.duplicate_of_id and invoice.status == Invoice.Status.REJECTED:
        lines += [
            f"Es la misma factura que #{invoice.duplicate_of_id} (igual RUT, serie y número), "
            "así que no la registré.",
            "Si no es la misma, tocá Corregir y arreglá el dato mal leído.",
            "",
        ]
    lines += [f"{label}: {format_value(invoice, field)}" for field, label in LABELS.items()]
    if invoice.validation_issues and invoice.status == Invoice.Status.NEEDS_REVIEW:
        lines.append("")
        for issue in invoice.validation_issues:
            mark = "⛔" if issue["severity"] == "error" else "⚠️"
            suffix = f" ({LABELS[issue['field']]})" if issue["code"] == "low_confidence" else ""
            lines.append(f"{mark} {issue['message']}{suffix}")
    return "\n".join(lines)


def invoice_keyboard(invoice: Invoice, user: User) -> Keyboard:
    """Offer only the actions this user can complete right now."""
    if not can_edit(user, invoice):
        return []
    first_row = []
    complete = all(getattr(invoice, f) not in ("", None) for f in ESSENTIAL_FOR_EXPORT)
    allowed = not invoice.errors or user.has_perm("invoices.review_invoice")
    if invoice.status == Invoice.Status.NEEDS_REVIEW and complete and allowed:
        first_row.append(Button("✅ Confirmar", f"confirm:{invoice.pk}"))
    first_row.append(Button("✏️ Corregir", f"edit:{invoice.pk}"))
    keyboard = [first_row]
    if invoice.status != Invoice.Status.REJECTED:
        keyboard.append([Button("🗑 Descartar", f"discard:{invoice.pk}")])
    return keyboard


def fields_keyboard(invoice: Invoice) -> Keyboard:
    buttons = [Button(label, f"field:{invoice.pk}:{name}") for name, label in LABELS.items()]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return [*rows, [Button("« Volver", f"show:{invoice.pk}")]]


def month_summary(invoices: InvoiceQuerySet, month: str) -> str:
    rows = list(invoices)
    if not rows:
        return f"No hay facturas de {month}."
    lines = [f"📅 {month}"]
    for status in (Invoice.Status.CONFIRMED, Invoice.Status.NEEDS_REVIEW, Invoice.Status.REJECTED):
        count = sum(1 for i in rows if i.status == status)
        if count:
            lines.append(f"{STATUS_ICONS[status]} {status.label}: {count}")
    confirmed = [i for i in rows if i.status == Invoice.Status.CONFIRMED]
    if confirmed:
        lines += ["", "Totales confirmados:"]
        for currency, amounts in totals_by_currency(confirmed).items():
            vat = format_amount(amounts["vat_basic"] + amounts["vat_minimum"])
            lines.append(f"{currency} {format_amount(amounts['total'])} (IVA {vat})")
    return "\n".join(lines)
