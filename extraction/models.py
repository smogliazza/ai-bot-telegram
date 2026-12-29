from django.db import models

from invoices.models import Invoice


class Extraction(models.Model):
    """One call to the provider, including failed ones, so cost and accuracy can be measured."""

    invoice = models.ForeignKey(
        Invoice, on_delete=models.PROTECT, related_name="extractions", verbose_name="factura"
    )
    attempt = models.PositiveSmallIntegerField("intento")
    provider = models.CharField("proveedor", max_length=30)
    model = models.CharField("modelo", max_length=100)
    prompt_version = models.CharField("versión del prompt", max_length=20)
    raw_output = models.TextField("respuesta cruda", blank=True)
    validated_output = models.JSONField("respuesta validada", null=True, blank=True)
    field_confidence = models.JSONField("confianza por campo", default=dict, blank=True)
    errors = models.JSONField("errores", default=list, blank=True)
    duration_ms = models.PositiveIntegerField("duración (ms)", default=0)
    input_tokens = models.PositiveIntegerField("tokens de entrada", default=0)
    output_tokens = models.PositiveIntegerField("tokens de salida", default=0)
    estimated_cost_usd = models.DecimalField(
        "costo estimado (USD)", max_digits=10, decimal_places=6, null=True, blank=True
    )
    created_at = models.DateTimeField("fecha", auto_now_add=True)

    class Meta:
        verbose_name = "extracción"
        verbose_name_plural = "extracciones"
        ordering = ["pk"]

    def __str__(self) -> str:
        return f"Extracción {self.attempt} de factura #{self.invoice_id}"
