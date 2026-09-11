"""A Bot API on loopback that records what it was asked and hands back what a
test queued. The real service is never reached: conftest points the API base
at a dead port, and a test that wants a bot points it here instead."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

GOOD_TOKEN = "123456:good-token"
BOT_USERNAME = "gatekeep_test_bot"


class FakeTelegram:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[dict[str, Any]] = []
        self.fail_next: tuple[int, str] | None = None
        self._next_message_id = 100
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                params = json.loads(self.rfile.read(length) or b"{}")
                _, _, rest = self.path.partition("/bot")
                token, _, method = rest.partition("/")
                status, body = fake._dispatch(token, method, params)
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    # -- what a test reads back -------------------------------------------- #

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [p for m, p in self.calls if m == method]

    def last(self, method: str = "sendMessage") -> dict[str, Any]:
        found = self.sent(method)
        assert found, f"no {method} call was made"
        return found[-1]

    def push(self, update: dict[str, Any]) -> None:
        with self._lock:
            update = {"update_id": 1000 + len(self.calls) + len(self.updates), **update}
            self.updates.append(update)

    # -- the service ------------------------------------------------------- #

    def _dispatch(self, token: str, method: str, params: dict[str, Any]) -> tuple[int, dict]:
        with self._lock:
            self.calls.append((method, params))
            if token != GOOD_TOKEN:
                return 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
            if self.fail_next is not None:
                code, desc = self.fail_next
                self.fail_next = None
                return code, {"ok": False, "error_code": code, "description": desc}
            if method == "getMe":
                return 200, {"ok": True, "result": {"id": 1, "is_bot": True,
                                                    "username": BOT_USERNAME}}
            if method == "sendMessage":
                self._next_message_id += 1
                return 200, {"ok": True, "result": {"message_id": self._next_message_id,
                                                    "chat": {"id": params.get("chat_id")}}}
            if method == "editMessageText":
                return 200, {"ok": True, "result": {"message_id": params.get("message_id")}}
            if method in ("deleteMessage", "answerCallbackQuery"):
                return 200, {"ok": True, "result": True}
            if method == "getUpdates":
                offset = params.get("offset") or 0
                due = [u for u in self.updates if u["update_id"] >= offset]
                self.updates = [u for u in self.updates if u["update_id"] < offset]
                self.updates = []
                return 200, {"ok": True, "result": due}
            return 404, {"ok": False, "error_code": 404, "description": "Not Found"}


def private_message(text: str, *, user_id: int = 777, chat_id: int | None = None,
                    first_name: str = "Jax", username: str = "jax",
                    message_id: int = 5) -> dict[str, Any]:
    return {"message": {"message_id": message_id, "text": text,
                        "chat": {"id": chat_id if chat_id is not None else user_id,
                                 "type": "private"},
                        "from": {"id": user_id, "first_name": first_name,
                                 "username": username}}}


def callback(data: str, *, user_id: int = 777, chat_id: int | None = None,
             message_id: int = 101) -> dict[str, Any]:
    return {"callback_query": {"id": "cq1", "data": data,
                               "from": {"id": user_id, "first_name": "Jax"},
                               "message": {"message_id": message_id,
                                           "chat": {"id": chat_id if chat_id is not None else user_id,
                                                    "type": "private"}}}}
