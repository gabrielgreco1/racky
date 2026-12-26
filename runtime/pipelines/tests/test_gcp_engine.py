"""O motor de verdade no Google Cloud de mentira: criado pelo `deploy.py`, com as permissões que ele deu e o código que ele publicou.

Quem chama os contêineres são o Pub/Sub e o relógio da conta de mentira. Se faltasse uma permissão ou um nome, estes testes parariam.
"""

import datetime as dt
import json
import logging
import shutil
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from racky.engine import swap
from racky.engine.core import Engine
from racky.engine.worker import InProcess
from racky.places import package
from racky.places.gcp.serve import Answer
from racky.places.gcp.names import webhook
from racky.ports import PlaceError
from tests.fakes.gcp.case import Case
from tests.fakes.gcp.containers import Processes, close

BASE = "racky-hotel-prices"
FETCH = 'def fetch(ctx):\n    yield {"orders": [{"id": 1, "total": "9.90"}, {"id": 2, "total": "5.00"}]}\n'
APP = """def fetch(ctx):
    yield {{"orders": []}}

def rows(ctx, event):
    return {{"orders": [event.body]}}

def register(ctx, address):
    print(open({0!r}, "a").write("on " + address + "\\n"))
    return {{"id": "7"}}

def unregister(ctx, registered):
    print(open({0!r}, "a").write("off " + registered["id"] + "\\n"))
"""
ONLY_EVENTS = {"store": {"start": {"webhook": True, "every": "7d"}}}  # as perguntas também contam para o teto
_REFUSED = "does not have|answered 403"


class Running(Case):
    def setUp(self):
        super().setUp()
        self.cloud.containers.real = True  # o motor inteiro, e não as três linhas de sempre
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def start(self, **changes):
        self.pipe = self.pipeline(**changes)
        self.now_at = self.made(self.pipe)
        self.place = self.deployer.connect(self.now_at)

    def engine(self):
        """O do Mac, com o login da pessoa: é ele que solta o que ficou esperando."""
        engine = Engine(self.place, self.pipe, InProcess(), self.cloud.now)
        self.addCleanup(close, engine)
        return engine

    def register(self):
        """Quem cadastra o endereço no app é o pipeline, com a mensagem que `create` deixou na fila."""
        self.minutes()
        paper = self.place.secrets.get(webhook("store"))
        self.assertIn("registered", paper)
        self.address = paper["address"]
        return self.address

    def send(self, order, *, token="very-secret-1", address=""):
        """Um aviso da loja, no endereço público."""
        path = (address or self.address).removeprefix(self.now_at.address)
        headers = {"x-store-token": token, "x-store-id": f"event-{order['id']}", "x-store-topic": "orders/create", "content-type": "application/json"}
        return self.cloud.containers.call(f"services/{BASE}-in", path, json.dumps(order).encode(), headers)

    def minutes(self, many=1):
        for _ in range(many * 6):
            self.cloud.sleep(10)
            self.cloud.containers.work_jobs()

    def rows(self):
        """O que chegou no destino."""
        file = self.root / "sheet.jsonl"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def totals(self):
        return {row["order_id"]: str(row["total"]) for row in self.rows()}


