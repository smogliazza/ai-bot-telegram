import json
from datetime import timedelta
from decimal import Decimal
from itertools import count
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone
from telegram.error import BadRequest, NetworkError

from accounts.linking import create_link_token
from accounts.models import User
from bot.dispatch import handle_update
from bot.models import PendingEdit
from bot.parsing import InvalidValue, parse_amount, parse_value
from bot.tasks import notify_invoice_processed, process_update
from invoices.models import Invoice
from tests.conftest import CLEAN, FakeTelegram, SetProvider, buttons, image

pytestmark = pytest.mark.django_db
ids = count(1)


def message(sender: int, chat_type: str = "private", **content: Any) -> dict[str, Any]:
    n = next(ids)
    return {
        "update_id": n,
        "message": {
            "message_id": n,
            "date": 1_790_000_000,
            "chat": {"id": sender, "type": chat_type},
            "from": {"id": sender, "is_bot": False, "first_name": "X"},
            **content,
        },
    }


def photo(sender: int, file_id: str = "f") -> dict[str, Any]:
    sizes = [
        {"file_id": "thumb", "file_unique_id": "t", "width": 90, "height": 90, "file_size": 10},
        {"file_id": file_id, "file_unique_id": "u", "width": 900, "height": 900, "file_size": 999},
    ]
    return message(sender, photo=sizes)


def tap(sender: int, data: str) -> dict[str, Any]:
    n = next(ids)
    return {
        "update_id": n,
        "callback_query": {
            "id": str(n),
            "chat_instance": "1",
            "from": {"id": sender, "is_bot": False, "first_name": "X"},
            "data": data,
            "message": {
                "message_id": 1,
                "date": 1_790_000_000,
                "chat": {"id": sender, "type": "private"},
            },
        },
    }


@pytest.fixture
def send(django_capture_on_commit_callbacks: Any) -> Any:
    """Handle an update and run the Celery work it queues."""

    def _send(update: dict[str, Any]) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            handle_update(update)

    return _send


@pytest.fixture
def invoice(socio: User, telegram: FakeTelegram, provider: SetProvider, send: Any) -> Invoice:
    provider(CLEAN)
    telegram.files["f"] = image()
    send(photo(101))
    return Invoice.objects.get()


# --- webhook ---


def post(client: Client, body: Any, secret: str | None = "test-webhook-secret") -> int:
    headers = {"X-Telegram-Bot-Api-Secret-Token": secret} if secret is not None else {}
    data = body if isinstance(body, str) else json.dumps(body)
    response = client.post(
        "/telegram/webhook/", data, content_type="application/json", headers=headers
    )
    return response.status_code


@pytest.mark.parametrize("secret", [None, "", "wrong", "ñ"])
def test_webhook_rejects_bad_secrets(client: Client, socio: User, secret: str | None) -> None:
    assert post(client, message(101, text="/ayuda"), secret) == 403


def test_webhook_refuses_everything_when_no_secret_is_configured(
    client: Client, settings: Any
) -> None:
    settings.TELEGRAM_WEBHOOK_SECRET = ""
    assert post(client, {}, "") == 403


def test_webhook_handles_updates(client: Client, socio: User, telegram: FakeTelegram) -> None:
    assert post(client, message(101, text="/ayuda")) == 200
    assert "/pendientes" in telegram.last["text"]
    assert post(client, "not json") == 400
    assert post(client, "[]") == 400
    assert client.get("/telegram/webhook/").status_code == 405


# --- who may talk to the bot ---


@pytest.mark.parametrize("text", ["/start", "/start bad-token", "/mes", "hola"])
def test_strangers_get_silence(telegram: FakeTelegram, text: str) -> None:
    handle_update(message(999, text=text))
    assert telegram.sent == []


def test_strangers_cannot_upload_or_tap(invoice: Invoice, telegram: FakeTelegram) -> None:
    before = len(telegram.sent)
    handle_update(photo(999))
    handle_update(tap(999, f"confirm:{invoice.pk}"))
    assert (len(telegram.sent), telegram.edits, telegram.callbacks) == (before, [], [])


