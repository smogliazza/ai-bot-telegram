"""Handle one Telegram update. Shared by the webhook (through Celery) and local polling."""

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.utils import timezone
from telegram import CallbackQuery, Message, Update
from telegram.constants import ChatType
from telegram.error import BadRequest

from accounts.linking import redeem_link_token, user_for_telegram_id
from accounts.models import User
from bot import messages
from bot.client import Button, TelegramClient, get_client
from bot.models import PendingEdit
from bot.parsing import InvalidValue, parse_value
from invoices.exports import (
    InvalidMonth,
    build_csv,
    confirmed_for_month,
    export_filename,
    parse_month,
)
from invoices.models import Invoice
from invoices.services import (
    InvoiceError,
    NotAllowed,
    can_edit,
    confirm_invoice,
    reject_invoice,
    submit_invoice,
    update_invoice,
)

logger = logging.getLogger(__name__)

PENDING_EDIT_TTL = timedelta(hours=1)
PENDING_LIST_LIMIT = 10


def handle_update(payload: dict[str, Any], client: TelegramClient | None = None) -> None:
    update = Update.de_json(payload, None)
    client = client or get_client()
    if update.message is not None:
        _handle_message(update.message, client)
    elif update.callback_query is not None:
        _handle_callback(update.callback_query, client)


# --- messages -----------------------------------------------------------------------------


def _handle_message(message: Message, client: TelegramClient) -> None:
    sender = message.from_user
    if sender is None or sender.is_bot or message.chat.type != ChatType.PRIVATE:
        return
    text = (message.text or "").strip()
    command, _, argument = text.partition(" ")
    command = command.partition("@")[0].lower()
    argument = argument.strip()

    user = user_for_telegram_id(sender.id)
    if user is None:
        # Strangers get no answer at all, unless they bring a valid one-time token.
        if command == "/start" and (linked := redeem_link_token(argument, sender.id)):
            name = linked.get_short_name() or linked.username
            client.send_message(message.chat.id, f"Hola, {name}. Tu cuenta quedó vinculada. ✅")
            client.send_message(message.chat.id, messages.HELP)
        return

    if message.photo or message.document:
        _receive_file(message, user, client)
    elif command.startswith("/"):
        PendingEdit.objects.filter(user=user).delete()
        handler = COMMANDS.get(command)
        try:
            if handler:
                handler(message.chat.id, user, argument, client)
            else:
                client.send_message(message.chat.id, messages.UNKNOWN)
        except (InvoiceError, InvalidMonth) as exc:
            client.send_message(message.chat.id, str(exc))
    else:
        _receive_text(message, user, text, client)


def _receive_file(message: Message, user: User, client: TelegramClient) -> None:
    chat_id = message.chat.id
    attachment = message.photo[-1] if message.photo else message.document
    if attachment is None:
        return
    if not user.has_perm("invoices.add_invoice"):
        client.send_message(chat_id, "No tenés permiso para subir facturas.")
        return
    too_big = "El archivo es demasiado grande."
    if (attachment.file_size or 0) > settings.INVOICE_MAX_PDF_BYTES:
        client.send_message(chat_id, too_big)
        return
    # Sent before storing, so it always arrives before the result.
    client.send_message(chat_id, messages.RECEIVED, reply_to=message.message_id)
    try:
        content = client.download(attachment.file_id)
    except BadRequest:
        client.send_message(chat_id, "No pude descargar el archivo. Probá mandarlo de nuevo.")
        return
    try:
        submission = submit_invoice(
            user=user, content=content, chat_id=chat_id, message_id=message.message_id
        )
    except InvoiceError as exc:
        client.send_message(chat_id, str(exc))
        return
    if submission.outcome == "duplicate":
        existing = submission.invoice
        visible = Invoice.objects.visible_to(user).filter(pk=existing.pk).exists()
        status = f" ({existing.get_status_display()})" if visible else ""
        keyboard = [[Button("Ver", f"show:{existing.pk}")]] if visible else None
        client.send_message(
            chat_id,
            f"Esa imagen ya estaba cargada: factura #{existing.pk}{status}. "
            "No la registré de nuevo.",
            keyboard,
        )


def _receive_text(message: Message, user: User, text: str, client: TelegramClient) -> None:
    chat_id = message.chat.id
    pending = (
        PendingEdit.objects.filter(user=user, created_at__gt=timezone.now() - PENDING_EDIT_TTL)
        .select_related("invoice")
        .first()
    )
    if pending is None or not text:
        client.send_message(chat_id, messages.UNKNOWN)
        return
    try:
        value = parse_value(pending.field, text)
    except InvalidValue as exc:
        client.send_message(chat_id, f"{exc}\nProbá de nuevo o usá /cancelar.")
        return
    invoice_id = pending.invoice_id
    try:
        invoice = update_invoice(invoice_id, user=user, changes={pending.field: value})
    except NotAllowed as exc:
        pending.delete()
        client.send_message(chat_id, str(exc))
        return
    except InvoiceError as exc:
        client.send_message(chat_id, f"{exc}\nNo cambié nada. Probá de nuevo o usá /cancelar.")
        return
    pending.delete()
    client.send_message(
        chat_id, messages.invoice_summary(invoice), messages.invoice_keyboard(invoice, user)
    )


