"""JSON log lines.

Only an allow-list of `extra` keys is emitted, so invoice data cannot reach the
logs by accident through `extra`. Exceptions are logged as type + stack frames,
*without* the exception message: database and validation errors embed the
offending values (RUTs, totals...) in their text.
"""

import json
import logging
import traceback
from datetime import UTC, datetime

ALLOWED_EXTRA = (
    "invoice_id",
    "attempt",
    "provider",
    "model",
    "duration_ms",
    "status",
    "issue_codes",
    "error_type",
    "update_id",
    "request_id",
)


def _exception_chain(exc: BaseException) -> list[dict[str, object]]:
    chain: list[dict[str, object]] = []
    current: BaseException | None = exc
    while current is not None and len(chain) < 5:
        frames = traceback.extract_tb(current.__traceback__)
        chain.append(
            {
                "type": type(current).__name__,
                "stack": [f"{f.filename}:{f.lineno} {f.name}" for f in frames[-15:]],
            }
        )
        current = current.__cause__ or current.__context__
    return chain


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        exc = record.exc_info[1] if record.exc_info else None
        message = record.getMessage()
        if exc is not None:
            # Celery and Django interpolate the exception into the message itself.
            text = str(exc)
            if text:
                message = message.replace(repr(exc), type(exc).__name__).replace(text, "[redacted]")
            message = message.split("\n", 1)[0]
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
        }
        for key in ALLOWED_EXTRA:
            if key in record.__dict__:
                payload[key] = record.__dict__[key]
        if exc is not None:
            payload["exception"] = _exception_chain(exc)
        return json.dumps(payload, ensure_ascii=False, default=str)
