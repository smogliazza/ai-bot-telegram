"""Roles are plain Django groups; permissions are synced after every migrate."""

from typing import Any

from django.contrib.auth.models import Group, Permission

SOCIO = "socio"
ADMINISTRACION = "administración"
CONTADOR = "contador"

ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    SOCIO: ("view_invoice", "add_invoice", "change_invoice"),
    ADMINISTRACION: (
        "view_invoice",
        "add_invoice",
        "change_invoice",
        "view_invoiceline",
        "view_all_invoices",
        "review_invoice",
        "export_invoice",
        "view_auditlog",
        "view_extraction",
    ),
    CONTADOR: ("view_invoice", "view_invoiceline", "view_all_invoices", "export_invoice"),
}


def sync_roles(**_: Any) -> None:
    for role, codenames in ROLE_PERMISSIONS.items():
        group, _created = Group.objects.get_or_create(name=role)
        group.permissions.add(
            *Permission.objects.filter(
                content_type__app_label__in=("invoices", "extraction"), codename__in=codenames
            )
        )
