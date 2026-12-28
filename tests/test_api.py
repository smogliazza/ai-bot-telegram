from io import StringIO
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from accounts.models import User
from extraction.tasks import process_invoice
from invoices.models import Invoice
from invoices.services import confirm_invoice, submit_invoice
from tests.conftest import CLEAN, SetProvider, image

URL = "/api/invoices/"


def api(user: User) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.get_or_create(user=user)[0]}")
    return client


@pytest.fixture
def invoice(socio: User, provider: SetProvider) -> Invoice:
    provider(CLEAN)
    created = submit_invoice(user=socio, content=image()).invoice
    process_invoice.delay(created.pk)
    created.refresh_from_db()
    return created


def upload(user: User, content: bytes) -> Any:
    return api(user).post(URL, {"image": SimpleUploadedFile("a.png", content)}, format="multipart")


def test_authentication_is_required(invoice: Invoice) -> None:
    for path in (URL, f"{URL}{invoice.pk}/", f"{URL}{invoice.pk}/image/", f"{URL}export/"):
        assert APIClient().get(path).status_code == 401


def test_user_without_a_role_sees_nothing(db: None) -> None:
    assert api(User.objects.create_user("nadie")).get(URL).status_code == 403


def test_upload(
    socio: User, contador: User, provider: SetProvider, django_capture_on_commit_callbacks: Any
) -> None:
    provider(CLEAN)
    with django_capture_on_commit_callbacks(execute=True):
        response = upload(socio, image())
    assert response.status_code == 202
    detail = api(socio).get(f"{URL}{response.data['id']}/").data
    assert (detail["status"], detail["total"]) == ("needs_review", "1220.00")
    assert upload(socio, image()).status_code == 409
    assert upload(socio, b"text").status_code == 400
    assert upload(contador, image("z")).status_code == 403
    assert api(socio).post(URL, {}, format="multipart").status_code == 400


def test_visibility_and_pagination(
    invoice: Invoice, socio: User, other_socio: User, contador: User
) -> None:
    assert api(socio).get(URL).data["count"] == 1
    assert api(contador).get(URL).data["count"] == 1
    assert api(other_socio).get(URL).data["count"] == 0
    for path in ("", "image/"):
        assert api(other_socio).get(f"{URL}{invoice.pk}/{path}").status_code == 404
    submit_invoice(user=socio, content=image("b"))
    page = api(socio).get(URL, {"page_size": 1}).data
    assert (len(page["results"]), page["count"], page["next"] is not None) == (1, 2, True)


def test_filters(invoice: Invoice, contador: User) -> None:
    def total(**params: str) -> int:
        return int(api(contador).get(URL, params).data["count"])

    assert total(month="2026-11", status="needs_review", currency="UYU") == 1
    assert total(month="2026-12") == 0
    assert total(status="confirmed") == 0
    assert total(issuer_rut="211003420017") == 1
    assert api(contador).get(URL, {"month": "nope"}).status_code == 400
    assert api(contador).get(URL, {"status": "nope"}).status_code == 400


def test_patch(invoice: Invoice, socio: User, contador: User, administracion: User) -> None:
    url = f"{URL}{invoice.pk}/"
    assert api(contador).patch(url, {"total": "1"}).status_code == 403
    response = api(socio).patch(url, {"total": "9999.00", "status": "confirmed"})
    assert response.status_code == 200
    assert response.data["status"] == "needs_review"  # read-only here
    assert response.data["validation_issues"][0]["code"] == "total_mismatch"
    assert invoice.audit_log.filter(action="updated", actor=socio).exists()
    assert api(socio).patch(url, {"currency": "EUR"}).status_code == 400
    assert api(socio).post(f"{url}confirm/").status_code == 403
    assert api(administracion).post(f"{url}confirm/").data["status"] == "confirmed"


def test_delete_discards_but_keeps_the_record(
    invoice: Invoice, administracion: User, contador: User
) -> None:
    url = f"{URL}{invoice.pk}/"
    assert api(contador).delete(url).status_code == 403
    assert api(administracion).delete(url).status_code == 204
    invoice.refresh_from_db()
    assert invoice.status == "rejected"


def test_image(invoice: Invoice, socio: User) -> None:
    response: Any = api(socio).get(f"{URL}{invoice.pk}/image/")
    assert b"".join(response.streaming_content) == image()
    assert response["Content-Type"] == "image/png"
    assert "private" in response["Cache-Control"]
    cached = api(socio).get(f"{URL}{invoice.pk}/image/", HTTP_IF_NONE_MATCH=response["ETag"])
    assert cached.status_code == 304


def test_export(invoice: Invoice, socio: User, contador: User) -> None:
    url = f"{URL}export/"
    params = {"month": "2026-11", "format": "csv"}
    assert api(socio).get(url, params).status_code == 403
    confirm_invoice(invoice.pk, user=socio)
    response = api(contador).get(url, params)
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Content-Disposition"] == 'attachment; filename="facturas-2026-11.csv"'
    assert response.content.startswith(b"\xef\xbb\xbfID;")
    assert b"TOTAL UYU" in response.content
    assert b"TOTAL" not in api(contador).get(url, params | {"totals": "false"}).content
    assert api(contador).get(url).status_code == 400
    assert api(contador).get(url, {"month": "2026-99"}).status_code == 400


def test_openapi_schema_is_valid(db: None) -> None:
    out = StringIO()
    call_command("spectacular", "--validate", "--fail-on-warn", stdout=out)
    assert "/api/invoices/export/" in out.getvalue()
    assert APIClient().get("/api/schema/").status_code == 401
    assert APIClient().get("/api/docs/").status_code == 401
