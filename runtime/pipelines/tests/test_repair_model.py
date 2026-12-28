"""Um modelo de mentira que fala o formato exato de cada nuvem e segue um roteiro, e o cliente que fala com ele (`racky/repair/claude.py`).

    model = Model(self, "bedrock", [tool("read", path="pipeline/steps.py"), tool("test", says="...")])
    think.run(files, model.endpoint, job)

O modelo confere cada pedido como o serviço confere, e responde 400 ao que ele recusaria: campo a mais, conversa em que algo de antes mudou, ferramenta sem
resultado. Os formatos são os das páginas da Anthropic para Amazon Bedrock, Google Cloud e Microsoft Foundry, lidas em 2026-12-28.
"""

from __future__ import annotations

import itertools
import json
import unittest
from collections.abc import Iterable
from typing import Any

from racky.repair import claude
from racky.repair.claude import Client, Endpoint, Stopped
from tests.helpers import FakeServer, Seen

PATHS = {"bedrock": "/model/global.anthropic.claude-opus-5-6/invoke",
         "vertex": "/v1/projects/p/locations/global/publishers/anthropic/models/claude-opus-5-6:rawPredict", "foundry": "/anthropic/v1/messages"}
VERSIONS = {"bedrock": "bedrock-2023-05-31", "vertex": "2026-10-21"}
FIELDS = {"max_tokens", "system", "tools", "messages", "output_config"}
Said = dict[str, Any]


def tool(name: str, **given: Any) -> Said:
    return {"type": "tool_use", "name": name, "input": given}


def refused(status: int, kind: str, text: str = "no", headers: dict[str, str] | None = None, **error: Any) -> tuple[Any, ...]:
    return status, {"type": "error", "error": {"type": kind, "message": text, **error}, "request_id": "req_1"}, headers or {}


class Model:
    """`script`: uma ferramenta, uma lista delas, um texto (acaba a vez), uma resposta HTTP pronta, ou uma função que recebe o pedido e devolve uma dessas."""

    def __init__(self, test: unittest.TestCase, shape: str, script: Iterable[Any], usage: Said | None = None):
        self.shape, self.asked, self.wrong = shape, list[Said](), list[str]()
        self._script, self._ids, self._sent = iter(script), itertools.count(1), list[Any]()
        self._usage = usage or {"input_tokens": 100, "output_tokens": 200, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 3000}
        self.server = test.enterContext(FakeServer(self._answer))
        self.signed: list[tuple[str, str, bytes]] = []
        self.endpoint = Endpoint(self.server.url + PATHS[shape], shape, self._sign)
        test.addCleanup(lambda: test.assertEqual(self.wrong, []))

    def _sign(self, method: str, url: str, body: bytes) -> dict[str, str]:
        self.signed.append((method, url, body))
        return {"Authorization": f"signed {len(body)}"}

    def _answer(self, seen: Seen) -> tuple[Any, ...]:
        body = json.loads(seen.body)
        if why := self._refuses(seen, body):
            self.wrong.append(why)
            return refused(400, "invalid_request_error", why)
        self.asked.append(body)
        said = next(self._script, "I have nothing more to do.")
        said = said(body) if callable(said) else said
        if isinstance(said, tuple):
            return said
        stop = "end_turn" if isinstance(said, str) else "tool_use"
        given = [{"type": "text", "text": said}] if isinstance(said, str) else said if isinstance(said, list) else [said]
        if given and "stop" in given[-1]:
            stop = given[-1]["stop"]
            given = given[:-1]
        content = [{"type": "thinking", "thinking": "", "signature": f"sig-{next(self._ids)}"},
                   *({**one, "id": f"toolu_{next(self._ids)}"} if one["type"] == "tool_use" else one for one in given)]
        self._sent = [*_bare(body["messages"]), {"role": "assistant", "content": content}]
        return 200, {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "content": content, "stop_reason": stop,
                     "stop_sequence": None, "usage": self._usage}

    def _refuses(self, seen: Seen, body: Said) -> str:
        """Por que o serviço recusaria este pedido."""
        extra = {"bedrock": {"anthropic_version"}, "vertex": {"anthropic_version"}, "foundry": {"model"}}[self.shape]
        messages = body["messages"]
        results = [one["tool_use_id"] for one in messages[-1]["content"] if one["type"] == "tool_result"]
        asked = [one["id"] for one in self._sent[-1]["content"] if one["type"] == "tool_use"] if self._sent else []
        checks = {
            f"the path {seen.path}": seen.path == PATHS[self.shape], "the method": seen.method == "POST",
            f"the fields {sorted(body)}": set(body) == FIELDS | extra, "the version": body.get("anthropic_version") == VERSIONS.get(self.shape),
            "the version header": seen.headers.get("anthropic-version") == ("2026-10-21" if self.shape == "foundry" else None),
            "the model": body.get("model") == ("claude-opus-5-6" if self.shape == "foundry" else None), "the key": "x-api-key" not in seen.headers,
            "the signature": seen.headers.get("authorization") == f"signed {len(seen.body)}",
            "the roles": [one["role"] for one in messages] == [("user", "assistant")[at % 2] for at in range(len(messages))],
            "the breakpoints": json.dumps(body).count('"cache_control"') <= 4, "the effort": body["output_config"] == {"effort": "medium"},
            "the first messages changed": _bare(messages)[:len(self._sent)] == self._sent, "a tool without its result": len(messages) == 1 or results == asked,
            "the instruction or the tools changed": not self.asked or (body["system"], body["tools"]) == (self.asked[0]["system"], self.asked[0]["tools"])}
        return "; ".join(what for what, fine in checks.items() if not fine)


