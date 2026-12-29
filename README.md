# Impulso Facturas

A Telegram bot and Django back office that turn photographed invoices into a monthly CSV for the
accountant. Built for Impulso, a technical cooperative in Salto, Uruguay.

<img src="docs/images/bot.gif" alt="Conversation: a photo of an invoice, the extracted data, confirmation and monthly summary" width="320">

*Rendered from an end-to-end run: the replies are what the bot sent to a stub of the Telegram API.
All invoices shown are synthetic.*

## What it solves

Members collect paper invoices all month and someone types them into a spreadsheet at the end. Here
a member sends a photo or PDF, gets the data back in the chat, and confirms or corrects it.
Administration reviews what is doubtful, and the accountant downloads the CSV.

- **AI vision with validated output.** Claude reads the image; a Pydantic schema and business rules
  (RUT check digit, totals, dates) decide whether to trust it. Nothing is confirmed without a person.
- **No duplicates,** by image hash and by issuer + series + number, enforced by the database.
- **Audited.** Every change records who, when, and the values before and after. A Postgres trigger
  keeps the log append-only.
- **Three entry points, one domain.** Bot, Django Admin and REST API share the same services and
  permissions.

![Admin review screen with the photo next to the data](docs/images/admin-review.png)

<details><summary>Invoice list</summary>

![Admin list with filters by status, month and issuer](docs/images/admin-list.png)

</details>

## Architecture

```mermaid
flowchart LR
    U([Member]) -->|photo or PDF| TG[Telegram]
    TG -->|webhook| W[Django + DRF]
    W --> R[(Redis)]
    R --> K[Celery worker]
    K --> S[(S3 / MinIO)]
    K --> C{{Claude vision}}
    K --> D[(PostgreSQL)]
    K -->|summary + buttons| TG
    A([Admin, accountant]) -->|admin / API / CSV| W
    W --> D
```

More in [docs/architecture.md](docs/architecture.md): invoice states, failure handling, permissions.

## Run it

Needs Docker.

```bash
docker compose up --build
```

Open <http://localhost:8000/admin/> with user `administracion`, password `impulso-demo` (also
`contador`, `socio` and the superuser `admin`). API docs are at `/api/docs/`.

This uses a **fake** extraction provider that costs nothing and only recognises the images in
`fixtures/invoices`. Any other image comes back empty, for manual entry.

### With your own bot

1. Create a bot with [@BotFather](https://t.me/BotFather), then `cp .env.example .env` and fill in
   the token and username. For real extraction set `EXTRACTION_PROVIDER=claude` and
   `ANTHROPIC_API_KEY`.
2. Start it, with polling so no public URL is needed:

   ```bash
   docker compose --profile bot up --build
   ```

3. In the admin, open *Usuarios* as `admin`, select a user, run *Generar enlace para vincular
   Telegram* and open the link on your phone.

Bot commands: `/pendientes`, `/mes 2026-12`, `/exportar 2026-12`, `/cancelar`, `/ayuda`.

### Production

See [docs/deploy.md](docs/deploy.md).

## Development

```bash
uv sync
docker compose up -d postgres redis
uv run ruff check . && uv run ruff format --check . && uv run mypy .
uv run pytest --cov
```

Tests never call Claude or Telegram. End-to-end test of the whole stack, against a Telegram stub:

```bash
docker compose -f compose.yaml -f compose.e2e.yaml up -d --build --wait web worker
python3 scripts/e2e_smoke.py
```

Measure extraction accuracy per field over ten labelled synthetic documents (calls the paid API):

```bash
uv run python manage.py eval_extraction --provider claude
```

## Decisions

| | |
|---|---|
| [Webhook over polling](docs/decisions/0001-webhook-over-polling.md) | [File storage](docs/decisions/0002-file-storage.md) |
| [AI provider interface](docs/decisions/0003-ai-provider-interface.md) | [Two validation layers](docs/decisions/0004-validation-in-two-layers.md) |
| [Review and roles](docs/decisions/0005-review-and-roles.md) | [Duplicates](docs/decisions/0006-duplicates.md) |

## Limitations

- **Accuracy on real invoices has not been measured.** The labelled set is synthetic and much cleaner
  than a crumpled receipt. Run the evaluation with real, private samples before relying on it.
- Confidence scores are the model's own estimate, not a calibrated probability.
- One photo is one invoice. Multi-page invoices must be sent as a PDF.
- Credit notes are stored as printed. They are not subtracted from the totals automatically.
- Only UYU and USD, with no conversion between them.
- Excel may show 12-digit RUTs in scientific notation; import the column as text to avoid it.
- CSV columns still have to be agreed with the accountant.

## License

MIT
