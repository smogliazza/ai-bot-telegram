import csv
import io
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from accounts.models import User
from invoices.exports import COLUMNS, InvalidMonth, build_csv, confirmed_for_month, parse_month
from invoices.models import Invoice

counter = iter(range(1, 10_000))


def make(user: User, **overrides: Any) -> Invoice:
    n = next(counter)
    values: dict[str, Any] = {
        "uploaded_by": user,
        "image_sha256": f"{n:064d}",
        "status": "confirmed",
        "document_type": "e_factura",
        "series": "A",
        "number": str(n),
        "issue_date": date(2026, 12, 5),
        "issuer_rut": "211003420017",
        "issuer_name": "Ñandú Ltda",
        "currency": "UYU",
        "subtotal": Decimal("1000.50"),
        "vat_basic": Decimal("220.11"),
        "total": Decimal("1220.61"),
    }
    return Invoice.objects.create(**(values | overrides))


def rows(content: bytes, delimiter: str = ";") -> list[list[str]]:
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=delimiter))


def test_format(socio: User) -> None:
    invoice = make(socio)
    content = build_csv([invoice], include_totals=False)
    assert content.startswith(b"\xef\xbb\xbf")
    assert content.count(b"\r\n") == 2
    header, row = rows(content)
    record = dict(zip(header, row, strict=True))
    assert record["Fecha de emisión"] == "05/12/2026"
    assert record["Tipo de comprobante"] == "e-Factura"
    assert record["Razón social emisor"] == "Ñandú Ltda"
    assert record["Total"] == "1220,61"
    assert record["Exento"] == ""


def test_separators_are_configurable(socio: User, settings: Any) -> None:
    settings.CSV_DELIMITER = ","
    settings.CSV_DECIMAL_SEPARATOR = "."
    row = rows(build_csv([make(socio)]), ",")[1]
    assert row[13] == "1220.61"


def test_totals_per_currency(socio: User) -> None:
    invoices = [
        make(socio),
        make(socio, exempt=Decimal("10")),
        make(socio, currency="USD", subtotal=Decimal("50"), vat_basic=None, total=Decimal("50")),
    ]
    header, *body = rows(build_csv(invoices))
    assert body[3] == []
    totals = {r[0]: dict(zip(header, r, strict=True)) for r in body[4:]}
    assert set(totals) == {"TOTAL UYU", "TOTAL USD"}
    assert totals["TOTAL UYU"]["Total"] == "2441,22"
    assert totals["TOTAL UYU"]["Exento"] == "10,00"
    assert totals["TOTAL USD"]["Subtotal gravado"] == "50,00"
    assert totals["TOTAL USD"]["Moneda"] == "USD"


@pytest.mark.parametrize("text", ['=HYPERLINK("x")', "+1", "-1", "@SUM(A1)", "  =1"])
def test_formulas_are_neutralised(socio: User, text: str) -> None:
    header, row = rows(build_csv([make(socio, issuer_name=text, notes=text)], include_totals=False))
    record = dict(zip(header, row, strict=True))
    assert record["Razón social emisor"].startswith("'")
    assert record["Observaciones"].startswith("'")


def test_separators_and_newlines_inside_text_keep_one_row_per_invoice(socio: User) -> None:
    content = build_csv([make(socio, notes='uno; "dos"\ntres')], include_totals=False)
    assert len(rows(content)) == 2
    assert rows(content)[1][-1] == 'uno; "dos" tres'


def test_negative_amounts_stay_numeric(socio: User) -> None:
    row = rows(build_csv([make(socio, total=Decimal("-5"))], include_totals=False))[1]
    assert row[13] == "-5,00"


def test_only_confirmed_invoices_of_the_month_in_date_order(contador: User, socio: User) -> None:
    late = make(socio, issue_date=date(2026, 12, 31))
    early = make(socio, issue_date=date(2026, 12, 1))
    make(socio, issue_date=date(2026, 11, 30))
    make(socio, issue_date=date(2027, 1, 1))
    make(socio, issue_date=date(2025, 12, 1))
    make(socio, status="needs_review")
    make(socio, status="rejected")
    assert list(confirmed_for_month(contador, "2026-12")) == [early, late]


def test_empty_month_is_just_the_header(db: None) -> None:
    assert rows(build_csv([])) == [[title for title, _ in COLUMNS]]


@pytest.mark.parametrize("value", ["", "2026", "2026-13", "2026-00", "12-2026", "2026-1", "x"])
def test_invalid_months(value: str) -> None:
    with pytest.raises(InvalidMonth):
        parse_month(value)
