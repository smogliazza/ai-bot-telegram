import logging
from typing import Any

from celery import shared_task
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter

from accounts.linking import user_for_telegram_id
from bot import messages
from bot.client import get_client
from bot.dispatch import handle_update
from invoices.models import Invoice

logger = logging.getLogger(__name__)

RETRY_DELAY = 10


def _is_transient(exc: Exception) -> bool:
    # BadRequest is a NetworkError in python-telegram-bot, but repeating it is useless.
    return isinstance(exc, NetworkError | RetryAfter) and not isinstance(exc, BadRequest)


@shared_task(bind=True, max_retries=3)
def process_update(self: Any, payload: dict[str, Any]) -> None:
    update_id = payload.get("update_id")
    try:
        handle_update(payload)
    except Exception as exc:
        if _is_transient(exc) and self.request.retries < self.max_retries:
            raise self.retry(
                countdown=RETRY_DELAY * 2**self.request.retries, argsrepr="(<redacted>,)"
            ) from None
        # Not re-raised: Celery would log the exception text, which may hold invoice values.
        logger.exception("update failed", extra={"update_id": update_id})


@shared_task(bind=True, max_retries=5)
def notify_invoice_processed(self: Any, invoice_id: int) -> None:
    invoice = Invoice.objects.select_related("uploaded_by").get(pk=invoice_id)
    if invoice.telegram_chat_id is None:
        return
    # In a private chat the chat id is the user id: this also skips deactivated accounts.
    user = user_for_telegram_id(invoice.telegram_chat_id)
    if user is None:
        return
    try:
        get_client().send_message(
            invoice.telegram_chat_id,
            messages.invoice_summary(invoice),
            messages.invoice_keyboard(invoice, user),
            reply_to=invoice.telegram_message_id,
        )
    except Forbidden:
        logger.info("user blocked the bot", extra={"invoice_id": invoice_id})
    except Exception as exc:
        if _is_transient(exc) and self.request.retries < self.max_retries:
            raise self.retry(countdown=RETRY_DELAY * 2**self.request.retries) from None
        logger.exception("notification failed", extra={"invoice_id": invoice_id})
