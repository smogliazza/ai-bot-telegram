from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import Group

from accounts.models import User
from accounts.roles import ADMINISTRACION, CONTADOR, SOCIO
from bot.client import Keyboard
from config.celery import app as celery_app
from extraction.providers.fake import FakeProvider, to_wire

FIXTURES = Path(settings.BASE_DIR) / "fixtures" / "invoices"
PNG = b"\x89PNG\r\n\x1a\n"

# RUT 211003420017 is the documented example of a valid number, not taken from an invoice.
CLEAN: dict[str, Any] = {
    "document_type": "e_factura",
    "series": "A",
    "number": "1001",
    "issue_date": "2026-11-10",
    "issuer_rut": "211003420017",
    "issuer_name": "Proveedor de Prueba",
    "currency": "UYU",
    "subtotal": "1000.00",
    "vat_basic": "220.00",
    "total": "1220.00",
}


def image(seed: str = "a") -> bytes:
    return PNG + seed.encode()


def _user(username: str, role: str, telegram_id: int, staff: bool = False) -> User:
    user = User.objects.create_user(
        username, password="x", telegram_user_id=telegram_id, is_staff=staff
    )
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture
def socio(db: None) -> User:
    return _user("socio", SOCIO, 101)


@pytest.fixture
def other_socio(db: None) -> User:
    return _user("otro", SOCIO, 102)


@pytest.fixture
def administracion(db: None) -> User:
    return _user("administracion", ADMINISTRACION, 201, staff=True)


@pytest.fixture
def contador(db: None) -> User:
    return _user("contador", CONTADOR, 301, staff=True)


@dataclass
class FakeTelegram:
    """Records what the bot would have sent."""

    files: dict[str, bytes] = field(default_factory=dict)
    sent: list[dict[str, Any]] = field(default_factory=list)
    edits: list[dict[str, Any]] = field(default_factory=list)
    callbacks: list[str] = field(default_factory=list)
    documents: list[dict[str, Any]] = field(default_factory=list)

    def send_message(
        self, chat_id: int, text: str, keyboard: Keyboard | None = None, reply_to: int | None = None
    ) -> None:
        self.sent.append({"chat_id": chat_id, "text": text, "keyboard": keyboard or []})

    def edit_message(
        self, chat_id: int, message_id: int, text: str, keyboard: Keyboard | None = None
    ) -> None:
        self.edits.append({"text": text, "keyboard": keyboard or []})

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.callbacks.append(text)

    def send_document(self, chat_id: int, content: bytes, filename: str, caption: str) -> None:
        self.documents.append({"content": content, "filename": filename, "caption": caption})

    def download(self, file_id: str) -> bytes:
        return self.files[file_id]

    @property
    def last(self) -> dict[str, Any]:
        return self.sent[-1]


def buttons(message: dict[str, Any]) -> list[str]:
    return [b.data for row in message["keyboard"] for b in row]


@pytest.fixture(autouse=True)
def telegram(monkeypatch: pytest.MonkeyPatch) -> FakeTelegram:
    fake = FakeTelegram()
    monkeypatch.setattr("bot.dispatch.get_client", lambda: fake)
    monkeypatch.setattr("bot.tasks.get_client", lambda: fake)
    return fake


@pytest.fixture
def eager_retries() -> Iterator[None]:
    """Run Celery retries immediately instead of raising `Retry`."""
    celery_app.conf.task_eager_propagates = False
    yield
    celery_app.conf.task_eager_propagates = True


SetProvider = Callable[..., FakeProvider]


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> SetProvider:
    """provider({...}, "not json", SomeError()) queues one answer per call."""

    def configure(*answers: dict[str, Any] | str | Exception) -> FakeProvider:
        fake = FakeProvider([to_wire(a) if isinstance(a, dict) else a for a in answers])
        monkeypatch.setattr("extraction.tasks.get_provider", lambda: fake)
        return fake

    return configure
