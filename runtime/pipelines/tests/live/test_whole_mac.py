"""A prova inteira neste Mac: a empresa de mentira, o serviço de verdade (uma cópia, como o app a põe) e o app de mentira do outro lado da ponte.

De nada até a tabela certa, e depois o que acontece na vida: o dia seguinte, uma tabela de preços nova, logins que vencem, a loja fora do ar, um valor
que não dá para ler e um site que mudou, cada um com o conserto que a pessoa pede. O agente é o script `_agent`, com o código certo; tudo que o julga é
de verdade. Quem diz se a tabela está certa é o mundo, que não sabe que o Racky existe.

    python3 -m tests.run whole_mac --live
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from tests.fake_app import FakeApp
from tests.live import proof
from tests.live.world import World
from tests.live.world.database import programs
from tests.test_control_computers import PYTHON, Machine

RUNTIME, NAME, CERTIFICATES = Path(__file__).resolve().parents[2], "northwind-orders", "/etc/ssl/cert.pem"
ASK = ("Every order from the shop, the price lists our supplier e-mails me and the website of the carrier, in one clean table. "
       "Tell me when something is late.")
READS = 2.0   # segundos: ninguém aprova o que acabou de aparecer, e o serviço também não deixa

# O que um agente certo escreveria. Na loja: um total que não é número é a conta que o próprio pedido traz, como a documentação dela diz.
TOTAL = '''{"orders": [{**order, **_total(order), "_deleted": order["status"] == "deleted"} for order in orders]}


def _total(order):
    """Um pedido editado à mão vem com o total em palavras. As partes da conta continuam nele."""
    if order["status"] == "deleted" or order["total_cents"] is not None:
        return {}
    cents = _cents(order["subtotal"]) - _cents(order["discount"]) + _cents(order["shipping"])
    return {"total": f"R$ {cents // 100},{cents % 100:02}"}


def _cents(text):
    return int("".join(letter for letter in text if letter.isdigit()))
'''
# No site: o endereço e os nomes mudaram, e o que sai do conector continua igual.
SITE = (("/portal/api/envios", "/api/v2/remessas"), ('page["envios"]', 'page["items"]'), ('page["paginas"]', 'page["meta"]["pages"]'), ('one["codigo"]', 'one["rastreio"]'),
        ('one["entrega"]', 'one["entregue_em"]'), ('{"pagina": number, "por_pagina": 100}', '{"page": number, "size": 50}'),
        ('{**one, "order_id": one["pedido"].removeprefix("NW-").lstrip("0")}',
         '{"order_id": one["referencia"].removeprefix("NW-").lstrip("0"), "codigo": one["rastreio"], "situacao": one["status"], "postagem": one["coletado_em"], '
         '"previsao": one["prazo"], "entrega": one["entregue_em"]}'))
REPAIRS = {"shop": ("northwind", ((re.compile(r'\{"orders": \[\{\*\*order, "_deleted".*\n'), TOTAL),), "A loja mandou um total em palavras. Agora faço a conta com as partes dele."),
           "carrier": ("andorim", SITE, "O site da Andorim mudou de endereço e de nomes. Agora leio a lista nova, com as mesmas informações.")}


class Life:
    """O serviço numa cópia, com o certificado deste mundo, e a pessoa com o app aberto."""

    def __init__(self, test: unittest.TestCase, folder: Path, world: World):
        self.test, self.world, self.about, self.failed = test, world, world.about(), []
        copy, self.home = folder / "runtime", folder / "home"
        shutil.copytree(RUNTIME, copy, ignore=shutil.ignore_patterns("__pycache__", "tests", "fixtures"))
        bundle, sandbox = copy / "racky/dev-cert.pem", copy / "racky/places/mac/sandbox.py"
        bundle.write_bytes(Path(CERTIFICATES).read_bytes() + b"\n" + Path(self.about["mail"]["ca_file"]).read_bytes())
        text = sandbox.read_text("utf-8")
        test.assertEqual(text.count(f'"{CERTIFICATES}"'), 1)
        sandbox.write_text(text.replace(f'"{CERTIFICATES}"', json.dumps(str(bundle))), "utf-8")
        (self.home / "user").mkdir(parents=True)
        self.said = folder / "service.err"
        env = {"HOME": str(self.home / "user"), "USER": "ana", "LANG": "en_US.UTF-8", "TMPDIR": str(self.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
               "RACKY_CONTROL_DEV": "1", "RACKY_GIT": shutil.which("git") or ""}
        with self.said.open("wb") as out:
            self.service = subprocess.Popen([sys.executable, "-I", "-B", str(copy / "start.py"), "--home", str(self.home / "racky")], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=out, env=env)
        test.addCleanup(self.end)
        key = secrets.token_urlsafe(32)
        assert self.service.stdin and self.service.stdout
        self.service.stdin.write(json.dumps({"app_key": key, "version": "0.4.0", "automation": False}).encode() + b"\n")
        self.service.stdin.flush()
        port = json.loads(self.service.stdout.readline())["port"]
        self.agent_key = json.loads((self.home / "racky/pipelines/service.json").read_text())["agent_token"]
        self.app = test.enterContext(FakeApp(port, key))
        self.app.on |= {"open": self._browser, "window.sign_in": self._window, "person.confirm": {"ok": True}, "session.start": self._session,
                        "session.tell": self._told, "session.end": None, **Machine(test, PYTHON or sys.executable).ops()}

    def end(self) -> None:
        """O app fechou: o serviço para sozinho, e leva tudo com ele."""
        assert self.service.stdin and self.service.stdout
        self.service.stdin.close()
        try:
            self.service.wait(15)
        except subprocess.TimeoutExpired:
            self.service.kill()
            self.service.wait()
            raise AssertionError("the service did not stop with the app") from None
        finally:
            self.service.stdout.close()

    # O app ------------------------------------------------------------------------------------------------------------------------------
    def _later(self, do: Callable[..., None], *args: Any) -> None:
        def work() -> None:
            try:
                do(*args)
            except Exception as error:  # noqa: BLE001  quem conta é o teste, que está em outra thread
                self.failed.append(f"{do.__name__}: {error!r}")
        threading.Thread(target=work, daemon=True).start()

    def _browser(self, args: dict[str, Any]) -> None:
        """A página da loja abriu no navegador da pessoa: ela entra e diz sim."""
        def sign_in() -> None:
            browser, shop = proof.Browser(), self.about["shop"]
            browser.go(args["url"])
            browser.fill(email=shop["email"], password=shop["password"])
            browser.fill("Allow")
        self._later(sign_in)

    def _window(self, args: dict[str, Any]) -> dict[str, Any]:
        browser, carrier = proof.Browser(), self.about["carrier"]
        browser.go(args["address"])
        browser.fill(usuario=carrier["user"], senha=carrier["password"])
        return {"cookies": browser.cookies(), "agent": "Mozilla/5.0 (Macintosh) Racky"}

    def _session(self, args: dict[str, Any]) -> dict[str, Any]:
        id = f"s-{len(self.app.asked)}"
        if args["mode"] == "repair":
            self._later(self._agent, id, Path(args["folder"]))
        return {"session": id, "terminal": f"t-{id}", "state": "working", "text": None}

    def _told(self, args: dict[str, Any]) -> dict[str, Any]:
        if "not good yet" in args["text"]:
            self.failed.append(args["text"])
        return {"how": "typed"}

    def _agent(self, session: str, folder: Path) -> None:
        """Um conserto: muda o que quebrou em `code/`, escreve à pessoa em SAYS.md e termina a vez."""
        node = re.search(r"\bcarrier\b|\bshop\b", (folder / "evidence/error.md").read_text())
        assert node, "error.md does not say what broke"
        app, changes, says = REPAIRS[node[0]]
        file = folder / f"code/connectors/{app}/connector.py"
        text = file.read_text("utf-8")
        for old, new in changes:
            changed = old.sub(lambda _: new, text) if isinstance(old, re.Pattern) else text.replace(old, new)
            assert changed != text, f"{old} is not in the code"
            text = changed
        file.write_text(text, "utf-8")
        (folder / "SAYS.md").write_text(says, "utf-8")
        time.sleep(1)
        for state, said in (("working", ""), ("idle", "Done.")):
            self.app.push(f"session/{session}", {"state": state, "text": "", "said": said})

    # A pessoa e o agente ----------------------------------------------------------------------------------------------------------------
    def ask(self, method: str, path: str, body: Any = None, key: str = "") -> Any:
        line = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=90)
        try:
            line.request(method, path, None if body is None else json.dumps(body), {"Authorization": f"Bearer {key or self.app.app_key}", "Content-Type": "application/json"})
            answer = line.getresponse()
            found = json.loads(answer.read() or b"null")
        finally:
            line.close()
        self.test.assertEqual(answer.status, 200, f"{method} {path}: {found}")
        return found

    def click(self, id: str, **args: Any) -> Any:
        return self.ask("POST", f"/api/pipelines/{NAME}/actions", {"id": id, "args": args})

    def racky(self, *args: str) -> str:
        """`racky pipeline ...`, no terminal do agente."""
        found = self.ask("POST", "/api/cli", {"args": args, "cwd": str(self.home / f"user/Racky/pipelines/{NAME}"), "terminal": "t-1"}, self.agent_key)
        self.test.assertEqual(found["code"], 0, f"racky pipeline {' '.join(args)}: {found['out']}{found['err']}")
        return found["out"]

    def sign_in(self, node: str) -> None:
        """A folha de login, até ela dizer que deu certo."""
        given = {**self.about["shop"], **self.about["postgres"]} if node in ("shop", "orders") else \
            {**self.about["mail"], "host": f"{self.about['mail']['host']}:{self.about['mail']['tls_port']}"}
        id = self.click("sign_in", node=node)["open"].removeprefix("sign-in/")

        def done() -> bool:
            sheet = self.ask("GET", f"/api/sign-in/{id}")
            self.test.assertNotEqual(sheet["state"], "failed", sheet["text"])
            button = next((one for one in sheet["actions"] if one["style"] == "primary"), None)
            if sheet["state"] in ("app", "key", "window", "confirm") and button:
                self.ask("POST", f"/api/sign-ins/{id}", {"id": button["id"], "args": button.get("args") or {}, "values": {
                    field["id"]: str(given[field["id"]]) for field in sheet["fields"] or () if field["id"] in given}})
            return sheet["state"] == "done"
        self.until(done, 30, f"the sign-in of {node}", every=0.4)

    def approve(self, tab: str, action: str, seconds: float) -> None:
        """Abre a caixa, lê e aprova o que está escrito nela."""
        def button() -> Any:
            line = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=30)
            try:
                line.request("GET", f"/api/panel/{NAME}/{tab}", headers={"Authorization": f"Bearer {self.app.app_key}"})
                answer = line.getresponse()
                doc = json.loads(answer.read())
            finally:
                line.close()
            return answer.status == 200 and next((one for one in doc["actions"] if one["id"] == action and not one.get("off")), None)
        found = self.until(button, seconds, f"{action} in {tab}", every=1)
        time.sleep(READS)
        self.click(action, **found["args"])

    def repair(self) -> None:
        """O primeiro conserto o Racky começa sozinho; o de um erro mais velho que o código no ar, a pessoa pede. Os dois ela lê e aprova."""
        def ready() -> str:
            fixes = {one["node"]: one for one in self._repairs() if one["incident"] in self.broken().values()}
            if not any(one["state"] in ("working", "testing", "ready") for one in fixes.values()):
                with contextlib.suppress(AssertionError):    # o Racky começou um neste instante
                    self.click("fix.start", incident=next(id for node, id in self.broken().items() if node not in fixes))
            return next((node for node, one in fixes.items() if one["state"] == "ready"), "")
        node = self.until(ready, 90, "a fix that is ready")
        self.approve(f"steps/{node}/fix", "fix.approve", 10)
        self.until(lambda: node not in self.broken(), 30, f"{node} works again")

    def _repairs(self) -> list[dict[str, Any]]:
        return [json.loads(file.read_text()) for file in (self.home / f"racky/pipelines/{NAME}/repairs").glob("*.json")]

    def broken(self) -> dict[str, str]:
        """{o nó: o id do que quebrou}."""
        return {node: id for id, node in re.findall(r"^- ([0-9a-f]+): .* \((\w+)[,)]", self.racky("incident", NAME), re.M)}

    def until(self, true: Callable[[], Any], seconds: float, what: str, *, every: float = 2) -> Any:
        end = time.monotonic() + seconds
        while not (found := true()):
            self.test.assertEqual(self.failed, [], what)
            self.test.assertIsNone(self.service.poll(), "the service ended by itself")
            if time.monotonic() > end:
                self.test.fail(f"{what}: not in {seconds:.0f} s. {self._why()}")
            time.sleep(every)
        return found

    def right(self, seconds: float, what: str) -> None:
        self.until(lambda: self._wrong() == [], seconds, what)

    def _wrong(self) -> list[str]:
        try:
            return proof.wrong(self.world)
        except Exception as error:  # noqa: BLE001  antes da primeira gravação não há tabela
            return [str(error)]

    def _why(self) -> str:
        return "\n".join([*self._wrong()[:8], self.racky("show", NAME)[-1500:], self.said.read_text("utf-8", "replace")[-1500:]])


@unittest.skipUnless(sys.platform == "darwin", "this place is a Mac")
@unittest.skipUnless(programs() and shutil.which("openssl"), "needs the Postgres programs and openssl")
class WholeMac(unittest.TestCase):
    def test_from_nothing_to_right_rows_through_a_bad_week(self) -> None:
        with tempfile.TemporaryDirectory(prefix="racky-whole-") as temp:
            folder = Path(temp).resolve()
            with World(folder / "world", seed=7) as world:
                try:
                    self.life(Life(self, folder, world), world)
                finally:
                    self.doCleanups()                  # o serviço, os computadores e o app, antes de sumir o mundo e a pasta deles
            left = subprocess.run(["/bin/ps", "-axwwo", "command"], capture_output=True, text=True).stdout
            self.assertNotIn(str(folder), left, "something is still running")

    def life(self, life: Life, world: World) -> None:
        with self.step("from nothing to the first right rows"):
            life.ask("POST", "/api/pipelines", {"ask": ASK, "place": "mac", "client": "Northwind", "name": NAME, "agent": "claude"})
            self.draw(life, world)
            for app in ("northwind", "andorim"):
                life.racky("connector", "check", app)
                life.racky("connector", "try", app)
            life.racky("test")
            for node in ("shop", "carrier", "prices", "orders"):
                life.sign_in(node)
            life.racky("plan")
            self.assertEqual(self.tables(world), 0, "nothing exists before the person approves")
            life.approve("where/shop/plan", "plan.approve", 20)
            life.right(60, "the first rows")
        with self.step("a new day, new prices, sign-ins that expire and a shop that is off for a while"):
            world.outage("shop", 20)
            world.expire_tokens()
            world.next_day(shuffle=True)
            world.price_list()
            life.until(lambda: "sign-in to" in life.racky("show", NAME), 130, "the carrier asks for the person")
            life.sign_in("carrier")
            life.right(130, "after the sign-in")
            said = life.until(lambda: next((need["text"] for need in life.ask("GET", "/api/home")["needs"] if "late" in need["text"]), ""), 90, "the late orders")
            self.assertNotIn(".;", said)
        with self.step("a total in words and a site with another face"):
            order = str(world.break_value())
            world.carrier.change_layout()
            world.next_day()
            life.until(lambda: {"shop", "carrier"} <= life.broken().keys(), 130, "both are noticed")
            self.assertIn(f"Order {order}", life.racky("incident", NAME, life.broken()["shop"]))
            life.repair()
            life.repair()
            life.right(130, "after both repairs")
            life.until(lambda: not life.broken(), 60, "nothing is broken any more")

    @contextlib.contextmanager
    def step(self, what: str) -> Iterator[None]:
        began = time.monotonic()
        yield
        print(f"{time.monotonic() - began:5.0f} s  {what}", flush=True)

    def draw(self, life: Life, world: World) -> None:
        """O que o agente deixaria na pasta, com tudo perguntado a cada minuto: aqui ninguém espera uma hora."""
        to = life.home / f"user/Racky/pipelines/{NAME}"
        with tempfile.TemporaryDirectory() as temp:
            shutil.copytree(proof.copy(world, Path(temp)), to, dirs_exist_ok=True)
        about = json.loads((to / "pipeline.json").read_text("utf-8"))
        for node in about["nodes"]:
            if node["kind"] == "source":
                node["start"] = {"every": "1m"}
        (to / "pipeline.json").write_text(json.dumps(about, ensure_ascii=False, indent=1), "utf-8")

    def tables(self, world: World) -> int:
        try:
            return len(proof.table(world))
        except Exception:  # noqa: BLE001  não há tabela
            return 0


if __name__ == "__main__":
    unittest.main()