def test_groups_and_deactivated_users_are_ignored(socio: User, telegram: FakeTelegram) -> None:
    handle_update(message(101, chat_type="group", text="/pendientes"))
    socio.is_active = False
    socio.save()
    handle_update(message(101, text="/pendientes"))
    assert telegram.sent == []


def test_link_token_works_once(socio: User, telegram: FakeTelegram) -> None:
    socio.telegram_user_id = None
    socio.save()
    token = create_link_token(socio)
    assert token not in socio.telegram_link_token_hash
    handle_update(message(555, text=f"/start {token}"))
    socio.refresh_from_db()
    assert socio.telegram_user_id == 555
    assert "vinculada" in telegram.sent[0]["text"]
    handle_update(message(666, text=f"/start {token}"))
    socio.refresh_from_db()
    assert socio.telegram_user_id == 555


def test_expired_link_token(socio: User) -> None:
    socio.telegram_user_id = None
    token = create_link_token(socio)
    socio.telegram_link_expires_at = timezone.now() - timedelta(seconds=1)
    socio.save()
    handle_update(message(555, text=f"/start {token}"))
    socio.refresh_from_db()
    assert socio.telegram_user_id is None


# --- photo → summary → decision ---


def test_photo_is_acknowledged_then_summarised(invoice: Invoice, telegram: FakeTelegram) -> None:
    ack, summary = telegram.sent
    assert "procesando" in ack["text"]
    assert "Total: 1.220,00" in summary["text"]
    assert "Fecha: 10/11/2026" in summary["text"]
    pk = invoice.pk
    assert buttons(summary) == [f"confirm:{pk}", f"edit:{pk}", f"discard:{pk}"]


def test_confirm_button(invoice: Invoice, telegram: FakeTelegram, send: Any) -> None:
    send(tap(101, f"confirm:{invoice.pk}"))
    invoice.refresh_from_db()
    assert invoice.status == "confirmed"
    assert telegram.callbacks == ["Confirmada"]
    assert buttons(telegram.edits[-1]) == []


def test_discard_button(invoice: Invoice, send: Any) -> None:
    send(tap(101, f"discard:{invoice.pk}"))
    invoice.refresh_from_db()
    assert invoice.status == "rejected"


@pytest.mark.parametrize(
    "data", ["confirm:{pk}", "discard:{pk}", "edit:{pk}", "field:{pk}:total", "show:{pk}"]
)
def test_forged_buttons_cannot_reach_other_peoples_invoices(
    invoice: Invoice, other_socio: User, telegram: FakeTelegram, data: str
) -> None:
    handle_update(tap(102, data.format(pk=invoice.pk)))
    invoice.refresh_from_db()
    assert invoice.status == "needs_review"
    assert telegram.edits == []
    assert telegram.callbacks == ["No encontré esa factura."]


@pytest.mark.parametrize("data", ["", "confirm", "confirm:x", "confirm:²", "x:" + "9" * 40])
def test_malformed_buttons(invoice: Invoice, telegram: FakeTelegram, data: str) -> None:
    handle_update(tap(101, data))
    assert telegram.callbacks == ["No encontré esa factura."]


def test_member_is_not_offered_confirm_when_there_are_errors(
    socio: User, telegram: FakeTelegram, provider: SetProvider, send: Any
) -> None:
    provider(CLEAN | {"total": "9.00"})
    telegram.files["f"] = image()
    send(photo(101))
    invoice = Invoice.objects.get()
    assert f"confirm:{invoice.pk}" not in buttons(telegram.last)
    assert "⛔" in telegram.last["text"]
    send(tap(101, f"confirm:{invoice.pk}"))  # old or forged button
    invoice.refresh_from_db()
    assert invoice.status == "needs_review"


