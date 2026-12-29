from argparse import ArgumentParser
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from bot.client import with_bot

ALLOWED_UPDATES = ["message", "callback_query"]
MENU = [
    ("pendientes", "Facturas por revisar"),
    ("mes", "Resumen del mes"),
    ("exportar", "CSV del mes"),
    ("ayuda", "Cómo se usa"),
]


class Command(BaseCommand):
    help = "Register the webhook and the command menu in Telegram."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("base_url", help="Public HTTPS URL, e.g. https://facturas.example.com")

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.TELEGRAM_WEBHOOK_SECRET:
            raise CommandError("TELEGRAM_WEBHOOK_SECRET is not set")
        url = options["base_url"].rstrip("/") + "/telegram/webhook/"
        with_bot(
            lambda bot: bot.set_webhook(
                url,
                secret_token=settings.TELEGRAM_WEBHOOK_SECRET,
                allowed_updates=ALLOWED_UPDATES,
            )
        )
        with_bot(lambda bot: bot.set_my_commands(MENU))
        self.stdout.write(f"Webhook set: {url}")
