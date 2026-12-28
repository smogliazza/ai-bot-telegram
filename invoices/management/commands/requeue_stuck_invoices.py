from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from extraction.tasks import process_invoice
from invoices.models import Invoice


class Command(BaseCommand):
    help = "Queue again invoices whose task was lost (broker wiped, worker killed). Safe to repeat."

    def handle(self, *args: Any, **options: Any) -> None:
        limit = timezone.now() - timedelta(seconds=settings.INVOICE_PROCESSING_LEASE_SECONDS)
        stuck = Invoice.objects.filter(
            Q(status=Invoice.Status.RECEIVED, updated_at__lt=limit)
            | Q(status=Invoice.Status.PROCESSING, processing_started_at__lt=limit)
        )
        ids = list(stuck.values_list("pk", flat=True))
        for invoice_id in ids:
            process_invoice.delay(invoice_id)
        self.stdout.write(f"Requeued: {len(ids)}")
