from django.apps import AppConfig
from django.db.models.signals import post_migrate


class InvoicesConfig(AppConfig):
    name = "invoices"
    verbose_name = "Facturas"

    def ready(self) -> None:
        from accounts.roles import sync_roles

        # Permissions of both apps must exist, so the last one to migrate completes the roles.
        for label in ("invoices", "extraction"):
            post_migrate.connect(
                sync_roles,
                sender=self.apps.get_app_config(label) if self.apps else None,
                dispatch_uid=f"sync_roles_{label}",
            )
