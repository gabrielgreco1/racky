"""O pacote `azure.functions` de mentira: só o que `entry.py` usa, com os mesmos nomes e os mesmos argumentos.

`tests/live/test_azure_functions.py` faz as mesmas contas com o pacote de verdade, e prova que este aqui não mente.
"""

from __future__ import annotations

import base64
import enum
import inspect
import sys
import types
import typing
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest import mock

from racky import model
from racky.places.azure import entry


class AuthLevel(enum.Enum):
    FUNCTION = "function"
    ANONYMOUS = "anonymous"
    ADMIN = "admin"


@dataclass
class Function:
    run: Callable[..., Any]
    name: str = ""
    trigger: dict[str, Any] = field(default_factory=dict)


class FunctionApp:
    def __init__(self, http_auth_level: AuthLevel = AuthLevel.FUNCTION):
        self.level = http_auth_level
        self.functions: list[Function] = []

    def _with(self, change: Callable[[Function], None]) -> Callable[[Any], Function]:
        def wrap(run: Any) -> Function:
            made = run if isinstance(run, Function) else Function(run)
            change(made)
            if made not in self.functions:
                self.functions.append(made)
            return made
        return wrap

    def _trigger(self, **trigger: Any) -> Callable[[Any], Function]:
        def change(function: Function) -> None:
            """O Azure confere o argumento e resolve os tipos ao abrir o app. Um nome que ele não acha derruba todas as funções."""
            typing.get_type_hints(function.run)
            assert list(inspect.signature(function.run).parameters) == [trigger.get("name", "req")]
            function.trigger.update(trigger)
        return self._with(change)

    def function_name(self, name: str) -> Callable[[Any], Function]:
        return self._with(lambda function: setattr(function, "name", name))

    def route(self, route: str | None = None, methods: list[str] | None = None,
              auth_level: AuthLevel | None = None) -> Callable[[Any], Function]:
        return self._trigger(type="httpTrigger", route=route, methods=methods, authLevel=auth_level or self.level)

    def queue_trigger(self, arg_name: str, queue_name: str, connection: str) -> Callable[[Any], Function]:
        return self._trigger(type="queueTrigger", name=arg_name, queueName=queue_name, connection=connection)

    def timer_trigger(self, arg_name: str, schedule: str, run_on_startup: bool | None = None, use_monitor: bool | None = None
                      ) -> Callable[[Any], Function]:
        return self._trigger(type="timerTrigger", name=arg_name, schedule=schedule, runOnStartup=run_on_startup, useMonitor=use_monitor)


@dataclass
class HttpRequest:
    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    params: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""

    def get_body(self) -> bytes: return self.body


@dataclass
class HttpResponse:
    body: bytes | str | None = None
    status_code: int = 200
    headers: Mapping[str, str] | None = None


@dataclass
class QueueMessage:
    """Como o Azure entrega: o texto já sem o base64."""

    id: str
    body: bytes
    dequeue_count: int = 1

    def get_body(self) -> bytes: return self.body


@dataclass
class TimerRequest:
    past_due: bool = False


def deliver(cloud: Any, doors: Any) -> bool:
    """Uma mensagem da fila, como o Azure faz: esconde, tira o base64, chama a função e apaga se ela terminou bem. False: a fila acabou."""
    queues, now = cloud.queue.queues, cloud.now()
    one = next((one for one in queues["work"] if one.shown <= now), None)
    if one is None:
        return False
    one.shown, one.count = now + 600, one.count + 1
    doors.work(QueueMessage(one.id, base64.b64decode(one.text), one.count))
    if one in queues["work"]:
        queues["work"].remove(one)
    return True


@dataclass
class Host:
    """Sobe o último código publicado, com as configurações que o molde deu ao app. Cada publicação, e cada vez que o app é ligado de novo, é
    um processo novo."""

    cloud: Any
    folder: Path                     # onde abrir os pacotes
    _open: dict[tuple[int, int], Any] = field(default_factory=dict)

    @property
    def site(self) -> dict[str, Any]:
        return next(one for one in self.cloud.account.resources.values() if one["type"] == "Microsoft.Web/sites")

    @property
    def doors(self) -> Any:
        process = len(self.cloud.cli.packages), self.cloud.account.starts
        if process not in self._open:
            at, content = self.folder / "-".join(map(str, process)), self.cloud.cli.packages[-1]
            for name, data in content.items():
                (at / name).parent.mkdir(parents=True, exist_ok=True)
                (at / name).write_bytes(data)
            given = {one["name"]: one["value"] for one in self.site["properties"]["siteConfig"]["appSettings"]}
            env = {**{name: value for name, value in self.cloud.identity.items() if name != "AZURE_CLIENT_ID"}, **given,
                   "RACKY_VERSION": content["version.txt"].decode()}
            self._open[process] = self.start(at, env)
        return self._open[process]

    def start(self, at: Path, env: Mapping[str, str]) -> Any:
        return entry.Doors(model.load(at / "pipeline"), env, self.cloud.now)

    def close(self) -> None:
        """Fecha as threads dos motores que subiram aqui."""
        for doors in self._open.values():
            for inside in doors._inside.values():
                inside.engine.close()

    @property
    def running(self) -> bool:
        return bool(self.cloud.cli.packages) and self.site["properties"]["state"] == "Running"

    def receive(self, method: str, url: str, headers: Mapping[str, str], body: bytes) -> int:
        """Um pedido de fora. Só o status: o corpo da resposta é do motor."""
        return self.doors.receive(HttpRequest(method, url, headers, {}, body))[0]

    def work(self) -> None:
        """Entrega tudo que está à vista na fila."""
        while self.running and deliver(self.cloud, self.doors):
            pass

    def minute(self) -> None:
        """Passa um minuto: o relógio toca, e a fila anda."""
        self.cloud.pass_time(60)
        if self.running:
            self.doors.clock()
            self.work()


def installed() -> Any:
    """`with functions.installed():` e `import azure.functions` traz este módulo."""
    package = types.ModuleType("azure")
    setattr(package, "functions", sys.modules[__name__])
    return mock.patch.dict(sys.modules, {"azure": package, "azure.functions": sys.modules[__name__]})
