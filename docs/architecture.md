# Architecture

```mermaid
flowchart LR
    U([Member on Telegram]) -->|photo or PDF| TG[Telegram]
    TG -->|webhook + secret token| W[Django web]
    W -->|update| Q[(Redis)]
    Q --> K[Celery worker]
    K -->|download file, send replies| TG
    K -->|store image| S[(S3 / MinIO / disk)]
    K -->|image| P{{ExtractionProvider}}
    P --> C[Claude vision]
    P --> F[Fake, for tests and dev]
    K --> D[(PostgreSQL)]
    A([Admin and accountant]) -->|Django Admin / REST API| W
    W --> D
    W --> S
    W -->|monthly CSV| A
```

## Apps

| App | Responsibility |
|---|---|
| `accounts` | Custom user, roles (groups), Telegram linking |
| `invoices` | Domain: models, validators, services, CSV export, admin, REST API |
| `extraction` | Provider interface, Claude and fake providers, Pydantic schema, Celery task |
| `bot` | Webhook, update handling, messages. No business rules |
| `config` | Settings per environment, logging, health checks |

The bot, the admin and the API are three thin entry points over `invoices/services.py`.

## Life of an invoice

```mermaid
stateDiagram-v2
    [*] --> received: photo stored
    received --> processing: worker claims it
    processing --> needs_review: extracted, or extraction failed
    processing --> rejected: same RUT + series + number as another invoice
    needs_review --> confirmed: a person confirms
    needs_review --> rejected: a person discards
    confirmed --> needs_review: a person edits it
    rejected --> received: the same image is sent again
    rejected --> needs_review: a wrongly read duplicate is corrected
```

`needs_review` means "waiting for a person". `validation_issues` says whether there is a problem:
an empty list is a clean extraction that only needs a tap on *Confirmar*.

## Flow of a photo

1. Telegram calls the webhook. The view checks the secret token, enqueues the update and answers
   200. No slow work happens in the request.
2. The worker identifies the user by `telegram_user_id`, downloads the file, checks its real type
   (magic bytes) and size, hashes it, and stores the image and the `Invoice` row.
3. `process_invoice` claims the row (`received` → `processing`), calls the provider and validates
   the answer. Every attempt is stored in `Extraction`.
4. Business rules produce `validation_issues`; the duplicate check runs.
5. `notify_invoice_processed` sends the summary with buttons. It is a separate task, so a Telegram
   failure never repeats a paid extraction.

## Failure handling

| Failure | Behaviour |
|---|---|
| Telegram redelivers an update | Same chat and message: no second invoice |
| Same image sent twice | `image_sha256` is unique: the bot says it already exists |
| Invalid model output | One retry with the errors, then `needs_review` |
| API down or rate limited | SDK retries, then Celery retries with backoff, then `needs_review` |
| Worker dies mid-extraction | The task is redelivered; the `processing` lease expires and it is claimed again. `manage.py requeue_stuck_invoices` does it by hand |

## Permissions

| | socio | administración | contador |
|---|---|---|---|
| Upload | yes | yes | no |
| See invoices | own | all | all |
| Correct | own, not confirmed | all | no |
| Confirm | own, only without errors | all | no |
| Discard | own, not confirmed | all | no |
| Export CSV | no | yes | yes |
