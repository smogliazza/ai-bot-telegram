"""Small synchronous facade over python-telegram-bot, easy to replace in tests."""

from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Protocol

from asgiref.sync import async_to_sync
from django.conf import settings
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters
from telegram.error import BadRequest
from telegram.request import HTTPXRequest


@dataclass(frozen=True)
class Button:
    text: str
    data: str


Keyboard = list[list[Button]]


class TelegramClient(Protocol):
    def send_message(
        self, chat_id: int, text: str, keyboard: Keyboard | None = None, reply_to: int | None = None
    ) -> None: ...

    def edit_message(
        self, chat_id: int, message_id: int, text: str, keyboard: Keyboard | None = None
    ) -> None: ...

    def answer_callback(self, callback_id: str, text: str = "") -> None: ...

    def send_document(self, chat_id: int, content: bytes, filename: str, caption: str) -> None: ...

    def download(self, file_id: str) -> bytes: ...


def _markup(keyboard: Keyboard | None) -> InlineKeyboardMarkup | None:
    if not keyboard:
        return None
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(b.text, callback_data=b.data) for b in row] for row in keyboard]
    )


def with_bot[T](operation: Callable[[Bot], Awaitable[T]]) -> T:
    async def run() -> T:
        base = settings.TELEGRAM_API_BASE_URL.rstrip("/")
        request = HTTPXRequest(connect_timeout=10, read_timeout=30, write_timeout=30)
        async with request:
            bot = Bot(
                settings.TELEGRAM_BOT_TOKEN,
                base_url=f"{base}/bot",
                base_file_url=f"{base}/file/bot",
                request=request,
                get_updates_request=request,
            )
            return await operation(bot)

    return async_to_sync(run)()


class PtbClient:
    def send_message(
        self, chat_id: int, text: str, keyboard: Keyboard | None = None, reply_to: int | None = None
    ) -> None:
        reply = (
            ReplyParameters(reply_to, allow_sending_without_reply=True)
            if reply_to is not None
            else None
        )
        with_bot(
            lambda bot: bot.send_message(
                chat_id, text, reply_markup=_markup(keyboard), reply_parameters=reply
            )
        )

    def edit_message(
        self, chat_id: int, message_id: int, text: str, keyboard: Keyboard | None = None
    ) -> None:
        try:
            with_bot(
                lambda bot: bot.edit_message_text(
                    text, chat_id=chat_id, message_id=message_id, reply_markup=_markup(keyboard)
                )
            )
        except BadRequest as exc:
            if "not modified" not in str(exc).lower():
                raise

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        # Too old to answer: the action itself still counts.
        with suppress(BadRequest):
            with_bot(lambda bot: bot.answer_callback_query(callback_id, text=text or None))

    def send_document(self, chat_id: int, content: bytes, filename: str, caption: str) -> None:
        with_bot(
            lambda bot: bot.send_document(chat_id, content, filename=filename, caption=caption)
        )

    def download(self, file_id: str) -> bytes:
        async def fetch(bot: Bot) -> bytes:
            file = await bot.get_file(file_id)
            return bytes(await file.download_as_bytearray())

        return with_bot(fetch)


def get_client() -> TelegramClient:
    return PtbClient()
