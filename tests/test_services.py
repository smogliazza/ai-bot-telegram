from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db import ProgrammingError, connection, transaction
from django.utils import timezone

from accounts.models import User
from invoices.models import AppendOnlyError, AuditLog, Invoice
from invoices.services import (
    DuplicateInvoice,
    InvoiceError,
    NotAllowed,
    Submission,
    UnsupportedFile,
    apply_extraction,
    claim_for_processing,
    confirm_invoice,
    reject_invoice,
    submit_invoice,
    update_invoice,
)
from tests.conftest import image

DATA: dict[str, Any] = {
    "series": "A",
    "number": "1001",
    "issue_date": date(2026, 11, 10),
    "issuer_rut": "211003420017",
    "currency": "UYU",
    "subtotal": Decimal("1000"),
    "vat_basic": Decimal("220"),
    "total": Decimal("1220"),
}


def extracted(user: User, seed: str = "a", **overrides: Any) -> Invoice:
    """An invoice after extraction. on_commit callbacks do not run in these tests."""
    submission = submit_invoice(user=user, content=image(seed))
    claim_for_processing(submission.invoice.pk)
    invoice = apply_extraction(
        submission.invoice.pk, data=DATA | overrides, lines=[], confidence={}
    )
    assert invoice is not None
    return invoice


def actions(invoice: Invoice) -> list[str]:
    return list(invoice.audit_log.values_list("action", flat=True))


# --- intake ---


def test_submit_stores_file_under_a_random_name(socio: User) -> None:
    submission = submit_invoice(user=socio, content=image())
    invoice = submission.invoice
    assert submission.outcome == "created"
    assert invoice.status == "received"
    assert invoice.image.read() == image()
    assert str(invoice.image.name).startswith("invoices/")
    assert actions(invoice) == ["created"]


def test_same_image_is_not_stored_twice(socio: User, other_socio: User) -> None:
    first = submit_invoice(user=socio, content=image())
    second = submit_invoice(user=other_socio, content=image())
    assert second == Submission(first.invoice, "duplicate")
    assert Invoice.objects.count() == 1


def test_redelivered_telegram_message_is_recognised(socio: User) -> None:
    submit_invoice(user=socio, content=image(), chat_id=1, message_id=5)
    again = submit_invoice(user=socio, content=image(), chat_id=1, message_id=5)
    assert again.outcome == "redelivery"


def test_discarded_image_can_be_sent_again_only_by_its_owner(
    socio: User, other_socio: User
) -> None:
    invoice = extracted(socio)
    reject_invoice(invoice.pk, user=socio)
    assert submit_invoice(user=other_socio, content=image()).outcome == "duplicate"
    assert submit_invoice(user=socio, content=image()).outcome == "reopened"
    invoice.refresh_from_db()
    assert invoice.status == "received"
    assert actions(invoice)[-2:] == ["rejected", "reopened"]


@pytest.mark.parametrize("content", [b"", b"MZ executable", b"<svg></svg>", b"GIF89a"])
def test_type_is_checked_by_content(socio: User, content: bytes) -> None:
    with pytest.raises(UnsupportedFile):
        submit_invoice(user=socio, content=content)


def test_size_limit(socio: User, settings: Any) -> None:
    settings.INVOICE_MAX_IMAGE_BYTES = 20
    with pytest.raises(UnsupportedFile, match="demasiado grande"):
        submit_invoice(user=socio, content=image("x" * 20))
    assert submit_invoice(user=socio, content=b"%PDF-" + b"x" * 20).outcome == "created"


def test_contador_cannot_upload(contador: User) -> None:
    with pytest.raises(NotAllowed):
        submit_invoice(user=contador, content=image())


# --- processing claim ---


def test_claim_is_exclusive_until_the_lease_expires(socio: User, settings: Any) -> None:
    pk = submit_invoice(user=socio, content=image()).invoice.pk
    assert claim_for_processing(pk) is not None
    assert claim_for_processing(pk) is None
    expired = timezone.now() - timedelta(seconds=settings.INVOICE_PROCESSING_LEASE_SECONDS + 1)
    Invoice.objects.filter(pk=pk).update(processing_started_at=expired)
    assert claim_for_processing(pk) is not None


def test_late_result_does_not_overwrite_a_discarded_invoice(socio: User) -> None:
    pk = submit_invoice(user=socio, content=image()).invoice.pk
    claim_for_processing(pk)
    reject_invoice(pk, user=socio)
    assert apply_extraction(pk, data=DATA, lines=[], confidence={}) is None
    assert Invoice.objects.get(pk=pk).status == "rejected"


# --- duplicates by number ---


def test_same_number_becomes_a_rejected_duplicate(socio: User) -> None:
    first = extracted(socio, "a")
    second = extracted(socio, "b", number="0001001", issuer_rut="21 100342 0017", series="a ")
    assert second.status == "rejected"
    assert second.duplicate_of == first
    assert actions(second) == ["created", "duplicate"]


def test_other_series_or_issuer_is_not_a_duplicate(socio: User) -> None:
    extracted(socio, "a")
    assert extracted(socio, "b", series="B").status == "needs_review"
    assert extracted(socio, "c", issuer_rut="").status == "needs_review"
    assert extracted(socio, "d", issuer_rut="").status == "needs_review"


def test_misread_duplicate_can_be_corrected(socio: User) -> None:
    extracted(socio, "a")
    second = extracted(socio, "b")
    fixed = update_invoice(second.pk, user=socio, changes={"number": "1007"})
    assert (fixed.status, fixed.duplicate_of) == ("needs_review", None)


