import json
from argparse import ArgumentParser
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from extraction.providers import get_provider
from extraction.providers.base import Document, ProviderError
from extraction.providers.fake import to_wire
from extraction.schema import ExtractedInvoice, parse_output
from extraction.service import MAX_ATTEMPTS, run_attempt
from invoices.services import detect_content_type, normalize_data

# Free text has no single right answer, so it is not scored.
SCORED_FIELDS = tuple(
    f for f in ExtractedInvoice.model_fields if f not in ("notes", "lines", "confidence")
)


def _comparable(data: dict[str, Any]) -> dict[str, Any]:
    clean = normalize_data(data)
    for field in ("issuer_name", "payment_method"):
        clean[field] = " ".join(clean[field].lower().replace(".", "").split())
    return clean


class Command(BaseCommand):
    help = "Measure per-field accuracy of a provider over the labelled fixtures."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--provider", default=settings.EXTRACTION_PROVIDER)
        parser.add_argument("--model", default="")
        parser.add_argument(
            "--dataset", type=Path, default=Path(settings.BASE_DIR) / "fixtures" / "invoices"
        )
        parser.add_argument("--min-accuracy", type=float, help="Fail below this value (0 to 1)")

    def handle(self, *args: Any, **options: Any) -> None:
        provider = get_provider(options["provider"], options["model"])
        documents = sorted(
            p for p in options["dataset"].glob("*") if p.suffix.lower() in {".jpg", ".png", ".pdf"}
        )
        if not documents:
            raise CommandError("No documents found")
        hits: Counter[str] = Counter()
        failures = 0
        tokens_in = tokens_out = 0
        cost: Decimal | None = Decimal(0)
        for path in documents:
            expected = parse_output(
                to_wire(json.loads(path.with_suffix(".json").read_text(encoding="utf-8")))
            )
            content = path.read_bytes()
            document = Document(content, detect_content_type(content) or "")
            parsed: ExtractedInvoice | None = None
            errors: list[dict[str, str]] = []
            try:
                for _ in range(MAX_ATTEMPTS):
                    attempt = run_attempt(provider, document, errors)
                    if attempt.result:
                        tokens_in += attempt.result.input_tokens
                        tokens_out += attempt.result.output_tokens
                        spent = attempt.result.estimated_cost_usd
                        cost = None if cost is None or spent is None else cost + spent
                    parsed, errors = attempt.parsed, attempt.errors
                    if parsed:
                        break
            except ProviderError as exc:
                self.stderr.write(f"{path.name}: {exc}")
            if parsed is None:
                failures += 1
                self.stdout.write(f"{path.name}: no valid output")
                continue
            want, got = _comparable(expected.invoice_data()), _comparable(parsed.invoice_data())
            wrong = [f for f in SCORED_FIELDS if want[f] != got[f]]
            hits.update(f for f in SCORED_FIELDS if f not in wrong)
            self.stdout.write(f"{path.name}: {'ok' if not wrong else 'wrong: ' + ', '.join(wrong)}")

        self.stdout.write(f"\nProvider {provider.name} ({provider.model}), {len(documents)} files")
        for field in SCORED_FIELDS:
            self.stdout.write(f"  {field:<16}{hits[field] / len(documents):>7.1%}")
        accuracy = hits.total() / (len(documents) * len(SCORED_FIELDS))
        self.stdout.write(f"  {'OVERALL':<16}{accuracy:>7.1%}")
        self.stdout.write(f"Files without valid output: {failures}")
        shown = "unknown" if cost is None else f"USD {cost:.4f}"
        self.stdout.write(f"Tokens: {tokens_in} in, {tokens_out} out. Estimated cost: {shown}")
        if provider.name == "fake":
            self.stdout.write(
                "NOTE: the fake provider returns the labels themselves. This checks the "
                "command, not the quality of any model."
            )
        if options["min_accuracy"] is not None and accuracy < options["min_accuracy"]:
            raise CommandError("Accuracy is below the required minimum")
