import base64
from decimal import Decimal
from typing import Any, cast

import anthropic
from anthropic.types import (
    ImageBlockParam,
    MessageParam,
    OutputConfigParam,
    TextBlockParam,
    Usage,
)
from anthropic.types.document_block_param import DocumentBlockParam
from django.conf import settings

from extraction.prompt import RETRY_PROMPT, SYSTEM_PROMPT, USER_PROMPT
from extraction.providers.base import (
    Document,
    ProviderError,
    ProviderResult,
    TransientProviderError,
)
from extraction.schema import ExtractedInvoice

MAX_TOKENS = 16_000
MILLION = Decimal(1_000_000)


def estimate_cost(model: str, usage: Usage) -> Decimal | None:
    """None when the model has no configured price: unknown is not the same as free."""
    price = settings.EXTRACTION_PRICING.get(model)
    if price is None:
        return None
    input_price, output_price = price
    cost = usage.input_tokens * input_price + usage.output_tokens * output_price
    return (Decimal(cost) / MILLION).quantize(Decimal("0.000001"))


def _document_block(document: Document) -> ImageBlockParam | DocumentBlockParam:
    data = base64.standard_b64encode(document.content).decode("ascii")
    if document.content_type == "application/pdf":
        return {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": data},
        }
    media_type = cast(Any, document.content_type)
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}


class ClaudeProvider:
    name = "claude"

    def __init__(self, client: anthropic.Anthropic | None = None, model: str = "") -> None:
        self.model = model or settings.EXTRACTION_MODEL
        self._client = client or anthropic.Anthropic(
            api_key=settings.ANTHROPIC_API_KEY or None,
            timeout=settings.EXTRACTION_TIMEOUT_SECONDS,
            max_retries=1,
        )

    def extract(self, document: Document, *, errors: list[dict[str, str]]) -> ProviderResult:
        text = USER_PROMPT
        if errors:
            listed = "\n".join(f"- {e['field'] or 'output'}: {e['error']}" for e in errors)
            text = RETRY_PROMPT.format(errors=listed)
        prompt: TextBlockParam = {"type": "text", "text": text}
        messages: list[MessageParam] = [
            {"role": "user", "content": [_document_block(document), prompt]}
        ]
        output_config: OutputConfigParam = {
            "effort": cast(Any, settings.EXTRACTION_EFFORT),
            "format": {
                "type": "json_schema",
                "schema": anthropic.transform_schema(ExtractedInvoice),
            },
        }
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                messages=messages,
                output_config=output_config,
            )
        # Causes are dropped on purpose: their text may echo parts of the request.
        except (anthropic.APIConnectionError, anthropic.RateLimitError) as exc:
            raise TransientProviderError(type(exc).__name__) from None
        except anthropic.APIStatusError as exc:
            message = f"{type(exc).__name__} (HTTP {exc.status_code})"
            if exc.status_code >= 500:
                raise TransientProviderError(message) from None
            raise ProviderError(message) from None

        # A refusal, a cut-off answer or a schema failure has no usable JSON. Returning ""
        # sends it down the same path as any other invalid output: one retry, then a person.
        texts = [block.text for block in response.content if block.type == "text"]
        usable = response.stop_reason == "end_turn" and texts
        return ProviderResult(
            raw_output=texts[-1] if usable else "",
            model=response.model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            estimated_cost_usd=estimate_cost(response.model, response.usage),
        )
