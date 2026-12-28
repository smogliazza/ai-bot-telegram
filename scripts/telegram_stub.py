"""A stand-in for the Telegram Bot API, for end-to-end tests. Records what the bot sends.

GET /__log returns the recorded calls. A file_id is the name of a file in fixtures/invoices.
"""

import json
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "invoices"
LOG: list[dict[str, Any]] = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def reply(self, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/__log":
            self.reply(json.dumps(LOG).encode())
        else:
            self.reply((FIXTURES / Path(self.path).name).read_bytes(), "application/octet-stream")

    def do_POST(self) -> None:
        method = self.path.rsplit("/", 1)[-1]
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        content_type = self.headers.get("Content-Type", "")
        params: dict[str, Any] = {}
        if content_type.startswith("multipart/"):
            raw = f"Content-Type: {content_type}\r\n\r\n".encode() + body
            for part in BytesParser(policy=default).parsebytes(raw).iter_parts():
                name = str(part.get_param("name", header="content-disposition"))
                params[name] = (part.get_payload(decode=True) or b"").decode("utf-8")
                if part.get_filename():
                    params["filename"] = part.get_filename()
        else:
            params = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        if "reply_markup" in params:
            params["reply_markup"] = json.loads(params["reply_markup"])
        result: Any = True
        if method == "getFile":
            name = params["file_id"]
            result = {"file_id": name, "file_unique_id": name, "file_path": name}
        elif method in ("sendMessage", "editMessageText", "sendDocument"):
            LOG.append({"method": method, **params})
            chat = {"id": int(params["chat_id"]), "type": "private"}
            result = {"message_id": 1000 + len(LOG), "date": 0, "chat": chat, "text": "x"}
        self.reply(json.dumps({"ok": True, "result": result}).encode())


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