def test_correcting_into_an_existing_number_changes_nothing(socio: User) -> None:
    extracted(socio, "a")
    second = extracted(socio, "b", number="2")
    with pytest.raises(DuplicateInvoice):
        update_invoice(second.pk, user=socio, changes={"number": "1001"})
    second.refresh_from_db()
    assert second.number == "2"
    assert "updated" not in actions(second)


def test_database_rejects_two_live_invoices_with_the_same_number(socio: User) -> None:
    from django.db import IntegrityError

    extracted(socio, "a")
    second = extracted(socio, "b", number="2")
    with pytest.raises(IntegrityError), transaction.atomic():
        Invoice.objects.filter(pk=second.pk).update(number="1001")


# --- edit, confirm, reject ---


def test_update_revalidates_and_audits_old_and_new_values(socio: User) -> None:
    invoice = extracted(socio, total=Decimal("9999"))
    assert [i["code"] for i in invoice.validation_issues] == ["total_mismatch"]
    updated = update_invoice(invoice.pk, user=socio, changes={"total": Decimal("1220")})
    assert updated.validation_issues == []
    entry = invoice.audit_log.get(action="updated")
    assert entry.actor == socio
    assert entry.changes == {"total": {"before": "9999.00", "after": "1220.00"}}


def test_update_without_real_changes_is_not_audited(socio: User) -> None:
    invoice = extracted(socio)
    update_invoice(invoice.pk, user=socio, changes={"number": " 1001 "})
    assert "updated" not in actions(invoice)


def test_update_keeps_doubts_about_the_other_fields(socio: User) -> None:
    pk = submit_invoice(user=socio, content=image()).invoice.pk
    claim_for_processing(pk)
    apply_extraction(pk, data=DATA, lines=[], confidence={"number": 0.1, "series": 0.1})
    updated = update_invoice(pk, user=socio, changes={"number": "1002"})
    assert [(i["code"], i["field"]) for i in updated.validation_issues] == [
        ("low_confidence", "series")
    ]


def test_update_rejects_unknown_fields_and_invalid_values(socio: User) -> None:
    invoice = extracted(socio)
    with pytest.raises(InvoiceError):
        update_invoice(invoice.pk, user=socio, changes={"status": "confirmed"})
    with pytest.raises(InvoiceError):
        update_invoice(invoice.pk, user=socio, changes={"currency": "EUR"})


def test_member_confirms_own_clean_invoice(socio: User) -> None:
    invoice = extracted(socio)
    assert confirm_invoice(invoice.pk, user=socio).status == "confirmed"
    confirm_invoice(invoice.pk, user=socio)  # double tap
    assert actions(invoice).count("confirmed") == 1


def test_member_cannot_confirm_with_errors_but_administracion_can(
    socio: User, administracion: User
) -> None:
    invoice = extracted(socio, total=Decimal("9999"))
    with pytest.raises(NotAllowed):
        confirm_invoice(invoice.pk, user=socio)
    confirm_invoice(invoice.pk, user=administracion)
    entry = invoice.audit_log.get(action="confirmed")
    assert entry.changes == {"overridden_issues": ["total_mismatch"]}


def test_nobody_confirms_without_the_data_the_csv_needs(socio: User, administracion: User) -> None:
    invoice = extracted(socio, issue_date=None)
    with pytest.raises(InvoiceError, match="fecha de emisión"):
        confirm_invoice(invoice.pk, user=administracion)


def test_others_cannot_touch_the_invoice(socio: User, other_socio: User, contador: User) -> None:
    invoice = extracted(socio)
    for user in (other_socio, contador):
        with pytest.raises(NotAllowed):
            confirm_invoice(invoice.pk, user=user)
        with pytest.raises(NotAllowed):
            reject_invoice(invoice.pk, user=user)
        with pytest.raises(NotAllowed):
            update_invoice(invoice.pk, user=user, changes={"number": "5"})


def test_confirmed_invoice_is_locked_for_members_and_reopened_by_edits(
    socio: User, administracion: User
) -> None:
    invoice = extracted(socio)
    confirm_invoice(invoice.pk, user=socio)
    with pytest.raises(NotAllowed):
        update_invoice(invoice.pk, user=socio, changes={"number": "5"})
    with pytest.raises(NotAllowed):
        reject_invoice(invoice.pk, user=socio)
    edited = update_invoice(invoice.pk, user=administracion, changes={"number": "5"})
    assert edited.status == "needs_review"
    changes = invoice.audit_log.get(action="updated").changes
    assert changes["status"] == {"before": "confirmed", "after": "needs_review"}


def test_visibility(socio: User, other_socio: User, contador: User) -> None:
    extracted(socio)
    assert Invoice.objects.visible_to(socio).count() == 1
    assert Invoice.objects.visible_to(other_socio).count() == 0
    assert Invoice.objects.visible_to(contador).count() == 1
    contador.is_active = False
    assert Invoice.objects.visible_to(contador).count() == 0


# --- audit log ---


def test_audit_log_is_append_only_in_python(socio: User) -> None:
    entry = submit_invoice(user=socio, content=image()).invoice.audit_log.get()
    for operation in (
        entry.save,
        entry.delete,
        AuditLog.objects.all().delete,
        lambda: AuditLog.objects.update(action="x"),
    ):
        with pytest.raises(AppendOnlyError):
            operation()


@pytest.mark.parametrize(
    "sql", ["UPDATE invoices_auditlog SET action = 'x'", "DELETE FROM invoices_auditlog"]
)
def test_audit_log_is_append_only_in_the_database(socio: User, sql: str) -> None:
    submit_invoice(user=socio, content=image())
    with pytest.raises(ProgrammingError, match="append-only"), transaction.atomic():
        connection.cursor().execute(sql)
