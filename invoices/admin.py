from typing import Any, cast

from django import forms
from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.http.response import HttpResponseBase
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from accounts.models import User
from extraction.models import Extraction
from invoices.exports import build_csv
from invoices.files import invoice_file_response
from invoices.models import AuditLog, Invoice, InvoiceLine
from invoices.services import (
    InvoiceError,
    can_edit,
    confirm_invoice,
    reject_invoice,
    update_invoice,
)


def _user(request: HttpRequest) -> User:
    return cast(User, request.user)


class ReadOnlyInline(admin.TabularInline):
    extra = 0
    can_delete = False

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class InvoiceLineInline(ReadOnlyInline):
    model = InvoiceLine
    fields = ("description", "quantity", "unit_price", "amount")


class AuditLogInline(ReadOnlyInline):
    model = AuditLog
    fields = ("created_at", "actor", "action", "changes")
    readonly_fields = fields


class ExtractionInline(ReadOnlyInline):
    model = Extraction
    fields = ("attempt", "provider", "model", "errors", "duration_ms", "estimated_cost_usd")


class MonthFilter(admin.SimpleListFilter):
    title = "mes de emisión"
    parameter_name = "month"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        months = Invoice.objects.visible_to(_user(request)).dates("issue_date", "month", "DESC")
        return [(m.strftime("%Y-%m"), m.strftime("%m/%Y")) for m in months]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Invoice]) -> QuerySet[Invoice]:
        year, _, month = (self.value() or "").partition("-")
        if year.isdigit() and month.isdigit():
            return queryset.filter(issue_date__year=int(year), issue_date__month=int(month))
        return queryset