def test_correction_flow(invoice: Invoice, telegram: FakeTelegram, send: Any) -> None:
    send(tap(101, f"edit:{invoice.pk}"))
    assert f"field:{invoice.pk}:total" in buttons(telegram.edits[-1])
    send(tap(101, f"field:{invoice.pk}:total"))
    assert "Valor actual: 1.220,00" in telegram.last["text"]
    send(message(101, text="mil"))
    assert "No entendí el importe" in telegram.last["text"]
    send(message(101, text="1.220,50"))
    invoice.refresh_from_db()
    assert invoice.total == Decimal("1220.50")
    assert "Total: 1.220,50" in telegram.last["text"]
    assert invoice.audit_log.filter(action="updated", actor__username="socio").count() == 1
    send(message(101, text="5"))  # the correction is over
    invoice.refresh_from_db()
    assert invoice.total == Decimal("1220.50")


def test_correction_can_be_cancelled_or_expire(
    invoice: Invoice, telegram: FakeTelegram, send: Any
) -> None:
    send(tap(101, f"field:{invoice.pk}:total"))
    send(message(101, text="/cancelar"))
    assert not PendingEdit.objects.exists()
    send(tap(101, f"field:{invoice.pk}:total"))
    PendingEdit.objects.update(created_at=timezone.now() - timedelta(hours=2))
    send(message(101, text="5"))
    assert telegram.last["text"].startswith("No te entendí")


# --- duplicates ---


def test_repeated_image(invoice: Invoice, telegram: FakeTelegram, send: Any) -> None:
    send(photo(101))
    assert "ya estaba cargada" in telegram.last["text"]
    assert buttons(telegram.last) == [f"show:{invoice.pk}"]
    assert Invoice.objects.count() == 1


def test_repeated_image_from_someone_else_reveals_nothing(
    invoice: Invoice, other_socio: User, telegram: FakeTelegram, send: Any
) -> None:
    send(photo(102))
    assert "ya estaba cargada" in telegram.last["text"]
    assert "Por revisar" not in telegram.last["text"]
    assert buttons(telegram.last) == []


def test_same_number_in_another_photo(
    invoice: Invoice, telegram: FakeTelegram, provider: SetProvider, send: Any
) -> None:
    provider(CLEAN)
    telegram.files["g"] = image("another photo")
    send(photo(101, "g"))
    assert f"Es la misma factura que #{invoice.pk}" in telegram.last["text"]
    duplicate = Invoice.objects.latest("pk")
    assert buttons(telegram.last) == [f"edit:{duplicate.pk}"]


def test_redelivered_update_is_harmless(
    socio: User, telegram: FakeTelegram, provider: SetProvider, send: Any
) -> None:
    fake = provider(CLEAN)
    telegram.files["f"] = image()
    update = photo(101)
    send(update)
    send(update)
    assert Invoice.objects.count() == 1
    assert len(fake.calls) == 1
    assert "ya estaba cargada" not in telegram.last["text"]


# --- files ---


def test_unsupported_and_oversized_files(socio: User, telegram: FakeTelegram, send: Any) -> None:
    telegram.files["f"] = b"GIF89a"
    document = {"file_id": "f", "file_unique_id": "u", "file_name": "x.jpg"}
    send(message(101, document=document))
    assert "Formato no soportado" in telegram.last["text"]
    send(message(101, document=document | {"file_size": 50_000_000}))
    assert "demasiado grande" in telegram.last["text"]
    assert not Invoice.objects.exists()


def test_contador_cannot_upload(contador: User, telegram: FakeTelegram, send: Any) -> None:
    send(photo(301))
    assert "No tenés permiso" in telegram.last["text"]


# --- commands ---


def test_month_command(invoice: Invoice, telegram: FakeTelegram, send: Any) -> None:
    send(tap(101, f"confirm:{invoice.pk}"))
    send(message(101, text="/mes 2026-11"))
    assert "Confirmada: 1" in telegram.last["text"]
    assert "UYU 1.220,00 (IVA 220,00)" in telegram.last["text"]
    send(message(101, text="/mes 2026-10"))
    assert telegram.last["text"] == "No hay facturas de 2026-10."
    send(message(101, text="/mes noviembre"))
    assert "Mes inválido" in telegram.last["text"]
    send(message(101, text="/mes"))
    assert timezone.localdate().strftime("%Y-%m") in telegram.last["text"]


