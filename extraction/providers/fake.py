"""Fixed answers, no network. Used by tests, CI and local development."""

import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any

from django.conf import settings

from extraction.providers.base import Document, ProviderResult
from extraction.schema import ExtractedInvoice, FieldConfidence

FIXTURES = Path(settings.BASE_DIR) / "fixtures" / "invoices"
CONFIDENCE_FIELDS = tuple(FieldConfidence.model_fields)


def to_wire(expected: dict[str, Any], score: float = 0.95) -> str:
    """Complete a partial answer into the full wire format."""
    payload: dict[str, Any] = dict.fromkeys(ExtractedInvoice.model_fields, "")
    payload |= {"lines": [], "confidence": dict.fromkeys(CONFIDENCE_FIELDS, score)}
    return json.dumps(payload | expected)


@cache
def _known_documents() -> dict[str, dict[str, Any]]:
    known = {}
    for expected in sorted(FIXTURES.glob("*.json")):
        for document in FIXTURES.glob(f"{expected.stem}.*"):
            if document.suffix != ".json":
                digest = hashlib.sha256(document.read_bytes()).hexdigest()
                known[digest] = json.loads(expected.read_text(encoding="utf-8"))
    return known


class FakeProvider:
    name = "fake"
    model = "fake-1"

    def __init__(self, responses: list[str | Exception] | None = None) -> None:
        self._responses = responses
        self.calls: list[list[dict[str, str]]] = []

    def extract(self, document: Document, *, errors: list[dict[str, str]]) -> ProviderResult:
        self.calls.append(errors)
        if self._responses is not None:
            response = self._responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return ProviderResult(response, self.model)
        expected = _known_documents().get(hashlib.sha256(document.content).hexdigest())
        if expected is None:  # unknown image: empty, never invented data
            return ProviderResult(to_wire({}, score=0.0), self.model)
        return ProviderResult(to_wire(expected), self.model)
