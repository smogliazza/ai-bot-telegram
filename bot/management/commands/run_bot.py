from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from telegram import Update
from telegram.ext import Application, ContextTypes, TypeHandler

from bot.management.commands.set_webhook import ALLOWED_UPDATES
from bot.tasks import process_update


async def _forward(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await sync_to_async(process_update.apply_async)(
        args=[update.to_dict()], argsrepr="(<redacted>,)"
    )


class Command(BaseCommand):
    help = "Poll Telegram (development only). Removes any webhook set for this bot."

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError("Polling is for development; production uses the webhook")
        if not settings.TELEGRAM_BOT_TOKEN:
            raise CommandError("TELEGRAM_BOT_TOKEN is not set")
        base = settings.TELEGRAM_API_BASE_URL.rstrip("/")
        application = (
            Application.builder()
            .token(settings.TELEGRAM_BOT_TOKEN)
            .base_url(f"{base}/bot")
            .base_file_url(f"{base}/file/bot")
            .build()
        )
        application.add_handler(TypeHandler(Update, _forward))
        self.stdout.write("Polling. Ctrl+C to stop.")
        application.run_polling(allowed_updates=ALLOWED_UPDATES)