def test_export_command(
    invoice: Invoice, contador: User, telegram: FakeTelegram, send: Any
) -> None:
    send(message(301, text="/exportar 2026-11"))
    assert "No hay facturas confirmadas" in telegram.last["text"]
    send(tap(101, f"confirm:{invoice.pk}"))
    send(message(101, text="/exportar 2026-11"))
    assert "No tenés permiso" in telegram.last["text"]
    send(message(301, text="/exportar@impulso_test_bot 2026-11"))
    (document,) = telegram.documents
    assert document["filename"] == "facturas-2026-11.csv"
    assert "Proveedor de Prueba" in document["content"].decode("utf-8-sig")


def test_pending_command_shows_only_visible_invoices(
    invoice: Invoice, other_socio: User, administracion: User, telegram: FakeTelegram, send: Any
) -> None:
    send(message(102, text="/pendientes"))
    assert "No hay facturas por revisar" in telegram.last["text"]
    send(message(201, text="/pendientes"))
    assert buttons(telegram.last) == [f"show:{invoice.pk}"]


def test_unknown_text(socio: User, telegram: FakeTelegram) -> None:
    for text in ("hola", "/nada"):
        handle_update(message(101, text=text))
        assert telegram.last["text"].startswith("No te entendí")


# --- task failures ---


def test_notification_skips_deactivated_users(
    invoice: Invoice, socio: User, telegram: FakeTelegram
) -> None:
    sent = len(telegram.sent)
    socio.is_active = False
    socio.save()
    notify_invoice_processed.delay(invoice.pk)
    assert len(telegram.sent) == sent


def test_permanent_errors_are_not_retried_and_do_not_escape(
    socio: User, telegram: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def fail(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        raise BadRequest("chat not found")

    monkeypatch.setattr(telegram, "send_message", fail)
    process_update.delay(message(101, text="/ayuda"))
    assert len(calls) == 1


@pytest.mark.usefixtures("eager_retries")
def test_network_errors_are_retried(
    socio: User, telegram: FakeTelegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def fail(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        raise NetworkError("timeout")

    monkeypatch.setattr(telegram, "send_message", fail)
    process_update.delay(message(101, text="/ayuda"))
    assert len(calls) == 4


# --- parsing ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.234,50", "1234.50"),
        ("1234,5", "1234.50"),
        ("1234.50", "1234.50"),
        ("1,234.50", "1234.50"),
        ("1.234", "1234.00"),
        ("1.234.567", "1234567.00"),
        ("$ 1.500", "1500.00"),
        ("U$S 99,90", "99.90"),
        ("0", "0.00"),
        ("-15", "-15.00"),
    ],
)
def test_parse_amount(text: str, expected: str) -> None:
    assert parse_amount(text) == Decimal(expected)


@pytest.mark.parametrize("text", ["", "abc", "1..2", "1,2,3", "12e5", "9" * 30])
def test_parse_amount_rejects(text: str) -> None:
    with pytest.raises(InvalidValue):
        parse_amount(text)


@pytest.mark.parametrize(
    ("field", "text", "expected"),
    [
        ("issue_date", "5/12/2026", "2026-12-05"),
        ("issue_date", "-", "None"),
        ("total", "-", "None"),
        ("notes", "-", ""),
        ("currency", "dólares", "USD"),
        ("currency", "$", "UYU"),
        ("document_type", "e-Ticket", "e_ticket"),
        ("issuer_rut", "21 100342 0017", "211003420017"),
    ],
)
def test_parse_value(field: str, text: str, expected: str) -> None:
    assert str(parse_value(field, text)) == expected


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("issue_date", "31/02/2026"),
        ("currency", "euros"),
        ("document_type", "remito"),
        ("issuer_rut", "123"),
        ("series", "X" * 11),
    ],
)
def test_parse_value_rejects(field: str, text: str) -> None:
    with pytest.raises(InvalidValue):
        parse_value(field, text)
