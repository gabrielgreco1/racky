"""O aplicativo de conversa do time, com um endereço de entrada como o do Slack. Guarda TODA mensagem: a repetida aparece repetida."""

from __future__ import annotations

import json
import secrets
import time
from typing import Any

from tests.live.world.site import Answer, Ask, Site, page, route


class Chat(Site):
    name, host = "chat", "hooks.birdsong.localhost"

    def __init__(self, port: int = 0):
        super().__init__(port)
        self.messages: list[dict[str, Any]] = []
        self.path = f"/services/T{secrets.token_hex(4).upper()}/B{secrets.token_hex(4).upper()}/{secrets.token_urlsafe(18)}"

    @property
    def address(self) -> str:
        return self.url + self.path

    @route("POST", r"/services/(.+)")
    def receive(self, ask: Ask, rest: str) -> Answer:
        if not secrets.compare_digest(f"/services/{rest}".encode(), self.path.encode()):
            return Answer(403, "invalid_token")
        said = ask.json()
        if said is None and "payload" in ask.form():  # o jeito antigo, que o Slack também aceita: o JSON dentro de um formulário
            try:
                said = json.loads(ask.form()["payload"])
            except ValueError:
                pass
        if not isinstance(said, dict):
            return Answer(400, "invalid_payload")
        if not isinstance(said.get("text"), str) or not said["text"].strip():
            return Answer(400, "no_text")
        self.messages.append({"at": time.time(), "text": said["text"], "payload": said})
        return Answer(200, "ok")

    @route("GET", "/(?:docs)?")
    def show_docs(self, ask: Ask) -> Answer:
        return Answer(200, page("chat.html", base=self.url))
