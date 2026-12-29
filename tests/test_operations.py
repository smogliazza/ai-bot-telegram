import json
import logging
import os
import subprocess
import sys
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.core.management import CommandError, call_command
from django.test import Client
from django.utils import timezone

from accounts.models import User
from config.logging import JsonFormatter
from invoices.models import Invoice
from invoices.services import submit_invoice
from tests.conftest import CLEAN, SetProvider, image


def test_liveness_needs_nothing(client: Client) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}


@pytest.mark.django_db
def test_readiness(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("config.health._check_broker", lambda: None)
    assert client.get("/readyz").status_code == 200

    def broken() -> None:
        raise ConnectionError("redis://user:password@host")

    monkeypatch.setattr("config.health._check_broker", broken)
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "broker": "error"}
    assert "password" not in response.content.decode()


def log(message: str, *args: Any, exc: Exception | None = None, **extra: Any) -> dict[str, Any]:
    exc_info = None
    if exc is not None:
        try:
            raise exc
        except Exception:
            exc_info = sys.exc_info()
    record = logging.LogRecord("x", logging.ERROR, "f.py", 1, message, args, exc_info)
    record.__dict__.update(extra)
    result: dict[str, Any] = json.loads(JsonFormatter().format(record))
    return result


def test_logs_only_carry_allowed_extras() -> None:
    line = log("hola", invoice_id=5, total="1220.00")
    assert (line["message"], line["invoice_id"]) == ("hola", 5)
    assert "total" not in line


def test_logs_never_carry_exception_text() -> None:
    exc = ValueError("Key (issuer_rut)=(211003420017) already exists")
    line = log("Task raised unexpected: %r\n%s", exc, "Traceback", exc=exc)
    assert "211003420017" not in json.dumps(line)
    assert line["exception"][0]["type"] == "ValueError"


def test_requeue_stuck_invoices(socio: User, provider: SetProvider) -> None:
    provider(CLEAN)
    stuck = submit_invoice(user=socio, content=image("a")).invoice
    fresh = submit_invoice(user=socio, content=image("b")).invoice
    Invoice.objects.filter(pk=stuck.pk).update(updated_at=timezone.now() - timedelta(hours=1))
    out = StringIO()
    call_command("requeue_stuck_invoices", stdout=out)
    assert "Requeued: 1" in out.getvalue()
    stuck.refresh_from_db()
    fresh.refresh_from_db()
    assert (stuck.status, fresh.status) == ("needs_review", "received")


@pytest.mark.django_db
def test_demo_users_only_in_development(settings: Any) -> None:
    settings.DEV_SEED_ENABLED = False
    with pytest.raises(CommandError):
        call_command("seed_demo")
    settings.DEV_SEED_ENABLED = True
    call_command("seed_demo", telegram_id=42, stdout=StringIO())
    call_command("seed_demo", stdout=StringIO())
    assert User.objects.get(username="socio").telegram_user_id == 42
    assert User.objects.get(username="contador").has_perm("invoices.export_invoice")


PROD_ENV = {
    "DJANGO_SETTINGS_MODULE": "config.settings.prod",
    "DJANGO_SECRET_KEY": "x" * 30 + "0123456789abcdefghijklmnopqrstuvwxyz",
    "DJANGO_ALLOWED_HOSTS": "facturas.example.com",
    "DATABASE_URL": "postgres://user:p%40ss@db:5433/name",
    "REDIS_URL": "redis://redis:6379/0",
    "TELEGRAM_BOT_TOKEN": "1:x",
    "TELEGRAM_WEBHOOK_SECRET": "secret",
    "EXTRACTION_PROVIDER": "claude",
    "ANTHROPIC_API_KEY": "key",
}


def run_with_env(env: dict[str, str], code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", f"import django; django.setup(); {code}"],
        env={"PATH": os.environ["PATH"], **env},
        cwd=django_settings.BASE_DIR,
        capture_output=True,
        text=True,
        check=False,
    )


def test_production_settings_load() -> None:
    code = "from django.conf import settings as s; d = s.DATABASES['default']; "
    result = run_with_env(PROD_ENV, code + "print(d['PASSWORD'], d['PORT'], s.DEBUG)")
    assert result.stdout.split() == ["p@ss", "5433", "False"], result.stderr


@pytest.mark.parametrize("name", [n for n in PROD_ENV if n != "DJANGO_SETTINGS_MODULE"])
def test_production_refuses_to_start_with_missing_settings(name: str) -> None:
    result = run_with_env({k: v for k, v in PROD_ENV.items() if k != name}, "")
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
