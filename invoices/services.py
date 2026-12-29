"""Every state change of an invoice happens here, with its permission check and audit entry."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from accounts.models import User
from invoices.models import AuditLog, Invoice, InvoiceLine
from invoices.validators import Issue, validate_invoice

Status = Invoice.Status
Action = AuditLog.Action
ESSENTIAL_FOR_EXPORT = ("issue_date", "currency", "total")


class InvoiceError(Exception):
    """A rule prevented the operation. The message is safe to show to the user."""


class NotAllowed(InvoiceError):
    pass


class UnsupportedFile(InvoiceError):
    pass


class DuplicateInvoice(InvoiceError):
    def __init__(self, existing: Invoice, message: str) -> None:
        super().__init__(message)
        self.existing = existing


@dataclass(frozen=True)
class Submission:
    invoice: Invoice
    outcome: str  # "created" | "reopened" | "duplicate" | "redelivery"


# --- helpers ------------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, date):
        return value.isoformat()
    return value


def _audit(
    invoice: Invoice, actor: User | None, action: str, changes: dict[str, Any] | None = None
) -> None:
    AuditLog.objects.create(invoice=invoice, actor=actor, action=action, changes=changes or {})


def _locked(invoice_id: int) -> Invoice:
    return Invoice.objects.select_for_update().get(pk=invoice_id)


def _can_review(user: User) -> bool:
    return user.is_active and user.has_perm("invoices.review_invoice")


def can_edit(user: User, invoice: Invoice) -> bool:
    if invoice.status in (Status.RECEIVED, Status.PROCESSING):
        return False
    if invoice.status == Status.REJECTED and invoice.duplicate_of_id is None:
        return False
    if _can_review(user):
        return True
    return (
        user.is_active
        and user.has_perm("invoices.change_invoice")
        and invoice.uploaded_by_id == user.pk
        and invoice.status != Status.CONFIRMED
    )


def normalize_rut(value: str) -> str:
    return "".join(c for c in value if c.isascii() and c.isdigit())


def normalize_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical form, so the same invoice always compares equal."""
    clean = dict(data)
    for field in ("issuer_rut", "recipient_rut"):
        if field in clean:
            clean[field] = normalize_rut(clean[field] or "")
    if "series" in clean:
        clean["series"] = (clean["series"] or "").strip().upper()
    if "number" in clean:
        number = "".join((clean["number"] or "").split())
        clean["number"] = number.lstrip("0") or number[:1]
    return clean


def _run_validators(invoice: Invoice, confidence: Mapping[str, float] | None = None) -> None:
    issues = validate_invoice(
        invoice,
        today=timezone.localdate(),
        tolerance=settings.INVOICE_TOTAL_TOLERANCE,
        confidence=confidence,
        low_confidence=settings.INVOICE_LOW_CONFIDENCE,
    )
    invoice.validation_issues = [issue.as_dict() for issue in issues]


def find_duplicate(invoice: Invoice) -> Invoice | None:
    if not (invoice.issuer_rut and invoice.number):
        return None
    return (
        Invoice.objects.exclude(pk=invoice.pk)
        .exclude(status=Status.REJECTED)
        .filter(issuer_rut=invoice.issuer_rut, series=invoice.series, number=invoice.number)
        .first()
    )


def detect_content_type(content: bytes) -> str | None:
    """Trust the bytes, not the client's filename or MIME type."""
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    return None


# --- intake -------------------------------------------------------------------------------


def _enqueue_processing(invoice: Invoice) -> None:
    from extraction.tasks import process_invoice

    invoice_id = invoice.pk
    transaction.on_commit(lambda: process_invoice.delay(invoice_id))


