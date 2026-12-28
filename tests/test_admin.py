from typing import Any

import pytest
from django.test import Client

from accounts.models import User
from extraction.tasks import process_invoice
from invoices.models import Invoice
from invoices.services import submit_invoice
from tests.conftest import CLEAN, SetProvider, image

LIST = "/admin/invoices/invoice/"


def login(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def invoice(socio: User, provider: SetProvider) -> Invoice:
    return create(socio, provider)


def create(user: User, provider: SetProvider, seed: str = "a", **data: Any) -> Invoice:
    provider(CLEAN | data)
    invoice = submit_invoice(user=user, content=image(seed)).invoice
    process_invoice.delay(invoice.pk)
    invoice.refresh_from_db()
    return invoice


def form(invoice: Invoice, **changes: str) -> dict[str, str]:
    values = {f: getattr(invoice, f) for f in Invoice.DATA_FIELDS}
    data = {k: "" if v is None else str(v) for k, v in values.items()}
    for prefix in ("lines", "extractions", "audit_log"):
        data |= {f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0"}
    return data | changes


def test_list_and_filters(invoice: Invoice, administracion: User) -> None:
    client = login(administracion)
    page = client.get(LIST, {"month": "2026-11", "issuer": "211003420017"}).content.decode()
    assert "Proveedor de Prueba" in page
    assert "0 facturas" in client.get(LIST, {"month": "2026-12"}).content.decode()


def test_detail_shows_the_image_next_to_the_data(invoice: Invoice, administracion: User) -> None:
    client = login(administracion)
    page = client.get(f"{LIST}{invoice.pk}/change/").content.decode()
    assert f"{LIST}{invoice.pk}/image/" in page
    assert "Guardar y confirmar" in page
    response: Any = client.get(f"{LIST}{invoice.pk}/image/")
    assert b"".join(response.streaming_content) == image()
    assert response["X-Frame-Options"] == "SAMEORIGIN"


def test_edit_and_confirm_go_through_the_audited_services(
    invoice: Invoice, administracion: User
) -> None:
    response = login(administracion).post(
        f"{LIST}{invoice.pk}/change/", form(invoice, notes="revisada", _confirm="1")
    )
    assert response.status_code == 302
    invoice.refresh_from_db()
    assert (invoice.status, invoice.notes) == ("confirmed", "revisada")
    log = list(invoice.audit_log.values_list("action", "actor__username"))
    assert log[-2:] == [("updated", "administracion"), ("confirmed", "administracion")]


def test_edit_into_a_duplicate_shows_an_error(
    invoice: Invoice, socio: User, administracion: User, provider: SetProvider
) -> None:
    second = create(socio, provider, "b", number="2")
    response = login(administracion).post(
        f"{LIST}{second.pk}/change/", form(second, number="1001"), follow=True
    )
    assert f"#{invoice.pk}" in response.content.decode()
    second.refresh_from_db()
    assert second.number == "2"


def test_contador_is_read_only(invoice: Invoice, contador: User) -> None:
    client = login(contador)
    page = client.get(f"{LIST}{invoice.pk}/change/")
    assert page.status_code == 200
    assert "Guardar y confirmar" not in page.content.decode()
    assert client.post(f"{LIST}{invoice.pk}/change/", form(invoice)).status_code == 403
    client.post(LIST, {"action": "confirm_selected", "_selected_action": [invoice.pk]})
    invoice.refresh_from_db()
    assert invoice.status == "needs_review"
    assert client.get("/admin/accounts/user/").status_code == 403


def test_nobody_can_delete_or_edit_history(invoice: Invoice, admin_client: Client) -> None:
    assert admin_client.post(f"{LIST}{invoice.pk}/delete/").status_code == 403
    entry = invoice.audit_log.get(action="created")
    url = f"/admin/invoices/auditlog/{entry.pk}/"
    assert admin_client.get(f"{url}change/").status_code == 200
    assert admin_client.post(f"{url}change/", {}).status_code == 403
    assert admin_client.post(f"{url}delete/").status_code == 403


def test_bulk_confirm_skips_problems_then_export(
    invoice: Invoice, socio: User, administracion: User, provider: SetProvider
) -> None:
    broken = create(socio, provider, "b", number="2", total="1.00")
    client = login(administracion)
    selected = [invoice.pk, broken.pk]
    client.post(LIST, {"action": "confirm_selected", "_selected_action": selected})
    statuses = dict(Invoice.objects.values_list("pk", "status"))
    assert statuses == {invoice.pk: "confirmed", broken.pk: "needs_review"}
    response = client.post(LIST, {"action": "export_selected", "_selected_action": selected})
    assert response["Content-Type"].startswith("text/csv")
    assert response.content.decode("utf-8-sig").count("Proveedor de Prueba") == 1


def test_telegram_link_action(socio: User, admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/accounts/user/",
        {"action": "generate_telegram_link", "_selected_action": [socio.pk]},
        follow=True,
    )
    assert "https://t.me/impulso_test_bot?start=" in response.content.decode()
