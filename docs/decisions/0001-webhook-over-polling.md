# 1. Webhook in production, polling in development

**Status:** accepted

**Context.** Telegram delivers updates by webhook or by long polling.

**Decision.** Production uses a webhook served by Django. The view validates
`X-Telegram-Bot-Api-Secret-Token` in constant time, enqueues the update in Celery and answers
immediately. `manage.py run_bot` polls and exists only for development. Both paths call the same
`bot.dispatch.handle_update`.

**Consequences.** No extra always-on process, and a slow download cannot make Telegram time out and
redeliver. Production needs a public HTTPS URL. Celery is at-least-once, so handling must be
idempotent.
