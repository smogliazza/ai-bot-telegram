import tempfile

from config.settings.base import *

SECRET_KEY = "test-only-secret-key-with-enough-length-1234567890"
ALLOWED_HOSTS = ["*"]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
MEDIA_ROOT = Path(tempfile.gettempdir()) / "impulso-test-media"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

# Hard-coded so a developer's real credentials can never be used by the test suite.
EXTRACTION_PROVIDER = "fake"
ANTHROPIC_API_KEY = ""
TELEGRAM_BOT_TOKEN = "123:TEST"
TELEGRAM_BOT_USERNAME = "impulso_test_bot"
TELEGRAM_WEBHOOK_SECRET = "test-webhook-secret"
TELEGRAM_API_BASE_URL = "http://telegram.invalid"
