from django.core.exceptions import ImproperlyConfigured

from config.env import env_required
from config.settings.base import *

DEBUG = False
SECRET_KEY = env_required("DJANGO_SECRET_KEY")
DATABASES = {"default": _database(env_required("DATABASE_URL"))}  # type: ignore[name-defined]
CELERY_BROKER_URL = env_required("REDIS_URL")
TELEGRAM_BOT_TOKEN = env_required("TELEGRAM_BOT_TOKEN")
TELEGRAM_WEBHOOK_SECRET = env_required("TELEGRAM_WEBHOOK_SECRET")

if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS is required")
if EXTRACTION_PROVIDER != "claude":
    raise ImproperlyConfigured("EXTRACTION_PROVIDER must be 'claude' in production")
ANTHROPIC_API_KEY = env_required("ANTHROPIC_API_KEY")
if STORAGE_BACKEND == "s3":
    env_required("S3_BUCKET")

# TLS ends at the reverse proxy, which must set X-Forwarded-Proto itself.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("DJANGO_SSL_REDIRECT", True)
SECURE_REDIRECT_EXEMPT = [r"^healthz$", r"^readyz$"]
SECURE_HSTS_SECONDS = env_int("DJANGO_HSTS_SECONDS", 3600)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
DEV_SEED_ENABLED = False
