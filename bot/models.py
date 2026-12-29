from django.conf import settings
from django.db import models

from invoices.models import Invoice


class PendingEdit(models.Model):
    """A correction waiting for the user to type the new value.

    Kept in the database because each update may be handled by a different worker.
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE)
    field = models.CharField(max_length=30)
    created_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Edición pendiente de factura #{self.invoice_id}"