class IssuerFilter(admin.SimpleListFilter):
    title = "emisor"
    parameter_name = "issuer"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        rows = (
            Invoice.objects.visible_to(_user(request))
            .exclude(issuer_rut="")
            .order_by("issuer_rut", "-pk")
            .distinct("issuer_rut")
            .values_list("issuer_rut", "issuer_name")
        )
        return sorted(((rut, name or rut) for rut, name in rows), key=lambda row: row[1].lower())

    def queryset(self, request: HttpRequest, queryset: QuerySet[Invoice]) -> QuerySet[Invoice]:
        return queryset.filter(issuer_rut=self.value()) if self.value() else queryset


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    change_form_template = "admin/invoices/invoice/change_form.html"
    list_display = (
        "id",
        "status",
        "short_date",
        "issuer_name",
        "document_type",
        "full_number",
        "currency_code",
        "total",
        "issue_count",
        "uploaded_by",
    )
    list_display_links = ("id", "issuer_name")
    list_filter = ("status", MonthFilter, IssuerFilter, "currency")
    list_select_related = ("uploaded_by",)
    list_per_page = 50
    search_fields = ("issuer_name", "issuer_rut", "number")
    readonly_fields = ("status", "issues", "duplicate_of", "uploaded_by", "created_at")
    fieldsets = (
        (None, {"fields": ("status", "issues", "duplicate_of", ("uploaded_by", "created_at"))}),
        (
            "Comprobante",
            {"fields": ("document_type", ("series", "number"), "issue_date", "payment_method")},
        ),
        ("Emisor y receptor", {"fields": (("issuer_rut", "issuer_name"), "recipient_rut")}),
        (
            "Importes",
            {"fields": ("currency", "subtotal", ("vat_basic", "vat_minimum"), "exempt", "total")},
        ),
        ("Otros", {"fields": ("notes",)}),
    )
    inlines = (InvoiceLineInline, ExtractionInline, AuditLogInline)
    actions = ("confirm_selected", "export_selected")

    # --- access: same rules as the bot and the API ---

    def get_queryset(self, request: HttpRequest) -> QuerySet[Invoice]:
        return Invoice.objects.visible_to(_user(request))

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False  # invoices arrive with a file, through the bot or the API

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Invoice | None = None) -> bool:
        if not super().has_change_permission(request, obj):
            return False
        return obj is None or can_edit(_user(request), obj)

    def has_review_permission(self, request: HttpRequest) -> bool:
        return _user(request).has_perm("invoices.review_invoice")

    def has_export_permission(self, request: HttpRequest) -> bool:
        return _user(request).has_perm("invoices.export_invoice")

    # --- columns ---

    @admin.display(description="número", ordering="number")
    def full_number(self, obj: Invoice) -> str:
        return f"{obj.series} {obj.number}".strip() or "-"

    @admin.display(description="emisión", ordering="issue_date")
    def short_date(self, obj: Invoice) -> str:
        return obj.issue_date.strftime("%d/%m/%Y") if obj.issue_date else "-"

    @admin.display(description="moneda", ordering="currency")
    def currency_code(self, obj: Invoice) -> str:
        return obj.currency or "-"

    @admin.display(description="problemas")
    def issue_count(self, obj: Invoice) -> str:
        return str(len(obj.validation_issues) or "")

    @admin.display(description="problemas")
    def issues(self, obj: Invoice) -> str:
        if not obj.validation_issues:
            return "Ninguno"
        return format_html(
            '<ul class="invoice-issues">{}</ul>',
            format_html_join(
                "",
                "<li>{} {}</li>",
                (
                    ("⛔" if i["severity"] == "error" else "⚠️", i["message"])
                    for i in obj.validation_issues
                ),
            ),
        )

    # --- views ---

    def get_urls(self) -> list[URLPattern]:
        return [
            path(
                "<int:pk>/image/",
                self.admin_site.admin_view(self.image_view),
                name="invoices_invoice_image",
            ),
            *super().get_urls(),
        ]

    def image_view(self, request: HttpRequest, pk: int) -> HttpResponseBase:
        invoice = self.get_queryset(request).filter(pk=pk).first()
        if invoice is None:
            raise Http404
        return invoice_file_response(request, invoice)

    def render_change_form(
        self, request: HttpRequest, context: dict[str, Any], *args: Any, **kwargs: Any
    ) -> HttpResponse:
        obj: Invoice | None = kwargs.get("obj")
        if obj is not None:
            reviewable = self.has_review_permission(request)
            context |= {
                "invoice_image_url": reverse("admin:invoices_invoice_image", args=[obj.pk]),
                "invoice_is_pdf": obj.content_type == "application/pdf",
                "show_confirm": reviewable and obj.status == Invoice.Status.NEEDS_REVIEW,
                "show_reject": reviewable
                and obj.status in (Invoice.Status.NEEDS_REVIEW, Invoice.Status.CONFIRMED),
            }
        return super().render_change_form(request, context, *args, **kwargs)

    # --- changes go through the services, which validate and audit ---

    def save_model(
        self, request: HttpRequest, obj: Invoice, form: "forms.ModelForm[Invoice]", change: bool
    ) -> None:
        changes = {f: form.cleaned_data[f] for f in form.changed_data if f in Invoice.DATA_FIELDS}
        request._invoice_saved = False  # type: ignore[attr-defined]
        try:
            if changes:
                update_invoice(obj.pk, user=_user(request), changes=changes)
            if "_confirm" in request.POST:
                confirm_invoice(obj.pk, user=_user(request))
            elif "_reject" in request.POST:
                reject_invoice(obj.pk, user=_user(request))
            request._invoice_saved = True  # type: ignore[attr-defined]
        except InvoiceError as exc:
            self.message_user(request, str(exc), messages.ERROR)

    def log_change(self, request: HttpRequest, obj: Any, message: Any) -> Any:
        if getattr(request, "_invoice_saved", True):
            return super().log_change(request, obj, message)
        return None

    def response_change(self, request: HttpRequest, obj: Invoice) -> HttpResponse:
        if not getattr(request, "_invoice_saved", True):
            return HttpResponseRedirect(request.path)
        return super().response_change(request, obj)

    # --- bulk actions ---

    @admin.action(description="Confirmar las seleccionadas", permissions=["review"])
    def confirm_selected(self, request: HttpRequest, queryset: QuerySet[Invoice]) -> None:
        confirmed = 0
        for invoice in queryset.order_by("pk"):
            if invoice.errors:
                self.message_user(
                    request,
                    f"#{invoice.pk}: tiene problemas, confirmala desde su ficha.",
                    messages.WARNING,
                )
                continue
            try:
                confirm_invoice(invoice.pk, user=_user(request))
                confirmed += 1
            except InvoiceError as exc:
                self.message_user(request, f"#{invoice.pk}: {exc}", messages.WARNING)
        if confirmed:
            self.message_user(request, f"Facturas confirmadas: {confirmed}.", messages.SUCCESS)

    @admin.action(description="Exportar a CSV las seleccionadas", permissions=["export"])
    def export_selected(
        self, request: HttpRequest, queryset: QuerySet[Invoice]
    ) -> HttpResponse | None:
        invoices = list(
            queryset.filter(status=Invoice.Status.CONFIRMED).order_by("issue_date", "pk")
        )
        if not invoices:
            self.message_user(
                request, "Solo se exportan facturas confirmadas; no hay ninguna.", messages.WARNING
            )
            return None
        response = HttpResponse(build_csv(invoices), content_type="text/csv; charset=utf-8")
        name = f"facturas-seleccion-{timezone.localdate():%Y%m%d}.csv"
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(AuditLog)
class AuditLogAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "invoice", "actor", "action")
    list_filter = ("action",)
    list_select_related = ("invoice", "actor")


@admin.register(Extraction)
class ExtractionAdmin(ReadOnlyAdmin):
    list_display = (
        "created_at",
        "invoice",
        "attempt",
        "provider",
        "model",
        "duration_ms",
        "estimated_cost_usd",
    )
    list_filter = ("provider", "model", "prompt_version")
    list_select_related = ("invoice",)