def submit_invoice(
    *,
    user: User,
    content: bytes,
    chat_id: int | None = None,
    message_id: int | None = None,
) -> Submission:
    """Store a file and queue its extraction. Idempotent per image."""
    if not (user.is_active and user.has_perm("invoices.add_invoice")):
        raise NotAllowed("No tenés permiso para subir facturas.")
    content_type = detect_content_type(content)
    if content_type is None:
        raise UnsupportedFile("Formato no soportado. Enviá una foto (JPG, PNG, WebP) o un PDF.")
    is_pdf = content_type == "application/pdf"
    limit = settings.INVOICE_MAX_PDF_BYTES if is_pdf else settings.INVOICE_MAX_IMAGE_BYTES
    if len(content) > limit:
        raise UnsupportedFile(
            f"El archivo es demasiado grande (máximo {limit / 1_000_000:.1f} MB). "
            "Si es una imagen, enviala como foto y no como archivo."
        )
    sha256 = hashlib.sha256(content).hexdigest()

    existing = Invoice.objects.filter(image_sha256=sha256).first()
    if existing is None:
        invoice = Invoice(
            uploaded_by=user,
            image_sha256=sha256,
            content_type=content_type,
            telegram_chat_id=chat_id,
            telegram_message_id=message_id,
        )
        try:
            with transaction.atomic():
                # Claim the hash first: a lost race must not leave an orphan file in storage.
                invoice.save()
                invoice.image.save("upload", ContentFile(content), save=True)
                _audit(invoice, user, Action.CREATED)
                _enqueue_processing(invoice)
            return Submission(invoice, "created")
        except IntegrityError:
            existing = Invoice.objects.get(image_sha256=sha256)

    if chat_id is not None and (existing.telegram_chat_id, existing.telegram_message_id) == (
        chat_id,
        message_id,
    ):
        return Submission(existing, "redelivery")

    with transaction.atomic():
        existing = _locked(existing.pk)
        may_reopen = existing.uploaded_by_id == user.pk or _can_review(user)
        if existing.status == Status.REJECTED and existing.duplicate_of_id is None and may_reopen:
            existing.status = Status.RECEIVED
            existing.telegram_chat_id = chat_id
            existing.telegram_message_id = message_id
            existing.save()
            _audit(existing, user, Action.REOPENED)
            _enqueue_processing(existing)
            return Submission(existing, "reopened")
    return Submission(existing, "duplicate")


def claim_for_processing(invoice_id: int) -> Invoice | None:
    """received → processing. Also takes over a claim whose worker died (expired lease)."""
    with transaction.atomic():
        invoice = _locked(invoice_id)
        lease = timedelta(seconds=settings.INVOICE_PROCESSING_LEASE_SECONDS)
        abandoned = invoice.status == Status.PROCESSING and (
            invoice.processing_started_at is None
            or invoice.processing_started_at < timezone.now() - lease
        )
        if invoice.status != Status.RECEIVED and not abandoned:
            return None
        invoice.status = Status.PROCESSING
        invoice.processing_started_at = timezone.now()
        invoice.save()
        return invoice


def release_claim(invoice_id: int) -> None:
    """processing → received, so that a scheduled retry can claim it again."""
    Invoice.objects.filter(pk=invoice_id, status=Status.PROCESSING).update(status=Status.RECEIVED)


# --- extraction results ---------------------------------------------------------------------


def _finish_as_duplicate(invoice: Invoice, original: Invoice) -> None:
    invoice.status = Status.REJECTED
    invoice.duplicate_of = original
    invoice.save()
    _audit(invoice, None, Action.DUPLICATE, {"duplicate_of": original.pk})


def apply_extraction(
    invoice_id: int,
    *,
    data: Mapping[str, Any],
    lines: Sequence[Mapping[str, Any]],
    confidence: Mapping[str, float],
) -> Invoice | None:
    """Store validated data. None if the invoice is no longer being processed."""
    with transaction.atomic():
        invoice = _locked(invoice_id)
        if invoice.status != Status.PROCESSING:
            return None
        for field, value in normalize_data(data).items():
            if field not in Invoice.DATA_FIELDS:
                raise ValueError(f"Unknown invoice field {field}")
            setattr(invoice, field, value)
        _run_validators(invoice, confidence)
        invoice.lines.all().delete()
        InvoiceLine.objects.bulk_create(
            InvoiceLine(invoice=invoice, position=i, **line) for i, line in enumerate(lines, 1)
        )
        original = find_duplicate(invoice)
        if original is None:
            try:
                with transaction.atomic():
                    invoice.status = Status.NEEDS_REVIEW
                    invoice.save()
                _audit(
                    invoice,
                    None,
                    Action.EXTRACTED,
                    {"issues": [i["code"] for i in invoice.validation_issues]},
                )
                return invoice
            except IntegrityError:  # another worker stored the same number just now
                original = find_duplicate(invoice)
                if original is None:
                    raise
        _finish_as_duplicate(invoice, original)
        return invoice


def mark_extraction_failed(invoice_id: int) -> Invoice | None:
    """No usable data: leave it to a person instead of dropping it."""
    with transaction.atomic():
        invoice = _locked(invoice_id)
        if invoice.status not in (Status.PROCESSING, Status.RECEIVED):
            return None
        failure = Issue("extraction_failed", "", "No se pudieron leer los datos de la imagen")
        invoice.status = Status.NEEDS_REVIEW
        _run_validators(invoice)
        invoice.validation_issues = [failure.as_dict(), *invoice.validation_issues]
        invoice.save()
        _audit(invoice, None, Action.EXTRACTED, {"issues": [failure.code]})
        return invoice


