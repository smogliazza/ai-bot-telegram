import json
from decimal import Decimal
from io import StringIO
from typing import Any
from unittest.mock import MagicMock

import anthropic
import httpx2
import pytest
from celery.exceptions import Retry
from django.core.management import CommandError, call_command

from accounts.models import User
from extraction import tasks
from extraction.models import Extraction
from extraction.providers.base import (
    Document,
    ProviderError,
    TransientProviderError,
)
from extraction.providers.claude import ClaudeProvider
from extraction.providers.fake import FakeProvider, to_wire
from extraction.schema import ExtractedInvoice, InvalidOutput, parse_output
from invoices.models import Invoice
from invoices.services import submit_invoice
from tests.conftest import CLEAN, FIXTURES, SetProvider, image


def submitted(user: User) -> Invoice:
    return submit_invoice(user=user, content=image()).invoice


def process(invoice: Invoice) -> Invoice:
    tasks.process_invoice.delay(invoice.pk)
    invoice.refresh_from_db()
    return invoice


# --- schema ---


def test_wire_values_are_converted() -> None:
    parsed = parse_output(to_wire(CLEAN | {"notes": " hola\x00 "}))
    assert parsed.total == Decimal("1220.00")
    assert str(parsed.issue_date) == "2026-11-10"
    assert parsed.exempt is None
    assert parsed.notes == "hola"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("total", "1.234,50"),
        ("total", "NaN"),
        ("total", "1e30"),
        ("total", 12.5),
        ("total", True),
        ("issue_date", "10/11/2026"),
        ("issue_date", "2026-02-30"),
        ("currency", "EUR"),
        ("document_type", "remito"),
        ("issuer_rut", "2110034200170"),
        ("surprise", "§"),
    ],
)
def test_invalid_values_are_rejected_and_never_echoed(field: str, value: Any) -> None:
    with pytest.raises(InvalidOutput) as caught:
        parse_output(to_wire(CLEAN | {field: value}))
    assert caught.value.errors[0]["field"] == field
    assert str(value) not in caught.value.errors[0]["error"]


@pytest.mark.parametrize("raw", ["", "no json", "[]", "null", "{}"])
def test_garbage_is_invalid_output(raw: str) -> None:
    with pytest.raises(InvalidOutput):
        parse_output(raw)


def test_api_schema_has_no_unions() -> None:
    schema = json.dumps(anthropic.transform_schema(ExtractedInvoice))
    assert "anyOf" not in schema
    assert "null" not in schema


# --- pipeline ---


def test_valid_output_reaches_the_invoice(socio: User, provider: SetProvider) -> None:
    line = {"description": "Cable", "quantity": "2", "unit_price": "500.00", "amount": "1000.00"}
    provider(CLEAN | {"lines": [line]})
    invoice = process(submitted(socio))
    assert invoice.status == "needs_review"
    assert invoice.validation_issues == []
    assert invoice.total == Decimal("1220.00")
    assert invoice.lines.get().unit_price == Decimal("500.00")
    extraction = invoice.extractions.get()
    assert extraction.validated_output is not None
    assert extraction.validated_output["total"] == "1220.00"
    assert extraction.field_confidence["total"] == 0.95


def test_invalid_output_is_retried_once_with_the_errors(socio: User, provider: SetProvider) -> None:
    fake = provider(CLEAN | {"total": "1.220,00"}, CLEAN)
    invoice = process(submitted(socio))
    assert invoice.total == Decimal("1220.00")
    assert fake.calls[0] == []
    assert fake.calls[1][0]["field"] == "total"
    first, second = invoice.extractions.all()
    assert first.validated_output is None
    assert first.errors
    assert second.errors == []


def test_second_invalid_output_needs_review_without_a_third_call(
    socio: User, provider: SetProvider
) -> None:
    fake = provider("nope", "still nope", CLEAN)
    invoice = process(submitted(socio))
    assert len(fake.calls) == 2
    assert invoice.status == "needs_review"
    assert invoice.validation_issues[0]["code"] == "extraction_failed"
    assert invoice.total is None


def test_business_problem_keeps_the_data(socio: User, provider: SetProvider) -> None:
    provider(CLEAN | {"total": "5000.00"})
    invoice = process(submitted(socio))
    assert invoice.status == "needs_review"
    assert invoice.total == Decimal("5000.00")
    assert [i["code"] for i in invoice.errors] == ["total_mismatch"]


def test_task_is_idempotent(socio: User, provider: SetProvider) -> None:
    fake = provider(CLEAN)
    invoice = process(submitted(socio))
    process(invoice)
    assert len(fake.calls) == 1


