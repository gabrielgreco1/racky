"""O mundo de mentira da prova final: uma loja, uma caixa de e-mail, uma transportadora, um Postgres e o canal de avisos, tudo em 127.0.0.1.

    python3 -m tests.live.world [--folder X] [--port N] [--seed 7]     escreve os endereços e fica até o Ctrl+C
    with World(folder, seed=7) as world: ...                           o mesmo, em Python

Quem constrói um pipeline contra este mundo recebe só o que uma pessoa receberia: endereços, senhas e a documentação que está nos próprios
sites. O que sai da semente é exato: `world.expected()` é a resposta certa, e `world.compare(rows)` diz em frases o que está diferente.

    business      os dados, sorteados da semente          truth     a resposta certa, e a comparação com ela
    shop          a API da loja                           signin    login, permissão e tokens (OAuth)
    courier       os avisos da loja (webhooks)            docs      a documentação dela
    mail, imap    a caixa de e-mail e o protocolo         letters   os e-mails e as tabelas de preço
    carrier       o site da transportadora                chat      o canal de avisos do time
    database      o Postgres                              admin     o controle por HTTP, para quem conduz a prova
"""

from __future__ import annotations

import contextlib
import datetime as dt
import itertools
import shutil
import tempfile
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from tests.live.world import admin, letters, truth
from tests.live.world.business import ZONE, Business, Dice, Order
from tests.live.world.carrier import Carrier
from tests.live.world.chat import Chat
from tests.live.world.database import Database, programs
from tests.live.world.mail import Mail
from tests.live.world.shop import Shop
from tests.live.world.tls import certificate

__all__ = ["World"]


