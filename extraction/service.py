import logging
import time
from dataclasses import dataclass

from extraction.models import Extraction
from extraction.prompt import PROMPT_VERSION
from extraction.providers.base import (
    Document,
    ExtractionProvider,
    ProviderError,
    ProviderResult,
)
from extraction.schema import ExtractedInvoice, InvalidOutput, parse_output
from invoices.models import Invoice
from invoices.services import apply_extraction, mark_extraction_failed

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2  # the first call plus one retry carrying the validation errors


@dataclass(frozen=True)
class Attempt:
    result: ProviderResult | None
    parsed: ExtractedInvoice | None
    errors: list[dict[str, str]]
    duration_ms: int


def run_attempt(
    provider: ExtractionProvider, document: Document, errors: list[dict[str, str]]
) -> Attempt:
    started = time.monotonic()
    result = provider.extract(document, errors=errors)
    duration_ms = int((time.monotonic() - started) * 1000)
    try:
        return Attempt(result, parse_output(result.raw_output), [], duration_ms)
    except InvalidOutput as exc:
        return Attempt(result, None, exc.errors, duration_ms)


def _record(invoice: Invoice, provider: ExtractionProvider, number: int, attempt: Attempt) -> None:
    result, parsed = attempt.result, attempt.parsed
    Extraction.objects.create(
        invoice=invoice,
        attempt=number,
        provider=provider.name,
        model=result.model if result else provider.model,
        prompt_version=PROMPT_VERSION,
        raw_output=result.raw_output.replace("\x00", "") if result else "",
        validated_output=parsed.model_dump(mode="json") if parsed else None,
        field_confidence=parsed.confidence.model_dump() if parsed else {},
        errors=attempt.errors,
        duration_ms=attempt.duration_ms,
        input_tokens=result.input_tokens if result else 0,
        output_tokens=result.output_tokens if result else 0,
        estimated_cost_usd=result.estimated_cost_usd if result else None,
    )
    logger.info(
        "extraction attempt finished",
        extra={
            "invoice_id": invoice.pk,
            "attempt": number,
            "provider": provider.name,
            "duration_ms": attempt.duration_ms,
            "status": "valid" if parsed else "invalid",
        },
    )


def extract_invoice(invoice: Invoice, provider: ExtractionProvider) -> Invoice | None:
    """Extract, validate and store. The invoice must already be claimed (`processing`)."""
    with invoice.image.open("rb") as file:
        document = Document(file.read(), invoice.content_type)
    previous = invoice.extractions.count()
    errors: list[dict[str, str]] = []
    for number in range(previous + 1, previous + MAX_ATTEMPTS + 1):
        started = time.monotonic()
        try:
            attempt = run_attempt(provider, document, errors)
        except ProviderError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            failure = [{"field": "", "error": str(exc)}]
            _record(invoice, provider, number, Attempt(None, None, failure, duration_ms))
            raise
        _record(invoice, provider, number, attempt)
        if attempt.parsed is not None:
            return apply_extraction(
                invoice.pk,
                data=attempt.parsed.invoice_data(),
                lines=[line.model_dump() for line in attempt.parsed.lines],
                confidence=attempt.parsed.confidence.model_dump(),
            )
        errors = attempt.errors
    return mark_extraction_failed(invoice.pk)