def _bare(messages: list[Said]) -> list[Said]:
    """Sem as marcas de guardar, que não contam como mudança."""
    return [{**one, "content": [{name: value for name, value in block.items() if name != "cache_control"} for block in one["content"]]} for one in messages]


class Talk(unittest.TestCase):
    """Uma conversa com o relógio parado."""

    def setUp(self) -> None:
        self.at, self.slept = 0.0, list[float]()
        self.messages: list[Said] = [{"role": "user", "content": [{"type": "text", "text": "It broke."}]}]

    def client(self, model: Model, usd: float = 1.0, until: float = 1200) -> Client:
        def sleep(seconds: float) -> None:
            self.slept.append(seconds)
            self.at += seconds
        return Client(model.endpoint, usd, until, clock=lambda: self.at, sleep=sleep)

    def ask(self, client: Client) -> Said:
        return client.ask("Repair it.", [{"name": "read", "description": "A file.", "input_schema": {"type": "object"}}], self.messages)

    def test_each_cloud_in_its_own_words(self):
        for shape in PATHS:
            with self.subTest(shape):
                self.setUp()
                model = Model(self, shape, [tool("read", path="a"), "Done."])
                client = self.client(model)
                first = self.ask(client)
                self.assertEqual((first["stop_reason"], [one["type"] for one in first["content"]]), ("tool_use", ["thinking", "tool_use"]))
                self.messages += [{"role": "assistant", "content": first["content"]},
                                  {"role": "user", "content": [{"type": "tool_result", "tool_use_id": first["content"][1]["id"], "content": "x"}]}]
                self.assertEqual(self.ask(client)["stop_reason"], "end_turn")
                self.assertEqual(client.tokens, {"in": 200, "out": 400, "cache_write": 2000, "cache_read": 6000})
                self.assertAlmostEqual(client.spent, 2 * (100 * 4 + 200 * 20 + 1000 * 5 + 3000 * 0.2) / 1e6)
                self.assertEqual([body for _, _, body in model.signed], [seen.body for seen in model.server.seen], "what is signed is what is sent")

    def test_the_prices_say_where_they_came_from(self):
        prices = json.loads(claude.PRICES.read_text("utf-8"))
        self.assertEqual(prices["model"], claude.MODEL)
        for shape in PATHS:
            self.assertRegex(prices[shape]["page"], "^https://")
            self.assertRegex(prices[shape]["read_on"], r"^\d{4}-\d\d-\d\d$")

    def test_a_region_costs_more_than_the_world(self):
        model = Model(self, "bedrock", [])
        here = Endpoint(model.endpoint.url.replace("global.", "us."), "bedrock", model.endpoint.headers)
        there, near = (Client(one, 1.0, 100, clock=lambda: 0.0, sleep=lambda _: None)._price() for one in (model.endpoint, here))
        self.assertAlmostEqual(near["output"], there["output"] * 1.1)

    def test_too_many_requests_and_too_busy(self):
        model = Model(self, "vertex", [refused(429, "rate_limit_error", headers={"retry-after": "7"}), refused(529, "overloaded_error"), "Done."])
        client = self.client(model)
        self.assertEqual(self.ask(client)["stop_reason"], "end_turn")
        self.assertEqual(self.slept[0], 7)
        self.assertEqual(client.tokens["out"], 200, "a refused request costs nothing")
        always = self.client(Model(self, "vertex", [refused(529, "overloaded_error")] * 20))
        with self.assertRaisesRegex(Stopped, "too busy"):
            self.ask(always)
        self.assertEqual(always.spent, 0)

    def test_what_asking_again_does_not_solve(self):
        for answer, why in ((refused(403, "permission_error", "Not enabled"), r"did not let the repair use Claude \(403\). Not enabled"),
                            (refused(400, "invalid_request_error", "This model requires 30-day data retention."), "allow 30-day data retention"),
                            ((403, {"message": "You don't have access to the model."}, {}), "You don't have access"),
                            (refused(429, "rate_limit_error", details={"error_code": "enforced_spend_limit_reached"}), "spending limit of your cloud"),
                            (refused(429, "rate_limit_error", headers={"x-should-retry": "false"}), "429")):
            with self.subTest(why):
                model = Model(self, "bedrock", [answer, "Done."])
                with self.assertRaisesRegex(Stopped, why):
                    self.ask(self.client(model))
                self.assertEqual(len(model.asked), 1)

    def test_half_an_answer_costs_all_that_it_could(self):
        model = Model(self, "foundry", [(200, '{"id": "msg_1", "content": [{"type": "te', {}), "Done."])
        client = self.client(model)
        self.ask(client)
        self.assertGreater(client.spent, claude.MOST_OUT * 20 / 1e6)
        broken = self.client(Model(self, "foundry", [(200, "<html>", {})] * 9), usd=50)
        with self.assertRaisesRegex(Stopped, "could not be read"):
            self.ask(broken)

    def test_it_stops_before_the_money_does(self):
        model = Model(self, "bedrock", [tool("read", path="a")] * 50, usage={"input_tokens": 9000, "output_tokens": 4000})
        client = self.client(model, usd=0.5)
        client.limit = "Stopped at your limit of US$ 2 a day."
        with self.assertRaisesRegex(Stopped, "Stopped at your limit of US"):
            while True:
                said = self.ask(client)
                self.messages += [{"role": "assistant", "content": said["content"]},
                                  {"role": "user", "content": [{"type": "tool_result", "tool_use_id": said["content"][1]["id"], "content": "x" * 5000}]}]
        self.assertGreater(client.spent, 0.2)
        for asked in model.asked:      # o pior caso de cada pedido cabia
            self.assertLessEqual(asked["max_tokens"] * 20 / 1e6, 0.5)
        self.assertLessEqual(client.spent, 0.5)
        with self.assertRaises(Stopped):
            self.ask(self.client(Model(self, "bedrock", ["Done."]), usd=0.05))

    def test_it_stops_before_the_time_does(self):
        model = Model(self, "bedrock", ["Done."])
        with self.assertRaisesRegex(Stopped, "in time"):
            self.ask(self.client(model, until=10))
        self.assertEqual(model.asked, [])
