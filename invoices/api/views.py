from typing import Any, cast

from django.conf import settings
from django.db.models import QuerySet
from django.http.response import HttpResponseBase
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.renderers import BaseRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from invoices.api.serializers import InvoiceSerializer, InvoiceUploadSerializer
from invoices.exports import (
    InvalidMonth,
    build_csv,
    confirmed_for_month,
    export_filename,
    parse_month,
)
from invoices.files import invoice_file_response
from invoices.models import Invoice
from invoices.services import (
    DuplicateInvoice,
    InvoiceError,
    NotAllowed,
    confirm_invoice,
    reject_invoice,
    submit_invoice,
    update_invoice,
)


class CanViewInvoices(BasePermission):
    def has_permission(self, request: Request, view: APIView) -> bool:
        return bool(request.user and request.user.has_perm("invoices.view_invoice"))


class CanExport(BasePermission):
    def has_permission(self, request: Request, view: APIView) -> bool:
        return bool(request.user and request.user.has_perm("invoices.export_invoice"))


class CsvRenderer(BaseRenderer):
    media_type = "text/csv"
    format = "csv"
    charset = "utf-8"

    def render(self, data: Any, *args: Any, **kwargs: Any) -> bytes:
        return data if isinstance(data, bytes) else str(data).encode()


class ServiceError(APIException):
    """Translate a domain error into an HTTP status."""

    def __init__(self, exc: InvoiceError) -> None:
        super().__init__(str(exc))
        if isinstance(exc, NotAllowed):
            self.status_code = status.HTTP_403_FORBIDDEN
        elif isinstance(exc, DuplicateInvoice):
            self.status_code = status.HTTP_409_CONFLICT
        else:
            self.status_code = status.HTTP_400_BAD_REQUEST


MONTH_PARAMETER = OpenApiParameter("month", str, description="Issue month, YYYY-MM")


@extend_schema_view(
    list=extend_schema(
        parameters=[
            MONTH_PARAMETER,
            OpenApiParameter("status", str, enum=Invoice.Status.values),
            OpenApiParameter("issuer_rut", str),
            OpenApiParameter("currency", str, enum=Invoice.Currency.values),
        ]
    ),
    destroy=extend_schema(description="Discard the invoice. The record and its image are kept."),
)
class InvoiceViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet[Invoice],
):
    queryset = Invoice.objects.none()  # real one in get_queryset
    serializer_class = InvoiceSerializer
    permission_classes = [CanViewInvoices]
    lookup_value_regex = r"\d{1,18}"

    @property
    def _user(self) -> User:
        return cast(User, self.request.user)

    def get_queryset(self) -> QuerySet[Invoice]:
        queryset = Invoice.objects.visible_to(self._user).prefetch_related("lines")
        if self.action != "list":
            return queryset
        params = self.request.query_params
        if month := params.get("month"):
            try:
                queryset = queryset.in_month(*parse_month(month))
            except InvalidMonth as exc:
                raise ValidationError({"month": str(exc)}) from exc
        for name, allowed in (
            ("status", Invoice.Status.values),
            ("currency", Invoice.Currency.values),
            ("issuer_rut", None),
        ):
            value = params.get(name)
            if value and allowed is not None and value not in allowed:
                raise ValidationError({name: "Valor inválido."})
            if value:
                queryset = queryset.filter(**{name: value.replace("\x00", "")})
        return queryset

    @extend_schema(
        request={"multipart/form-data": InvoiceUploadSerializer},
        responses={
            202: InvoiceSerializer,
            409: OpenApiResponse(description="The same image was already uploaded"),
        },
        description="Upload an image. Extraction runs in the background: poll the invoice.",
    )
    def create(self, request: Request) -> Response:
        serializer = InvoiceUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data["image"]
        if upload.size > max(settings.INVOICE_MAX_PDF_BYTES, settings.INVOICE_MAX_IMAGE_BYTES):
            raise ValidationError({"image": "El archivo es demasiado grande."})
        try:
            submission = submit_invoice(user=self._user, content=upload.read())
        except InvoiceError as exc:
            raise ServiceError(exc) from exc
        if submission.outcome == "duplicate":
            raise ServiceError(
                DuplicateInvoice(
                    submission.invoice, f"Esa imagen ya estaba cargada: #{submission.invoice.pk}."
                )
            )
        submission.invoice.refresh_from_db()
        return Response(InvoiceSerializer(submission.invoice).data, status=status.HTTP_202_ACCEPTED)

    def get_parsers(self) -> list[Any]:
        request = getattr(self, "request", None)
        if request is not None and request.method == "POST" and self.kwargs.get("pk") is None:
            return [MultiPartParser()]
        return super().get_parsers()

    def partial_update(self, request: Request, pk: str) -> Response:
        invoice = self.get_object()
        serializer = self.get_serializer(invoice, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        try:
            invoice = update_invoice(
                invoice.pk, user=self._user, changes=dict(serializer.validated_data)
            )
        except InvoiceError as exc:
            raise ServiceError(exc) from exc
        return Response(self.get_serializer(invoice).data)

    def destroy(self, request: Request, pk: str) -> Response:
        try:
            reject_invoice(self.get_object().pk, user=self._user)
        except InvoiceError as exc:
            raise ServiceError(exc) from exc
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(request=None, responses=InvoiceSerializer)
    @action(detail=True, methods=["post"])
    def confirm(self, request: Request, pk: str) -> Response:
        try:
            invoice = confirm_invoice(self.get_object().pk, user=self._user)
        except InvoiceError as exc:
            raise ServiceError(exc) from exc
        return Response(self.get_serializer(invoice).data)

    @extend_schema(responses={(200, "application/octet-stream"): OpenApiTypes.BINARY})
    @action(detail=True, methods=["get"])
    def image(self, request: Request, pk: str) -> HttpResponseBase:
        return invoice_file_response(request._request, self.get_object())

    @extend_schema(
        parameters=[
            OpenApiParameter("month", str, required=True, description="Issue month, YYYY-MM"),
            OpenApiParameter("format", str, enum=["csv"]),
            OpenApiParameter(
                "totals", bool, description="Totals per currency at the end", default=True
            ),
        ],
        responses={(200, "text/csv"): OpenApiTypes.BINARY},
        filters=False,
    )
    @action(
        detail=False,
        methods=["get"],
        permission_classes=[CanViewInvoices, CanExport],
        renderer_classes=[CsvRenderer],
        pagination_class=None,
    )
    def export(self, request: Request) -> Response:
        month = request.query_params.get("month", "")
        try:
            invoices = confirmed_for_month(self._user, month)
            filename = export_filename(month)
        except InvalidMonth as exc:
            raise ValidationError(str(exc)) from exc
        totals = request.query_params.get("totals", "true").lower() not in ("false", "0")
        return Response(
            build_csv(invoices, include_totals=totals),
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