# --- commands -----------------------------------------------------------------------------


def _help(chat_id: int, user: User, argument: str, client: TelegramClient) -> None:
    client.send_message(chat_id, messages.HELP)


def _cancel(chat_id: int, user: User, argument: str, client: TelegramClient) -> None:
    client.send_message(chat_id, "Listo, no quedó ninguna corrección pendiente.")


def _month_or_current(argument: str) -> str:
    return argument or timezone.localdate().strftime("%Y-%m")


def _month(chat_id: int, user: User, argument: str, client: TelegramClient) -> None:
    month = _month_or_current(argument)
    invoices = Invoice.objects.visible_to(user).in_month(*parse_month(month))
    client.send_message(chat_id, messages.month_summary(invoices, month))


def _export(chat_id: int, user: User, argument: str, client: TelegramClient) -> None:
    if not user.has_perm("invoices.export_invoice"):
        raise NotAllowed("No tenés permiso para exportar.")
    month = _month_or_current(argument)
    invoices = list(confirmed_for_month(user, month))
    if not invoices:
        client.send_message(chat_id, f"No hay facturas confirmadas de {month}.")
        return
    caption = f"Facturas confirmadas de {month}: {len(invoices)}"
    waiting = Invoice.objects.visible_to(user).in_month(*parse_month(month)).pending().count()
    if waiting:
        caption += f"\n⚠️ Quedan {waiting} por revisar, no incluidas."
    client.send_document(chat_id, build_csv(invoices), export_filename(month), caption)


def _pending(chat_id: int, user: User, argument: str, client: TelegramClient) -> None:
    pending = Invoice.objects.visible_to(user).pending().order_by("created_at", "pk")
    count = pending.count()
    if not count:
        client.send_message(chat_id, "No hay facturas por revisar. 🎉")
        return
    keyboard = []
    for invoice in pending[:PENDING_LIST_LIMIT]:
        name = invoice.issuer_name or "Sin emisor"
        total = "" if invoice.total is None else f" · {messages.format_amount(invoice.total)}"
        mark = "⛔ " if invoice.errors else ""
        keyboard.append([Button(f"{mark}#{invoice.pk} {name[:30]}{total}", f"show:{invoice.pk}")])
    text = f"Por revisar: {count}"
    if count > PENDING_LIST_LIMIT:
        text += f" (muestro las {PENDING_LIST_LIMIT} más antiguas)"
    client.send_message(chat_id, text, keyboard)


COMMANDS: dict[str, Callable[[int, User, str, TelegramClient], None]] = {
    "/start": _help,
    "/ayuda": _help,
    "/help": _help,
    "/cancelar": _cancel,
    "/mes": _month,
    "/exportar": _export,
    "/pendientes": _pending,
}


# --- buttons ------------------------------------------------------------------------------


def _handle_callback(query: CallbackQuery, client: TelegramClient) -> None:
    user = user_for_telegram_id(query.from_user.id)
    message = query.message
    if user is None or message is None or message.chat.type != ChatType.PRIVATE:
        return
    action, _, rest = (query.data or "").partition(":")
    raw_id, _, field = rest.partition(":")
    # Callback data comes from the client: look the invoice up within what the user may see.
    invoice = (
        Invoice.objects.visible_to(user).filter(pk=int(raw_id)).first()
        if raw_id.isascii() and raw_id.isdigit() and len(raw_id) < 19
        else None
    )
    if invoice is None:
        client.answer_callback(query.id, "No encontré esa factura.")
        return

    chat_id, message_id = message.chat.id, message.message_id
    notice = ""
    try:
        if action == "confirm":
            invoice = confirm_invoice(invoice.pk, user=user)
            notice = "Confirmada"
        elif action == "discard":
            invoice = reject_invoice(invoice.pk, user=user)
            notice = "Descartada"
        elif action in ("edit", "field"):
            if not can_edit(user, invoice):
                raise NotAllowed("No podés modificar esta factura.")
            if action == "edit":
                client.answer_callback(query.id)
                client.edit_message(
                    chat_id,
                    message_id,
                    f"Factura #{invoice.pk}: ¿qué dato querés corregir?",
                    messages.fields_keyboard(invoice),
                )
                return
            if field not in messages.LABELS:
                raise InvoiceError("Campo desconocido.")
            PendingEdit.objects.update_or_create(
                user=user, defaults={"invoice": invoice, "field": field}
            )
            client.answer_callback(query.id)
            client.send_message(
                chat_id,
                f"{messages.LABELS[field]} de la factura #{invoice.pk}\n"
                f"Valor actual: {messages.format_value(invoice, field)}\n\n"
                "Escribí el valor correcto, «-» para dejarlo vacío, o /cancelar.",
            )
            return
    except InvoiceError as exc:
        client.answer_callback(query.id, str(exc)[:200])
        invoice.refresh_from_db()
    else:
        client.answer_callback(query.id, notice)
    client.edit_message(
        chat_id,
        message_id,
        messages.invoice_summary(invoice),
        messages.invoice_keyboard(invoice, user),
    )
