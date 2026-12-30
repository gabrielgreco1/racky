"""O State e a espera da fila no Google Cloud contra o emulador oficial do Firestore. O resto do lugar continua de mentira.

O emulador não confere permissão, não cobra e não apaga o que venceu. O prazo é conferido por nós, então o relógio pode ser o de mentira.
"""

import unittest
import uuid
import warnings

from racky import http
from racky.places.gcp.api import Google
from racky.places.gcp.ports import place
from racky.places.gcp.token import Token
from tests.fakes.gcp import live
from tests.fakes.gcp.server import PROJECT, FakeGoogle
from tests.ports_contract import PortsContract
from tests.test_gcp_ports import NAMES

OWNER = "owner"  # o emulador só abre tudo para este token
ROOT = f"projects/{PROJECT}/databases/(default)/documents"
KIND = "racky-hotel-prices"


@unittest.skipIf(live.missing_firestore(), live.missing_firestore())
class OnTheEmulator(PortsContract, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = cls.enterClassContext(live.firestore())
        # As threads do contrato terminam com a conexão delas aberta, e o Python a fecha.
        cls.enterClassContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))

    def setUp(self):
        self.cloud = FakeGoogle().__enter__()
        self.addCleanup(self.cloud.__exit__)
        self.cloud.tokens = [OWNER]
        google = Google(Token(lambda: (OWNER, 3600)), {**self.cloud.addresses(), "firestore": self.url})
        self.addCleanup(google.close)
        names = {**NAMES, "database": f"racky-{uuid.uuid4().hex[:12]}"}
        self.here = place(google, "hotel-prices", names, now=self.cloud.now)

    def place(self):
        return self.here

    def wait(self, seconds):
        self.cloud.pass_time(seconds)

    def test_keys_of_every_kind_keep_their_order(self):
        keys = [".", "..", "...", "/", "a", "a+b", "a-b", "a.", "a.b", "a./b", "a/", "a/b", "a//b", "a/.b", "a0", "a:b", "a=b", "a@b", "aZ", "a_b",
                "__a__", "ab", "z" * 512]
        for key in keys:
            self.here.state.put("odd/part.one", key, {"key": key})
        self.assertEqual([doc.key for doc in self.here.state.list("odd/part.one", limit=7)], sorted(keys)[:7])
        self.assertEqual([doc.data["key"] for doc in self.here.state.list("odd/part.one")], sorted(keys))
        for i in range(len(keys) - 1):
            low, high = sorted(keys)[i], sorted(keys)[i + 1]
            self.assertEqual([doc.key for doc in self.here.state.list("odd/part.one", after=low, until=high)], [high])
        self.assertEqual(self.here.state.list("odd/part.one", after="b", until="a"), [])
        self.assertEqual(self.here.state.get("odd/part.one", "a//b").data, {"key": "a//b"})

    def test_a_document_of_300_kb_and_text_no_database_likes(self):
        data = {"big": "ã" * 150_000, "half": "\ud83d", "odd": "\ufffe\uffff\x00\x7f", "emoji": "\U0001f600", "quote": '\\"'}
        self.here.state.put("row", "big", data)
        self.assertEqual(self.here.state.get("row", "big").data, data)

    def test_names_of_sums_may_be_anything(self):
        amounts = {"dest:bq-main": 1, "a.b": 2, "with `tick`": 3, "back\\slash": 4, "ção": 5}
        self.assertEqual(self.here.state.add("count", "total", amounts), amounts)
        self.assertEqual(self.here.state.add("count", "total", {"a.b": 10}), {**amounts, "a.b": 12})
        self.assertEqual(self.here.state.get("count", "total").data, {**amounts, "a.b": 12})


@unittest.skipIf(live.missing_firestore(), live.missing_firestore())
class TheFakeIsLikeTheEmulator(unittest.TestCase):
    """Os mesmos pedidos nos dois: a resposta tem o mesmo formato, o mesmo status e o mesmo nome de erro."""

    def test_same_answers(self):
        with live.firestore() as url, FakeGoogle() as cloud:
            cloud.tokens = [OWNER]
            real, fake = play(url), play(cloud.addresses()["firestore"])
        for step, (one, other) in enumerate(zip(real, fake, strict=True)):
            self.assertEqual(one, other, f"step {step}")


def play(url):
    """Os status e a forma das respostas de uma conversa que passa por todas as regras que o Racky usa."""
    client = http.Client(headers={"authorization": f"Bearer {OWNER}"}, tries=1)
    name, times, said = f"{ROOT}/racky/hotel-prices/parts/klock/{KIND}/kflush", [], []

    def ask(path, body):
        answer = client.post(f"{url}/{ROOT}{path}", json=body, ok=range(600))
        said.append((answer.status, shape(answer.json())))
        return answer.json()

    def write(rule=None, text="{}", **more):
        done = ask(":commit", {"writes": [{"update": {"name": name, "fields": {"data": {"stringValue": text}}}, **more,
                                           **({"currentDocument": rule} if rule else {})}]})
        times.append(done["writeResults"][0].get("updateTime") if "writeResults" in done else None)

    def delete(rule=None):
        ask(":commit", {"writes": [{"delete": name, **({"currentDocument": rule} if rule else {})}]})

    ask(":batchGet", {"documents": [name]})
    ask(":listCollectionIds", {})
    write({"exists": False})
    ask(":listCollectionIds", {})
    write({"exists": False})
    write()                               # nada mudou: a hora fica
    said.append(times[0] == times[2])
    write({"updateTime": times[0]}, "[1]")
    write({"updateTime": times[0]}, "[2]")
    ask(":batchGet", {"documents": [name]})
    delete({"updateTime": times[0]})
    delete({"updateTime": times[3]})
    delete({"updateTime": times[3]})
    delete()
    write({"updateTime": times[3]})
    write(text="x" * 1_048_488)
    write(updateTransforms=[{"fieldPath": "sum.`a b`", "increment": {"integerValue": "2"}}, {"fieldPath": "sum.c", "increment": {"integerValue": "3"}}])
    write(updateTransforms=[{"fieldPath": "sum.a b", "increment": {"integerValue": "2"}}])
    ask(":batchGet", {"documents": [name]})
    every, here = {"from": [{"collectionId": KIND}]}, "/racky/hotel-prices/parts"
    ask(f"{here}/klock:runQuery", {"structuredQuery": every})
    ask(f"{here}/kempty:runQuery", {"structuredQuery": every})
    ask(f"{here}/klock:runQuery", {"structuredQuery": {**every, "limit": 0}})
    for kind in (KIND, "racky-stock"):  # o que o plano pergunta: há algum documento deste pipeline?
        ask(":runQuery", {"structuredQuery": {"from": [{"collectionId": kind, "allDescendants": True}], "limit": 1}})
    ask(f"{here}/klock:runAggregationQuery",
        {"structuredAggregationQuery": {"structuredQuery": every, "aggregations": [{"alias": "n", "count": {}}]}})
    client.close()
    return said


def shape(value):
    """A forma de uma resposta: horas viram "time", o texto de um erro some, o resto fica."""
    if isinstance(value, list):
        return [shape(one) for one in value]
    if not isinstance(value, dict):
        return value
    if "error" in value:
        return value["error"]["status"]
    return {name: "time" if name.endswith("Time") else shape(one) for name, one in value.items()}


if __name__ == "__main__":
    unittest.main()
