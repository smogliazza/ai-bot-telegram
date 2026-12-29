from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from invoices.models import Invoice
from invoices.validators import check_totals, is_valid_rut, validate_invoice

TODAY = date(2026, 12, 15)


def make(**overrides: Any) -> Invoice:
    values: dict[str, Any] = {
        "issuer_rut": "211003420017",
        "number": "1",
        "issue_date": date(2026, 12, 1),
        "currency": "UYU",
        "subtotal": Decimal("100"),
        "vat_basic": Decimal("22"),
        "total": Decimal("122"),
    }
    return Invoice(**(values | overrides))


def codes(invoice: Invoice, **kwargs: Any) -> list[tuple[str, str]]:
    issues = validate_invoice(invoice, today=TODAY, tolerance=Decimal("1"), **kwargs)
    return [(i.code, i.field) for i in issues]


@pytest.mark.parametrize(
    ("rut", "valid"),
    [
        ("211003420017", True),
        ("211003420018", False),  # wrong check digit
        ("211003420071", False),  # transposed digits
        ("21100342001", False),
        ("2110034200170", False),
        ("991003420017", False),  # impossible prefix
        ("210000000014", False),
        ("21100342001a", False),
        ("²11003420017", False),  # unicode digits are not digits here
        ("", False),
    ],
)
def test_rut(rut: str, valid: bool) -> None:
    assert is_valid_rut(rut) is valid


def test_every_single_digit_error_in_a_rut_is_detected() -> None:
    rut = "211003420017"
    for position in range(12):
        for digit in "0123456789":
            if digit != rut[position]:
                assert not is_valid_rut(rut[:position] + digit + rut[position + 1 :])


def test_clean_invoice_has_no_issues() -> None:
    assert codes(make()) == []


@pytest.mark.parametrize(
    ("total", "ok"), [("122", True), ("123", True), ("121", True), ("123.01", False)]
)
def test_total_tolerance_is_inclusive(total: str, ok: bool) -> None:
    assert (codes(make(total=Decimal(total))) == []) is ok


def test_all_components_count_towards_the_total() -> None:
    issues = check_totals(
        subtotal=Decimal("300"),
        vat_basic=Decimal("44"),
        vat_minimum=Decimal("10"),
        exempt=Decimal("50"),
        total=Decimal("404"),
        tolerance=Decimal("0"),
    )
    assert issues == []


def test_exempt_only_invoice_is_valid() -> None:
    assert codes(make(subtotal=None, vat_basic=None, exempt=Decimal("122"))) == []


def test_total_without_breakdown_is_only_a_warning() -> None:
    invoice = make(subtotal=None, vat_basic=None)
    issues = validate_invoice(invoice, today=TODAY, tolerance=Decimal("1"))
    assert [(i.code, i.severity) for i in issues] == [("missing_breakdown", "warning")]


def test_today_is_not_future_but_tomorrow_is() -> None:
    assert codes(make(issue_date=TODAY)) == []
    assert codes(make(issue_date=date(2026, 12, 16))) == [("future_date", "issue_date")]


def test_bad_values_are_reported_together() -> None:
    invoice = make(issuer_rut="211003420018", recipient_rut="1", currency="EUR")
    assert codes(invoice) == [
        ("invalid_rut", "issuer_rut"),
        ("invalid_rut", "recipient_rut"),
        ("unknown_currency", "currency"),
    ]


def test_required_fields() -> None:
    missing = [field for code, field in codes(Invoice()) if code == "missing_field"]
    assert missing == ["issuer_rut", "number", "issue_date", "currency", "total"]


def test_low_confidence_only_matters_for_values_that_exist() -> None:
    confidence = {"total": 0.4, "number": 0.9, "recipient_rut": 0.1}
    assert codes(make(), confidence=confidence, low_confidence=0.6) == [("low_confidence", "total")]
