"""One-time deep links that bind a Telegram account to a Django user."""

import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import User


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_link_token(user: User) -> str:
    """Return a new token, replacing any previous one. Only its hash is stored."""
    token = secrets.token_urlsafe(24)
    user.telegram_link_token_hash = _hash(token)
    user.telegram_link_expires_at = timezone.now() + timedelta(
        hours=settings.TELEGRAM_LINK_TTL_HOURS
    )
    user.save(update_fields=["telegram_link_token_hash", "telegram_link_expires_at"])
    return token


def link_url(token: str) -> str:
    return f"https://t.me/{settings.TELEGRAM_BOT_USERNAME}?start={token}"


def redeem_link_token(token: str, telegram_user_id: int) -> User | None:
    """Link the account and burn the token. None if invalid, expired or id already taken."""
    if not token:
        return None
    try:
        with transaction.atomic():
            user = (
                User.objects.select_for_update()
                .filter(
                    telegram_link_token_hash=_hash(token),
                    telegram_link_expires_at__gt=timezone.now(),
                    is_active=True,
                )
                .first()
            )
            if user is None:
                return None
            user.telegram_user_id = telegram_user_id
            user.telegram_link_token_hash = ""
            user.telegram_link_expires_at = None
            user.save(
                update_fields=[
                    "telegram_user_id",
                    "telegram_link_token_hash",
                    "telegram_link_expires_at",
                ]
            )
            return user
    except IntegrityError:
        return None


def user_for_telegram_id(telegram_user_id: int) -> User | None:
    return User.objects.filter(telegram_user_id=telegram_user_id, is_active=True).first()
