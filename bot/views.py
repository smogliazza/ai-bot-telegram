import json
from hmac import compare_digest

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from bot.tasks import process_update

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"  # noqa: S105 - a header name


@csrf_exempt  # authenticated by the secret token, there is no browser session
@require_POST
def webhook(request: HttpRequest) -> HttpResponse:
    expected = settings.TELEGRAM_WEBHOOK_SECRET
    received = request.headers.get(SECRET_HEADER, "")
    if not expected or not compare_digest(received.encode(), expected.encode()):
        return HttpResponse(status=403)
    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)
    if not isinstance(payload, dict):
        return HttpResponse(status=400)
    # argsrepr: the payload holds personal data and must not show up in Celery's logs or events.
    process_update.apply_async(args=[payload], argsrepr="(<redacted>,)")
    return JsonResponse({"ok": True})
