import uuid
from typing import Any, ClassVar, NoReturn

from django.conf import settings
from django.db import models
from django.db.models import Q

from accounts.models import User

MONEY: dict[str, Any] = {"max_digits": 14, "decimal_places": 2, "null": True, "blank": True}


def invoice_upload_path(instance: "Invoice", filename: str) -> str:
    """Random name: neither the original filename nor any invoice data ends up in the path."""
    extension = {"application/pdf": "pdf", "image/png": "png", "image/webp": "webp"}.get(
        instance.content_type, "jpg"
    )
    return f"invoices/{uuid.uuid4().hex}.{extension}"


class InvoiceQuerySet(models.QuerySet["Invoice"]):
    def visible_to(self, user: User) -> "InvoiceQuerySet":
        """The only place that decides which invoices a user may see."""
        if not user.is_active or not user.has_perm("invoices.view_invoice"):
            return self.none()
        if user.has_perm("invoices.view_all_invoices"):
            return self
        return self.filter(uploaded_by=user)

    def in_month(self, year: int, month: int) -> "InvoiceQuerySet":
        return self.filter(issue_date__year=year, issue_date__month=month)

    def pending(self) -> "InvoiceQuerySet":
        return self.filter(status=Invoice.Status.NEEDS_REVIEW)


class Invoice(models.Model):
    class Status(models.TextChoices):
        RECEIVED = "received", "Recibida"
        PROCESSING = "processing", "Procesando"
        NEEDS_REVIEW = "needs_review", "Por revisar"
        CONFIRMED = "confirmed", "Confirmada"
        REJECTED = "rejected", "Descartada"

    class DocumentType(models.TextChoices):
        E_FACTURA = "e_factura", "e-Factura"
        E_TICKET = "e_ticket", "e-Ticket"
        PAPER_INVOICE = "paper_invoice", "Factura en papel"
        TICKET = "ticket", "Ticket"

    class Currency(models.TextChoices):
        UYU = "UYU", "Pesos uruguayos"
        USD = "USD", "Dólares"

    # Fields filled in by the extraction and editable by people.
    DATA_FIELDS: ClassVar[tuple[str, ...]] = (
        "document_type",
        "series",
        "number",
        "issue_date",
        "issuer_rut",
        "issuer_name",
        "recipient_rut",
        "currency",
        "subtotal",
        "vat_basic",
        "vat_minimum",
        "exempt",
        "total",
        "payment_method",
        "notes",
    )

    status = models.CharField(
        "estado", max_length=20, choices=Status.choices, default=Status.RECEIVED, db_index=True
    )
    image = models.FileField("imagen", upload_to=invoice_upload_path)
    content_type = models.CharField(max_length=50, editable=False)
    image_sha256 = models.CharField(max_length=64, unique=True, editable=False)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="invoices",
        verbose_name="subida por",
    )
    telegram_chat_id = models.BigIntegerField(null=True, blank=True, editable=False)
    telegram_message_id = models.BigIntegerField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField("recibida", auto_now_add=True)
    updated_at = models.DateTimeField("modificada", auto_now=True)
    processing_started_at = models.DateTimeField(null=True, blank=True, editable=False)

    document_type = models.CharField(
        "tipo de comprobante", max_length=20, choices=DocumentType.choices, blank=True
    )
    series = models.CharField("serie", max_length=10, blank=True)
    number = models.CharField("número", max_length=30, blank=True)
    issue_date = models.DateField("fecha de emisión", null=True, blank=True, db_index=True)
    issuer_rut = models.CharField("RUT emisor", max_length=12, blank=True)
    issuer_name = models.CharField("razón social emisor", max_length=200, blank=True)
    recipient_rut = models.CharField("RUT receptor", max_length=12, blank=True)
    currency = models.CharField("moneda", max_length=3, choices=Currency.choices, blank=True)
    subtotal = models.DecimalField("subtotal gravado", **MONEY)
    vat_basic = models.DecimalField("IVA básico (22%)", **MONEY)
    vat_minimum = models.DecimalField("IVA mínimo (10%)", **MONEY)
    exempt = models.DecimalField("exento", **MONEY)
    total = models.DecimalField("total", **MONEY)
    payment_method = models.CharField("forma de pago", max_length=50, blank=True)
    notes = models.TextField("observaciones", blank=True)

    validation_issues = models.JSONField("problemas", default=list, blank=True, editable=False)
    duplicate_of = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, verbose_name="duplicada de"
    )

    objects = InvoiceQuerySet.as_manager()

    class Meta:
        verbose_name = "factura"
        verbose_name_plural = "facturas"
        ordering = ["-created_at", "-pk"]
        permissions = [
            ("view_all_invoices", "Puede ver las facturas de todos"),
            ("review_invoice", "Puede revisar y confirmar cualquier factura"),
            ("export_invoice", "Puede exportar facturas"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["issuer_rut", "series", "number"],
                condition=~Q(status="rejected") & ~Q(issuer_rut="") & ~Q(number=""),
                name="unique_live_invoice_number",
            )
        ]

    def __str__(self) -> str:
        return f"Factura #{self.pk}"

    @property
    def errors(self) -> list[dict[str, str]]:
        return [i for i in self.validation_issues if i["severity"] == "error"]


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveSmallIntegerField("orden")
    description = models.CharField("descripción", max_length=300, blank=True)
    quantity = models.DecimalField(
        "cantidad", max_digits=14, decimal_places=3, null=True, blank=True
    )
    unit_price = models.DecimalField("precio unitario", **MONEY)
    amount = models.DecimalField("importe", **MONEY)

    class Meta:
        verbose_name = "línea"
        verbose_name_plural = "líneas"
        ordering = ["position"]

    def __str__(self) -> str:
        return f"Línea {self.position}"


class AppendOnlyError(RuntimeError):
    pass


class AuditLogQuerySet(models.QuerySet["AuditLog"]):
    def update(self, **kwargs: Any) -> NoReturn:
        raise AppendOnlyError("AuditLog is append-only")

    def delete(self) -> NoReturn:
        raise AppendOnlyError("AuditLog is append-only")


class AuditLog(models.Model):
    """Who changed what and when. A Postgres trigger also blocks UPDATE and DELETE."""

    class Action(models.TextChoices):
        CREATED = "created", "Recibida"
        EXTRACTED = "extracted", "Datos extraídos"
        UPDATED = "updated", "Modificada"
        CONFIRMED = "confirmed", "Confirmada"
        REJECTED = "rejected", "Descartada"
        REOPENED = "reopened", "Reabierta"
        DUPLICATE = "duplicate", "Marcada como duplicada"

    invoice = models.ForeignKey(
        Invoice, on_delete=models.PROTECT, related_name="audit_log", verbose_name="factura"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name="usuario",
        help_text="Vacío: el sistema.",
    )
    action = models.CharField("acción", max_length=20, choices=Action.choices)
    changes = models.JSONField("cambios", default=dict)
    created_at = models.DateTimeField("fecha", auto_now_add=True)

    objects = AuditLogQuerySet.as_manager()

    class Meta:
        verbose_name = "registro de auditoría"
        verbose_name_plural = "auditoría"
        ordering = ["pk"]

    def __str__(self) -> str:
        return f"{self.get_action_display()} · factura #{self.invoice_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.pk is not None:
            raise AppendOnlyError("AuditLog is append-only")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise AppendOnlyError("AuditLog is append-only")
