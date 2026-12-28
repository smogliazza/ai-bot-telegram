from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    telegram_user_id = models.BigIntegerField(
        "ID de Telegram", null=True, blank=True, unique=True, help_text="Vacío: sin vincular."
    )
    telegram_link_token_hash = models.CharField(max_length=64, blank=True, editable=False)
    telegram_link_expires_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta(AbstractUser.Meta):
        verbose_name = "usuario"
        verbose_name_plural = "usuarios"
