from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from extraction.providers.base import ExtractionProvider


def get_provider(name: str = "", model: str = "") -> ExtractionProvider:
    name = name or settings.EXTRACTION_PROVIDER
    if name == "claude":
        from extraction.providers.claude import ClaudeProvider

        return ClaudeProvider(model=model)
    if name == "fake":
        from extraction.providers.fake import FakeProvider

        return FakeProvider()
    raise ImproperlyConfigured(f"Unknown extraction provider {name!r}")
