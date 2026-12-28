# Deployment

One Linux server with Docker, a domain pointing to it, and ports 80 and 443 open.
`compose.prod.yaml` runs Caddy (automatic HTTPS), Gunicorn, a Celery worker, Postgres, Redis and a
daily backup.

## First deploy

1. Create a **private** S3 bucket (or any S3-compatible one) and a key that can only
   `s3:GetObject`, `s3:PutObject` and `s3:ListBucket` on it. Turn versioning on.
   Without S3, set `STORAGE_BACKEND=filesystem`: files go to the `media` volume, which you must
   back up yourself.
2. Configure:

   ```bash
   cp .env.prod.example .env.prod && chmod 600 .env.prod
   ```

   Fill in every value. The app refuses to start if a required one is missing.
3. Start:

   ```bash
   docker compose -f compose.prod.yaml --env-file .env.prod up -d --build --wait web worker caddy backup
   ```

4. Create your user:

   ```bash
   docker compose -f compose.prod.yaml --env-file .env.prod exec web python manage.py createsuperuser
   ```

5. Register the webhook:

   ```bash
   docker compose -f compose.prod.yaml --env-file .env.prod exec web python manage.py set_webhook https://facturas.example.com
   ```

6. In the admin, create one user per person and put each in a group: `socio`, `administración` or
   `contador`. The last two also need *Es staff* to enter the admin. Then select them and run
   *Generar enlace para vincular Telegram*. Send each link privately: it works once and expires in
   48 hours.

## Updates

```bash
git pull && docker compose -f compose.prod.yaml --env-file .env.prod up -d --build --wait web worker caddy backup
```

Migrations run before the new version starts. Take a backup first (below).

## Health and logs

- `/healthz`: the process is alive. `/readyz`: database and broker answer. Point an external monitor
  at `/readyz`.
- Logs are JSON on stdout. They never include invoice data, tokens or exception messages.
- Invoices stuck after an outage: `manage.py requeue_stuck_invoices`. Safe to run from cron.
- API spending: sum `estimated_cost_usd` in *Extracciones*. It is an estimate based on
  `EXTRACTION_PRICING`, so update that setting when prices or the model change.

## Backups

The `backup` service writes a dump to `./backups` every day, checks that it is readable and keeps 30
days. **That is the same disk as the database: copy the folder to another machine**, for example with
`rclone` from cron. Invoice files are in S3 and are not part of the dump.

Extra backup now:

```bash
docker compose -f compose.prod.yaml --env-file .env.prod exec backup sh /deploy/backup.sh
```

Restore into a new database first, and check it:

```bash
docker compose -f compose.prod.yaml --env-file .env.prod exec backup sh -c 'createdb restored && pg_restore --no-owner -d restored /backups/NAME.dump'
```

To switch over, change the database name in `DATABASE_URL` to `restored` and run the update command
again. Rehearse this once before you need it.

## Rotating secrets

- `TELEGRAM_WEBHOOK_SECRET`: change it, restart, run `set_webhook` again.
- `TELEGRAM_BOT_TOKEN`: `/revoke` in @BotFather, change it, restart, run `set_webhook` again.
- `DJANGO_SECRET_KEY`: changing it closes every session.
- `POSTGRES_PASSWORD`: also change it inside Postgres with `ALTER USER`; the variable is only read
  when the volume is created.

## Not included

High availability, error tracking and rate limiting on the login form. Restrict `/admin/` by IP or
VPN in `deploy/Caddyfile` if you can.