class Live(Running):
    def test_an_event_goes_from_the_store_to_the_sheet(self):
        self.start()
        self.assertRegex(self.register(), f"^{self.now_at.address}/in/store/[A-Za-z0-9_-]{{32}}$")
        order = {"id": 1, "total": "9.90"}
        self.assertEqual([self.send(order), self.send(order)], [200, 200])  # a loja manda duas vezes quando duvida
        self.assertEqual(self.rows(), [])
        self.minutes(2)
        self.assertEqual((self.totals(), len(self.rows())), ({"1": "9.90"}, 1))
        self.assertEqual([self.send(order, token="wrong"), self.send(order, address=f"{self.address[:-1]}!")], [401, 404])
        self.minutes()
        self.assertEqual((len(self.rows()), self.place.queue.depth().dead), (1, 0))

    def test_what_a_mistake_held_goes_after_the_fix(self):
        self.start(files={"steps/tidy.py": "def tidy(row):\n    return row['nothing']\n"})
        self.register()
        self.send({"id": 1, "total": "9.90"})
        self.minutes(2)
        (incident,) = self.place.state.list("incident")
        self.assertEqual((incident.data["node"], incident.data["waiting"], self.rows()), ("tidy", 1, []))
        self.pipe = self.pipeline()
        self.now_at = self.made(self.pipe, self.now_at)
        self.assertEqual(self.engine().release(incident.key), 1)
        self.minutes(2)
        self.assertEqual(self.totals(), {"1": "9.90"})
        self.assertEqual(self.place.state.get("incident", incident.key).data["waiting"], 0)

    def test_what_comes_while_paused_waits_and_then_goes(self):
        self.start()
        self.register()
        self.deployer.pause(self.now_at, True)
        self.assertEqual(self.send({"id": 7, "total": "7.00"}), 200)
        self.minutes(3)
        self.assertEqual(self.rows(), [])
        self.deployer.pause(self.now_at, False)
        self.minutes(3)
        self.assertEqual(self.totals(), {"7": "7.00"})

    def test_what_kills_the_container_every_time_can_still_be_sent_again(self):
        """Quem desiste é o Pub/Sub, depois de um dia. O motor nem chega a saber: quem avisa é o relógio."""
        self.start(nodes=ONLY_EVENTS)
        self.register()
        self.send({"id": 1, "total": "9.90"})
        ask, dying = self.cloud.containers.ask, [True]
        self.cloud.containers.ask = lambda key, request: Answer(503) if dying[0] and request.path == "/work" else ask(key, request)
        for _ in range(110):
            self.cloud.sleep(600)
        self.assertEqual((self.place.queue.depth().dead, self.rows()), (1, []))
        self.assertEqual(self.place.state.get("incident", "dead-letters").data["waiting"], 1)
        dying[0] = False
        self.assertEqual(self.engine().release("dead-letters"), 1)
        self.minutes(12)
        self.assertEqual((self.totals(), self.place.queue.depth().dead), ({"1": "9.90"}, 0))
        self.assertEqual(self.place.state.get("incident", "dead-letters").data["waiting"], 0)

    def test_the_limit_of_a_day_holds_the_rest_until_the_next(self):
        self.start(limits={"events_per_day": 2}, nodes=ONLY_EVENTS)
        self.register()
        self.cloud.pass_time(86400 - self.cloud.now() % 86400 + 3600)  # uma da manhã
        for number in range(1, 5):
            self.send({"id": number, "total": f"{number}.00"})
            self.minutes()
        for _ in range(20):
            self.cloud.sleep(3600)
        self.assertEqual(set(self.totals()), {"1", "2"})
        for _ in range(5):
            self.cloud.sleep(3600)
        self.assertEqual(self.totals(), {str(number): f"{number}.00" for number in range(1, 5)})

    def test_a_fix_changes_the_code_without_publishing(self):
        self.start()
        self.register()
        newer = self.pipeline(files={"steps/tidy.py": "def tidy(row):\n    return {**row, 'total': row['total'] * 2}\n"})
        swap.publish(self.place, package.files(newer, "gcp"), by="app", why="fix", now=self.cloud.now(), instead_of=self.now_at.code)
        self.minutes(2)
        self.send({"id": 1, "total": "9.90"})
        self.minutes(2)
        self.assertEqual(self.totals(), {"1": "19.80"})
        self.assertEqual({item.service: item.change for item in self.plan(newer, self.now_at).items if item.change != "keep"}, {})  # já vale

    def test_the_packages_of_the_pipeline_are_there(self):
        """Os do primeiro código e os de uma troca com o pipeline no ar."""
        step = "import tiny\n\n\ndef tidy(row):\n    return {**row, 'total': row['total'] * tiny.x}\n"
        self.start(files={"requirements.txt": "tiny\n", "steps/tidy.py": step})
        self.register()
        self.send({"id": 1, "total": "9.90"})
        self.minutes(2)
        self.now_at = self.made(self.pipeline(files={"requirements.txt": "tiny\n", "steps/tidy.py": step.replace("tiny.x", "tiny.x * 3")}), self.now_at)
        self.send({"id": 2, "total": "5.00"})
        self.minutes(2)
        self.assertEqual(self.totals(), {"1": "9.90", "2": "15.00"})

    def test_the_address_goes_to_the_app_and_leaves_it_with_the_pipeline(self):
        app = self.root / "app.txt"
        self.start(files={"connectors/store/connector.py": APP.format(str(app))})
        address = self.register()
        self.assertEqual(app.read_text(), f"on {address}\n")
        self.deployer.pause(self.now_at, True)  # pausado também sai
        _, left = self.removed(self.now_at)
        self.assertEqual(app.read_text(), f"on {address}\noff 7\n")
        self.assertEqual([item.name for item in left], ["(default)"])

    def test_a_source_that_leaves_the_pipeline_takes_its_address_with_it(self):
        app = self.root / "app.txt"
        connector = {"connectors/store/connector.py": APP.format(str(app))}
        self.start(files=connector)
        self.register()
        self.now_at = self.made(self.pipeline(files=connector, nodes={"store": {"start": {"every": "1h"}}}), self.now_at)
        self.assertEqual(app.read_text().splitlines()[1:], ["off 7"])
        self.assertNotIn(f"secrets/{BASE}_webhook-store", self.cloud.things)
        self.assertFalse([one for one in self.said if "may still have" in one])

    def test_a_source_that_needs_a_browser_asks_from_a_container_of_its_own(self):
        self.start(nodes={"store": {"runs": "browser", "timeout": 1800, "start": {"every": "1h"}}},
                   files={"connectors/store/connector.py": FETCH})
        self.minutes(70)
        self.assertEqual(self.totals(), {"1": "9.90", "2": "5.00"})
        (runs,) = self.cloud.jobs.values()
        self.assertGreaterEqual([run["succeededCount"] for run in runs.values()], [1])