class World:
    business: Business
    shop: Shop
    carrier: Carrier
    mail: Mail
    alerts: Chat
    admin: admin.Admin
    database: Database | None = None
    ca_file: Path | None = None

    def __init__(self, folder: Path | str | None = None, *, seed: int = 7, port: int = 0, today: dt.date | None = None,
                 database: bool = True):
        """`folder`: nova ou vazia; no fim some tudo que foi posto nela. `port`: a primeira de sete em seguida; 0, portas livres.
        `today`: o dia em que o mundo começa, para um teste não depender do calendário. Numa prova com um pipeline de verdade fica vazio:
        o pipeline olha o relógio do computador. `database=False` poupa o segundo do Postgres."""
        self._given, self._seed, self._port, self._today, self._with_database = folder, seed, port, today, database
        self.skipped: dict[str, str] = {}
        self.lost: list[str] = []  # partes que caíram de propósito e não conseguiram voltar
        self._parts: dict[str, Any] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._made = self._started = False

    def __enter__(self) -> World:
        self.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.stop()

    def start(self) -> None:
        self.folder = Path(self._given or tempfile.mkdtemp(prefix="northwind-")).absolute()  # quem constrói vê este caminho em `ca_file`
        self._made, self._started = not self._given or not self.folder.exists(), True
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(self.folder.iterdir()):
            self._started = False
            raise ValueError(f"{self.folder} is not empty. Choose a new folder.")
        try:
            self._start()
        except BaseException:
            self.stop()
            raise

    def _start(self) -> None:
        if not 0 <= self._port <= 65535 - 6:
            raise ValueError(f"port {self._port} is not the first of seven in a row. Use 1024 to {65535 - 6}, or 0 for free ones.")
        ports = itertools.count(self._port) if self._port else itertools.repeat(0)
        self.business = Business(self._seed, self._today)
        self.shop, self.carrier = Shop(self.business, next(ports)), Carrier(self.business, next(ports))
        papers = certificate(self.folder / "tls")
        self.ca_file = papers[1] if papers else None
        if not papers:
            self.skipped["mail_tls"] = "This computer has no openssl, so the mailbox has no TLS port."
        self.mail = Mail(self.business, (next(ports), next(ports)), papers[0] if papers else None)
        self.alerts = Chat(next(ports))
        self.admin = admin.Admin(
            {"expected": self.expected, "alerts": lambda: self.alerts.messages, "state": self.state, "about": self.about},
            {"next-day": self.next_day, "price-list": self.price_list, "deliver": self._deliver, "compare": self.compare,
             "repeat-webhook": self.repeat_webhook, "webhooks-out-of-order": self.webhooks_out_of_order, "outage": self.outage,
             "break-value": self.break_value, "fix-value": self.fix_value, "expire-tokens": self.expire_tokens,
             "change-layout": self.carrier.change_layout}, next(ports))
        self._parts = {"shop": self.shop, "carrier": self.carrier, "mail": self.mail, "alerts": self.alerts, "admin": self.admin}
        bin = programs() if self._with_database else None
        if bin:
            self.database = self._parts["database"] = Database(self.folder / "postgres", bin, next(ports))
        elif self._with_database:
            self.skipped["database"] = "This computer has no Postgres programs (initdb, postgres and psql)."
        for part in self._parts.values():
            part.up()

    def stop(self) -> None:
        """Para tudo e apaga o que pôs na pasta. Pode ser chamado de novo, e depois de um começo pela metade."""
        if not self._started:
            return
        self._started = False
        if admin := self._parts.pop("admin", None):
            admin.down()  # antes de tudo: ninguém manda uma parte voltar no meio da parada
        for timer in self._timers.values():
            timer.cancel()
            timer.join()
        self._timers.clear()
        for part in reversed(self._parts.values()):
            part.down()
        self._parts.clear()
        for name in ("tls", "postgres"):  # só o que é nosso: outra coisa que alguém pôs aqui fica
            shutil.rmtree(self.folder / name, ignore_errors=True)
        if self._made:
            with contextlib.suppress(OSError):
                self.folder.rmdir()

    @property
    def failures(self) -> list[str]:
        """Erros nossos em qualquer parte: numa prova, tem que estar vazia."""
        sites = (self.shop, self.carrier, self.alerts, self.admin, *self.mail.doors)
        return self.lost + [text for site in sites for text in site.failures]

    # O que acontece no mundo -------------------------------------------------------------------------------------------------------
    def next_day(self, shuffle: bool = False) -> dict[str, Any]:
        """Um dia inteiro acontece: pedidos, pagamentos, envios, entregas e a correspondência.

        `shuffle`: os avisos da loja saem fora de ordem, e um em cada nove sai duas vezes.
        """
        with self.business.lock:
            now = self.business.now(int(time.time()))
            self.business.tomorrow()
            events = [self.shop.event(order, step) for order, step in self.business.happen(now)]
            self.mail.new_day(int(time.time()))
        if shuffle:
            dice = Dice(self._seed, "shuffle", self.business.today)
            events = sorted(events + events[::9], key=lambda _: dice.between(0, 1 << 30))
        for event in events:
            self.shop.publish(event)
        return {"today": self.business.today, "events": len(events)}

    def price_list(self, kind: str = "") -> int:
        """O fornecedor manda uma tabela nova agora, que passa a valer. `kind`: csv ou xlsx."""
        if kind not in ("", "csv", "xlsx"):
            raise ValueError("kind is csv or xlsx.")
        at = self.mail.after(int(time.time()))
        return self.mail.deliver(letters.price_list(self.business, at, kind), at=at)

    # O que dá errado ---------------------------------------------------------------------------------------------------------------
    def repeat_webhook(self, count: int = 1) -> str:
        """O último aviso do pedido mais novo sai `count` vezes a mais, com o mesmo número."""
        event = self.shop.history(self._newest())[-1]
        for _ in range(1 + count):
            self.shop.publish(event)
        return event["id"]

    def webhooks_out_of_order(self) -> list[str]:
        """Os avisos de um pedido que já mudou saem do último para o primeiro."""
        events = self.shop.history(self._newest("paid"))[::-1]
        for event in events:
            self.shop.publish(event)
        return [event["type"] for event in events]

    def outage(self, what: str, seconds: float) -> None:
        """Derruba uma parte agora e a traz de volta depois. Zero segundos: volta já."""
        if what not in self._parts or what == "admin":
            raise ValueError(f"what is one of: {', '.join(name for name in self._parts if name != 'admin')}.")
        if timer := self._timers.pop(what, None):
            timer.cancel()
            timer.join()
        if seconds <= 0:
            return self._parts[what].up()
        self._parts[what].down()
        self._timers[what] = timer = threading.Timer(seconds, self._back, (what,))
        timer.daemon = True
        timer.start()

    def _back(self, what: str) -> None:
        try:
            self._parts[what].up()
        except (OSError, RuntimeError) as error:  # outro programa pegou a porta: sem isto a culpa pareceria do pipeline
            self.lost.append(f"{what} did not come back: {error}")

    def break_value(self) -> int:
        """O total de um pedido vira texto ("a combinar"), como quando alguém edita à mão. Devolve o número dele."""
        order = self._newest("paid")
        self._edit(order, True)
        return order.id

    def fix_value(self) -> list[int]:
        """Todo total estragado volta ao normal."""
        orders = [order for order in self.business.orders.values() if order.broken]
        for order in orders:
            self._edit(order, False)
        return [order.id for order in orders]

    def expire_tokens(self, everything: bool = False) -> None:
        """Os tokens da loja e as sessões da transportadora vencem agora. `everything`: a loja também esquece quem entrou."""
        self.shop.expire_tokens(everything)
        self.carrier.expire_sessions()

    def _edit(self, order: Order, broken: bool) -> None:
        with self.business.lock:
            order.broken, order.done["updated"] = broken, self.business.now(int(time.time()))
            event = self.shop.event(order, "updated")
        self.shop.publish(event)

    def _newest(self, status: str = "") -> Order:
        return next(order for order in reversed(self.business.orders.values())
                    if order.done and not order.broken and status in ("", order.status))

    def _deliver(self, sender: str, subject: str, text: str, html: str = "", files: Iterable[dict[str, str]] = (),
                 folder: str = "INBOX") -> int:
        return self.mail.deliver(sender=sender, subject=subject, text=text, html=html, files=admin.files(list(files)), folder=folder)

    # A resposta certa --------------------------------------------------------------------------------------------------------------
    def expected(self) -> list[dict[str, Any]]:
        """As linhas exatas que um pipeline certo tem agora. Ver `truth.py`."""
        return truth.expected(self.business)

    def compare(self, rows: Iterable[Mapping[str, Any]], columns: Mapping[str, str | None] | None = None) -> list[str]:
        """O que `rows` tem de diferente, uma frase por linha; vazio quando está certo. `columns`: nossa coluna → o nome dela na tabela."""
        return truth.compare(self.business, rows, columns, None if self._today else dt.datetime.now(ZONE).date())

    def state(self) -> dict[str, Any]:
        """O que quem conduz a prova quer ver de relance."""
        orders = self.business.orders
        return {"today": self.business.today, "orders": len(orders), "broken": [order.id for order in orders.values() if order.broken],
                "price_lists": self.business.lists, "messages": {name: len(box.letters) for name, box in self.mail.folders.items()},
                "carrier_layout": self.carrier.layout, "alerts": len(self.alerts.messages), "failures": self.failures,
                "webhooks": [hook.url for hook in self.shop.hooks.values()], "deliveries": self.shop.courier.sent[-100:],
                "requests": {"shop": list(self.shop.requests)[-100:], "carrier": list(self.carrier.requests)[-100:]}}

    def about(self) -> dict[str, Any]:
        """Todos os endereços e senhas. Só `admin` não é para quem constrói o pipeline."""
        shop, box, base = self.shop, self.mail, self.database
        safe = {"tls_port": box.doors[1].port, "ca_file": str(self.ca_file)} if self.ca_file else {"tls_port": None, "ca_file": None}
        return {
            "shop": {"url": shop.url, "docs": f"{shop.url}/docs", "openapi": f"{shop.url}/openapi.json", "email": shop.email,
                     "password": shop.password, "client_id": shop.app.id, "client_secret": shop.app.secret},
            "mail": {"host": box.host, "port": box.doors[0].port, **safe, "user": box.user, "password": box.password, "token": box.token},
            "carrier": {"url": self.carrier.url, "user": self.carrier.user, "password": self.carrier.password},
            "postgres": base and {"host": "127.0.0.1", "port": base.port, "user": base.user, "password": base.password,
                                  "database": base.name, "url": base.url},
            "alerts": {"url": self.alerts.address, "docs": f"{self.alerts.url}/docs"},
            "admin": {"url": self.admin.url, "key": self.admin.key}, "folder": str(self.folder), "skipped": self.skipped}
