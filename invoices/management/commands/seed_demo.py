from argparse import ArgumentParser
from typing import Any

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from accounts.roles import ADMINISTRACION, CONTADOR, SOCIO


class Command(BaseCommand):
    help = "Create one demo user per role (development only)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--password", default="impulso-demo")
        parser.add_argument("--telegram-id", type=int, help="Your Telegram id, for demo user socio")

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEV_SEED_ENABLED:
            raise CommandError("Demo users are disabled in this environment")
        for username, role, staff in (
            ("socio", SOCIO, False),
            ("administracion", ADMINISTRACION, True),
            ("contador", CONTADOR, True),
        ):
            user, _ = User.objects.get_or_create(username=username)
            user.is_staff = staff
            user.set_password(options["password"])
            if username == "socio" and options["telegram_id"]:
                user.telegram_user_id = options["telegram_id"]
            user.save()
            user.groups.set([Group.objects.get(name=role)])
        admin, _ = User.objects.get_or_create(username="admin")
        admin.is_staff = admin.is_superuser = True
        admin.set_password(options["password"])
        admin.save()
        self.stdout.write("Users: admin, administracion, contador, socio")