class Scheduled(Running):
    def test_a_run_at_six_in_the_morning_with_a_long_step_in_a_container_of_its_own(self):
        self.start(mode="runs", schedule={"at": "06:00", "zone": "America/New_York"}, files={"connectors/store/connector.py": FETCH},
                   nodes={"store": {"start": None}, "tidy": {"runs": "job", "timeout": 1800}})
        here = dt.datetime.fromtimestamp(self.cloud.now(), ZoneInfo("America/New_York"))
        six = (here + dt.timedelta(days=here.hour >= 5)).replace(hour=5, minute=55, second=0)
        self.cloud.pass_time(six.timestamp() - self.cloud.now())
        self.minutes(3)
        self.assertEqual(self.rows(), [])
        self.minutes(12)
        self.assertEqual(self.totals(), {"1": "9.90", "2": "5.00"})
        self.assertNotIn(f"services/{BASE}-in", self.cloud.things)  # sem webhook não há endereço aberto
        (runs,) = self.cloud.jobs.values()
        self.assertEqual([run["succeededCount"] for run in runs.values()], [1])


class Rights(Running):
    """O que cada conta de serviço não consegue, pedindo de verdade."""

    def inside(self, key):
        return self.cloud.containers.inside(key).place

    def test_who_receives_reaches_almost_nothing(self):
        self.start()
        self.register()
        self.send({"id": 1, "total": "9.90"})
        self.minutes(2)
        receiver = self.inside(f"services/{BASE}-in")
        raw = next(name for name in self.cloud.objects[self.now_at.names["bucket"]] if name.startswith("raw/"))
        self.assertIsNotNone(receiver.secrets.get("store-main"))
        for forbidden in (lambda: receiver.files.get(raw), lambda: receiver.files.list("raw/"), lambda: receiver.files.put("code/x.zip", b""),
                          lambda: receiver.secrets.get("google-acme"), lambda: receiver.secrets.put("store-main", {})):
            with self.assertRaisesRegex(PlaceError, _REFUSED):
                forbidden()

    def test_who_works_cannot_change_the_code_or_a_typed_key(self):
        self.start()
        self.minutes()
        worker = self.inside(f"services/{BASE}-work")
        worker.secrets.put("google-acme", {"access_token": "renewed"})
        self.assertEqual(self.place.secrets.get("google-acme"), {"access_token": "renewed"})
        for forbidden in (lambda: worker.files.put(f"code/{self.now_at.version}.zip", b"other"), lambda: worker.files.delete(["code/x.zip"]),
                          lambda: worker.secrets.put("store-main", {})):
            with self.assertRaisesRegex(PlaceError, _REFUSED):
                forbidden()


class Containers(Running):
    """O caminho inteiro com cada contêiner no processo dele, começado pelo comando que está na definição, com o pacote que foi publicado."""

    containers = Processes

    def published(self):
        """O motor inteiro. Uma cópia: quem mexe nele durante o teste não muda o código entre o plano e o sim."""
        return Path(shutil.copytree(package.ENGINE, self.root / "engine", ignore=shutil.ignore_patterns("__pycache__", "library", "control")))

    def until(self, ready):
        """Aqui o relógio dos contêineres é o deste computador."""
        end = time.monotonic() + 30
        while not ready() and time.monotonic() < end:
            self.minutes()

    def test_an_event_through_every_container(self):
        fetch = FETCH + "\n\ndef rows(ctx, event):\n    return {'orders': [event.body]}\n\n\ndef register(ctx, address):\n    return {'id': '1'}\n"
        self.start(files={"connectors/store/connector.py": fetch}, nodes={"store": {"runs": "job", "start": {"webhook": True, "every": "1h"}}})
        self.register()
        self.assertEqual([self.send({"id": 9, "total": "1.00"}), self.send({"id": 9, "total": "1.00"}, token="wrong")], [200, 401])
        self.until(lambda: len(self.rows()) == 3)
        self.assertEqual(self.totals(), {"1": "9.90", "2": "5.00", "9": "1.00"})
        self.assertIsNone(next(iter(self.place.state.list("incident")), None))

    def test_code_that_breaks_at_the_start_never_takes_the_place_of_the_one_that_works(self):
        self.start()
        self.register()
        (self.root / "engine" / "engine" / "core.py").write_text("raise RuntimeError('this version is broken')\n")
        stopped = self.broken(self.pipeline(), self.now_at)
        self.assertIn("The code did not start in Google Cloud. It wrote: RuntimeError: this version is broken. The code from before is still "
                      "running.", f"{stopped}")
        self.assertEqual(self.send({"id": 1, "total": "9.90"}), 200)
        self.until(self.rows)
        self.assertEqual(self.totals(), {"1": "9.90"})
