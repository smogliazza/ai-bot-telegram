"""Send an invoice through the running stack and export it. Standard library only.

docker compose -f compose.yaml -f compose.e2e.yaml up -d --wait web worker
python3 scripts/e2e_smoke.py
"""

import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.request
from itertools import count
from typing import Any
from urllib.parse import urlencode

WEB, STUB, SOCIO = "http://localhost:8000", "http://localhost:8081", 101
ids = count(int(time.time()))


def webhook(content: dict[str, Any], secret: str = "e2e-secret") -> int:
    request = urllib.request.Request(
        f"{WEB}/telegram/webhook/",
        json.dumps({"update_id": next(ids), **content}).encode(),
        {"Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": secret},
    )
    try:
        return urllib.request.urlopen(request).status
    except urllib.error.HTTPError as exc:
        return exc.code


def message(**content: Any) -> dict[str, Any]:
    sender = {"id": SOCIO, "is_bot": False, "first_name": "Socio"}
    chat = {"id": SOCIO, "type": "private"}
    return {
        "message": {"message_id": next(ids), "date": 0, "chat": chat, "from": sender, **content}
    }


def tap(data: str) -> dict[str, Any]:
    base = message()["message"]
    query = {"id": str(next(ids)), "chat_instance": "1", "from": base.pop("from"), "data": data}
    return {"callback_query": {**query, "message": base}}


def photo(name: str) -> dict[str, Any]:
    return message(photo=[{"file_id": name, "file_unique_id": name, "width": 9, "height": 9}])


def log() -> list[dict[str, Any]]:
    return json.load(urllib.request.urlopen(f"{STUB}/__log"))


def send(update: dict[str, Any], expected: str, seen: list[int] = [0]) -> dict[str, Any]:  # noqa: B006
    """Send an update and wait for a new bot message containing `expected`."""
    assert webhook(update) == 200
    deadline = time.time() + 30
    while time.time() < deadline:
        calls = log()
        for call in calls[seen[0] :]:
            if expected in call.get("text", "") + call.get("caption", ""):
                seen[0] = len(calls)
                return call
        time.sleep(0.3)
    raise SystemExit(f"FAIL: no message with {expected!r}. Got: {log()[seen[0] :]}")


def button(call: dict[str, Any], label: str) -> str:
    rows = call["reply_markup"]["inline_keyboard"]
    return next(b["callback_data"] for row in rows for b in row if label in b["text"])


def main() -> None:
    assert webhook(photo("x"), secret="wrong") == 403
    print("ok  webhook rejects a wrong secret")

    summary = send(photo("01-e-factura-ferreteria.jpg"), "Total: 4.697,00")
    print("ok  photo stored in S3, extracted and summarised")
    send(tap(button(summary, "Confirmar")), "Confirmada")
    print("ok  confirmed with the button")
    send(photo("01-e-factura-ferreteria.jpg"), "ya estaba cargada")
    print("ok  duplicate image reported")

    pdf = send(photo("08-e-factura-flete-pdf.pdf"), "Total: 9.516,00")
    send(tap(button(pdf, "Corregir")), "¿qué dato querés corregir?")
    send(tap(button(pdf, "Corregir").replace("edit", "field") + ":total"), "Valor actual: 9.516,00")
    wrong = send(message(text="9.999,00"), "no coincide")
    assert "Confirmar" not in json.dumps(wrong["reply_markup"])
    print("ok  PDF corrected by hand; a wrong total blocks the member from confirming")
    send(message(text="/mes 2026-12"), "UYU 4.697,00")
    send(message(text="/exportar 2026-12"), "No tenés permiso")

    csv = export_as_contador()
    assert csv.startswith("\ufeffID;Fecha de emisión;")
    assert "Ferretería El Tornillo Ficticio SRL" in csv
    assert "TOTAL UYU" in csv
    assert "Fletes" not in csv
    print("ok  accountant downloads the CSV with only the confirmed invoice\n")
    print(csv)


def export_as_contador() -> str:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    page = opener.open(f"{WEB}/admin/login/").read().decode()
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page)
    assert token
    form = {
        "username": "contador",
        "password": "impulso-demo",
        "csrfmiddlewaretoken": token[1],
        "next": "/admin/",
    }
    opener.open(f"{WEB}/admin/login/", urlencode(form).encode())
    response = opener.open(f"{WEB}/api/invoices/export/?month=2026-12&format=csv")
    return response.read().decode("utf-8")


if __name__ == "__main__":
    main()
