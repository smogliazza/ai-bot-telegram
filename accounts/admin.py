from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.db.models import QuerySet
from django.http import HttpRequest

from accounts.linking import create_link_token, link_url
from accounts.models import User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    list_display = ("username", "first_name", "last_name", "telegram_user_id", "is_active")
    fieldsets = (
        *(DjangoUserAdmin.fieldsets or ()),
        ("Telegram", {"fields": ("telegram_user_id",)}),
    )
    actions = ["generate_telegram_link"]

    @admin.action(description="Generar enlace para vincular Telegram", permissions=["change"])
    def generate_telegram_link(self, request: HttpRequest, queryset: QuerySet[User]) -> None:
        for user in queryset:
            if user.is_superuser and not getattr(request.user, "is_superuser", False):
                self.message_user(
                    request, f"{user.username}: sin permiso para vincularlo.", messages.ERROR
                )
                continue
            url = link_url(create_link_token(user))
            self.message_user(
                request, f"{user.username}: {url} (un solo uso, vence en breve)", messages.SUCCESS
            )
