from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class Document:
    content: bytes
    content_type: str


@dataclass(frozen=True)
class ProviderResult:
    raw_output: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: Decimal | None = None


class ProviderError(Exception):
    """The provider could not answer. Trying again will not help."""


class TransientProviderError(ProviderError):
    """Network trouble, rate limit or outage: worth trying again later."""


class ExtractionProvider(Protocol):
    name: str
    model: str

    def extract(self, document: Document, *, errors: list[dict[str, str]]) -> ProviderResult:
        """Return the raw answer, unvalidated. `errors` come from a previous invalid answer."""
        ...
