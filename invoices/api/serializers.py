from typing import Any

from rest_framework import serializers

from invoices.models import Invoice, InvoiceLine


class InvoiceLineSerializer(serializers.ModelSerializer[InvoiceLine]):
    class Meta:
        model = InvoiceLine
        fields = ("position", "description", "quantity", "unit_price", "amount")


class ValidationIssueSerializer(serializers.Serializer[Any]):
    code = serializers.CharField()
    field = serializers.CharField()
    message = serializers.CharField()
    severity = serializers.ChoiceField(choices=["error", "warning"])


class InvoiceSerializer(serializers.ModelSerializer[Invoice]):
    lines = InvoiceLineSerializer(many=True, read_only=True)
    validation_issues = ValidationIssueSerializer(many=True, read_only=True)

    class Meta:
        model = Invoice
        fields = (
            "id",
            "status",
            *Invoice.DATA_FIELDS,
            "lines",
            "validation_issues",
            "duplicate_of",
            "uploaded_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "status",
            "duplicate_of",
            "uploaded_by",
            "created_at",
            "updated_at",
        )


class InvoiceUploadSerializer(serializers.Serializer[Any]):
    image = serializers.FileField(help_text="JPG, PNG, WebP or PDF")