# --- actions by people ------------------------------------------------------------------------


def update_invoice(invoice_id: int, *, user: User, changes: Mapping[str, Any]) -> Invoice:
    """Edit data fields, re-run the rules and record before/after values."""
    unknown = set(changes) - set(Invoice.DATA_FIELDS)
    if unknown:
        raise InvoiceError("Campo no editable: " + ", ".join(sorted(unknown)))
    with transaction.atomic():
        invoice = _locked(invoice_id)
        if not can_edit(user, invoice):
            raise NotAllowed("No podés modificar esta factura.")
        diff: dict[str, Any] = {}
        for field, value in normalize_data(changes).items():
            before = getattr(invoice, field)
            if before != value:
                diff[field] = {"before": _jsonable(before), "after": _jsonable(value)}
                setattr(invoice, field, value)
        if not diff:
            return invoice
        try:
            invoice.clean_fields(exclude=_non_data_fields())
        except ValidationError as exc:
            raise InvoiceError(" ".join(exc.messages)) from exc
        original = find_duplicate(invoice)
        if original is not None:
            raise DuplicateInvoice(original, _duplicate_message(original))
        if invoice.status != Status.NEEDS_REVIEW:
            diff["status"] = {"before": str(invoice.status), "after": str(Status.NEEDS_REVIEW)}
        invoice.status = Status.NEEDS_REVIEW
        invoice.duplicate_of = None
        doubts = [
            issue
            for issue in invoice.validation_issues
            if issue["code"] == "low_confidence" and issue["field"] not in diff
        ]
        _run_validators(invoice)
        invoice.validation_issues += doubts
        try:
            with transaction.atomic():
                invoice.save()
        except IntegrityError as exc:
            original = find_duplicate(invoice)
            if original is None:
                raise
            raise DuplicateInvoice(original, _duplicate_message(original)) from exc
        _audit(invoice, user, Action.UPDATED, diff)
        return invoice


def _non_data_fields() -> set[str]:
    return {
        f.name
        for f in Invoice._meta.get_fields()
        if isinstance(f, models.Field) and f.name not in Invoice.DATA_FIELDS
    }


def _duplicate_message(original: Invoice) -> str:
    return f"Ya existe una factura con ese RUT, serie y número: #{original.pk}."


def confirm_invoice(invoice_id: int, *, user: User) -> Invoice:
    with transaction.atomic():
        invoice = _locked(invoice_id)
        is_owner = invoice.uploaded_by_id == user.pk and user.has_perm("invoices.change_invoice")
        if not user.is_active or not (_can_review(user) or is_owner):
            raise NotAllowed("No podés confirmar esta factura.")
        if invoice.status == Status.CONFIRMED:
            return invoice
        if invoice.status != Status.NEEDS_REVIEW:
            raise InvoiceError(f"No se puede confirmar: está {invoice.get_status_display()}.")
        missing = [
            str(Invoice._meta.get_field(f).verbose_name)  # type: ignore[union-attr]
            for f in ESSENTIAL_FOR_EXPORT
            if getattr(invoice, f) in ("", None)
        ]
        if missing:
            raise InvoiceError("No se puede confirmar, falta: " + ", ".join(missing) + ".")
        if invoice.errors and not _can_review(user):
            raise NotAllowed(
                "Tiene problemas sin resolver. Corregila o esperá a que la revise administración."
            )
        invoice.status = Status.CONFIRMED
        invoice.save()
        overridden = sorted({i["code"] for i in invoice.errors})
        _audit(
            invoice,
            user,
            Action.CONFIRMED,
            {"overridden_issues": overridden} if overridden else None,
        )
        return invoice


def reject_invoice(invoice_id: int, *, user: User) -> Invoice:
    with transaction.atomic():
        invoice = _locked(invoice_id)
        is_owner = invoice.uploaded_by_id == user.pk and user.has_perm("invoices.change_invoice")
        may_discard = _can_review(user) or (is_owner and invoice.status != Status.CONFIRMED)
        if not user.is_active or not may_discard:
            raise NotAllowed("No podés descartar esta factura.")
        if invoice.status == Status.REJECTED:
            return invoice
        previous = str(invoice.status)
        invoice.status = Status.REJECTED
        invoice.save()
        _audit(invoice, user, Action.REJECTED, {"previous_status": previous})
        return invoice
