import logging
from typing import Any

from celery import shared_task

from extraction.providers import get_provider
from extraction.providers.base import ProviderError, TransientProviderError
from extraction.service import extract_invoice
from invoices.models import Invoice
from invoices.services import claim_for_processing, mark_extraction_failed, release_claim

logger = logging.getLogger(__name__)

RETRY_DELAYS = (30, 120, 600)


@shared_task(bind=True, max_retries=len(RETRY_DELAYS))
def process_invoice(self: Any, invoice_id: int) -> None:
    invoice = claim_for_processing(invoice_id)
    if invoice is None:
        logger.info("invoice already handled", extra={"invoice_id": invoice_id})
        return
    finished: Invoice | None
    try:
        finished = extract_invoice(invoice, get_provider())
    except TransientProviderError as exc:
        if self.request.retries < self.max_retries:
            release_claim(invoice_id)
            raise self.retry(countdown=RETRY_DELAYS[self.request.retries], exc=exc) from exc
        finished = mark_extraction_failed(invoice_id)
    except ProviderError as exc:
        logger.error(
            "provider rejected the request",
            extra={"invoice_id": invoice_id, "error_type": str(exc)},
        )
        finished = mark_extraction_failed(invoice_id)
    except Exception:  # includes SoftTimeLimitExceeded
        # A bug or an unreadable file must not leave the invoice stuck in `processing`.
        logger.exception("extraction crashed", extra={"invoice_id": invoice_id})
        finished = mark_extraction_failed(invoice_id)
    if finished is not None:
        from bot.tasks import notify_invoice_processed

        notify_invoice_processed.delay(finished.pk)