def test_transient_error_releases_the_invoice_for_a_retry(
    socio: User, provider: SetProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider(TransientProviderError("RateLimitError"))
    invoice = submitted(socio)
    monkeypatch.setattr(
        tasks.process_invoice, "retry", lambda **kwargs: Retry(when=kwargs["countdown"])
    )
    with pytest.raises(Retry):
        tasks.process_invoice.run(invoice.pk)
    invoice.refresh_from_db()
    assert invoice.status == "received"
    assert invoice.extractions.get().errors == [{"field": "", "error": "RateLimitError"}]


@pytest.mark.usefixtures("eager_retries")
def test_exhausted_retries_need_review(socio: User, provider: SetProvider) -> None:
    fake = provider(*[TransientProviderError("down")] * 4)
    invoice = process(submitted(socio))
    assert len(fake.calls) == 4
    assert invoice.status == "needs_review"


@pytest.mark.parametrize("error", [ProviderError("AuthenticationError"), RuntimeError("bug")])
def test_permanent_errors_need_review(socio: User, provider: SetProvider, error: Exception) -> None:
    provider(error)
    assert process(submitted(socio)).status == "needs_review"


def test_unknown_image_in_development_yields_no_invented_data(socio: User) -> None:
    invoice = process(submitted(socio))
    assert invoice.total is None
    assert invoice.issuer_name == ""
    assert invoice.errors


# --- Claude provider, with a stubbed HTTP transport: the real SDK builds and parses everything ---


def claude(status: int = 200, **overrides: Any) -> tuple[ClaudeProvider, MagicMock]:
    body: dict[str, Any] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-6",
        "content": [{"type": "text", "text": to_wire(CLEAN)}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 3000, "output_tokens": 500},
    }
    if status != 200:
        body = {"type": "error", "error": {"type": "x", "message": "SECRET 211003420017"}}
    handler = MagicMock(side_effect=lambda request: httpx2.Response(status, json=body | overrides))
    client = anthropic.Anthropic(
        api_key="test",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return ClaudeProvider(client), handler


def test_claude_request_and_cost() -> None:
    provider, handler = claude()
    result = provider.extract(Document(image(), "image/png"), errors=[])
    assert parse_output(result.raw_output).total == Decimal("1220.00")
    assert result.estimated_cost_usd == Decimal("0.022000")
    request = json.loads(handler.call_args.args[0].content)
    assert request["model"] == "claude-opus-5-6"
    assert request["output_config"]["format"]["type"] == "json_schema"
    block = request["messages"][0]["content"][0]
    assert (block["type"], block["source"]["media_type"]) == ("image", "image/png")


def test_claude_retry_carries_the_errors_and_pdf_is_a_document() -> None:
    provider, handler = claude()
    errors = [{"field": "total", "error": "must be a plain number"}]
    provider.extract(Document(b"%PDF-1", "application/pdf"), errors=errors)
    document, text = json.loads(handler.call_args.args[0].content)["messages"][0]["content"]
    assert document["type"] == "document"
    assert "- total: must be a plain number" in text["text"]


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_unusable_answers_become_invalid_output(reason: str) -> None:
    provider, _ = claude(stop_reason=reason)
    result = provider.extract(Document(image(), "image/png"), errors=[])
    assert result.raw_output == ""
    assert result.input_tokens == 3000


def test_unknown_model_price_is_unknown_not_zero() -> None:
    provider, _ = claude(model="claude-future")
    result = provider.extract(Document(image(), "image/png"), errors=[])
    assert result.estimated_cost_usd is None


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (429, TransientProviderError),
        (529, TransientProviderError),
        (500, TransientProviderError),
        (400, ProviderError),
        (401, ProviderError),
    ],
)
def test_claude_errors_are_classified_and_redacted(status: int, error: type[ProviderError]) -> None:
    provider, _ = claude(status)
    with pytest.raises(ProviderError) as caught:
        provider.extract(Document(image(), "image/png"), errors=[])
    assert type(caught.value) is error
    assert "SECRET" not in str(caught.value)


# --- fixtures and evaluation ---


def test_there_are_ten_labelled_documents() -> None:
    documents = [p for p in FIXTURES.iterdir() if p.suffix != ".json"]
    assert len(documents) == 10
    assert any(p.suffix == ".pdf" for p in documents)


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("*.json")), ids=lambda p: p.stem)
def test_labels_pass_the_schema_and_the_business_rules(
    path: Any, socio: User, settings: Any
) -> None:
    settings.INVOICE_TOTAL_TOLERANCE = Decimal("0.01")
    document = next(p for p in FIXTURES.glob(f"{path.stem}.*") if p.suffix != ".json")
    invoice = submit_invoice(user=socio, content=document.read_bytes()).invoice
    assert process(invoice).validation_issues == []


def test_eval_command_scores_each_field(monkeypatch: pytest.MonkeyPatch) -> None:
    out = StringIO()
    call_command("eval_extraction", stdout=out)
    assert "OVERALL          100.0%" in out.getvalue()
    assert "not the quality of any model" in out.getvalue()

    # A provider that always misses the total.
    module = "extraction.management.commands.eval_extraction.get_provider"
    honest = FakeProvider()

    class Wrong(FakeProvider):
        def extract(self, document: Document, *, errors: list[dict[str, str]]) -> Any:
            result = honest.extract(document, errors=errors)
            payload = json.loads(result.raw_output) | {"total": "1.00"}
            return type(result)(json.dumps(payload), "fake-1")

    monkeypatch.setattr(module, lambda *_: Wrong())
    out = StringIO()
    with pytest.raises(CommandError):
        call_command("eval_extraction", min_accuracy=0.99, stdout=out)
    assert "total              0.0%" in out.getvalue()
    assert "currency         100.0%" in out.getvalue()


def test_extraction_rows_survive_for_measuring(socio: User, provider: SetProvider) -> None:
    provider("bad", CLEAN)
    process(submitted(socio))
    assert list(Extraction.objects.values_list("attempt", flat=True)) == [1, 2]
