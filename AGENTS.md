# Rules for coding agents

Internal system for Impulso (Salto, Uruguay): invoices photographed in Telegram become a
monthly CSV for the accountant. Read `docs/architecture.md` and `docs/decisions/` first.

## Commands

```bash
uv sync
docker compose up -d postgres redis   # tests need a real Postgres
uv run ruff check . && uv run ruff format --check .
uv run mypy .
uv run pytest --cov
```

All of them must pass before a change is done. Show real output; if something could not be
verified, say so. Never report a result you did not see.

## Invariants (do not break)

1. Model output is never stored on an invoice without passing `extraction/schema.py`. One retry
   with the error, then `needs_review`.
2. A failed business rule sends the invoice to `needs_review`. It is never dropped.
3. Invoice changes go through `invoices/services.py`, which writes `AuditLog`. Do not call
   `invoice.save()` from the bot, admin or API.
4. `AuditLog` is append-only (model guards + a Postgres trigger).
5. Who sees what is decided only by `Invoice.objects.visible_to(user)`.
6. Never log images, invoice field values, Telegram payloads or tokens. New `extra` log keys
   must be added to the allow-list in `config/logging.py`.
7. The bot stays silent for unknown Telegram ids and outside private chats.
8. Secrets come only from environment variables.
9. Tests never call the Claude or Telegram APIs. Use the fakes.

## Conventions

- Code, comments and docs in English; everything users read (bot, admin, CSV) in Spanish.
- Money is `Decimal`, never `float`.
- Ask before adding a dependency or doing anything irreversible.
- Changing the prompt or the schema means bumping `PROMPT_VERSION`.
- Only synthetic invoices in `fixtures/`. Never commit a real one.
- A significant decision gets a short ADR in `docs/decisions/`.
