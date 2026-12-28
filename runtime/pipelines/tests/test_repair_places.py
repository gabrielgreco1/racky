"""O conserto com o Mac fechado de ponta a ponta em cada nuvem de mentira: o motor de verdade monta o caso, a nuvem cria e abre os dois papéis pelas entradas dela
(`racky/places/<nuvem>/entry.py`), e dentro delas rodam o pensador e o juiz de verdade, cada um com a identidade dele. Só o modelo e a nuvem são de mentira.

Os testes de cada nuvem usam um dublê no lugar dos dois papéis, e os do conserto, um dublê no lugar da nuvem. Aqui as duas metades se encontram.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import threading
import unittest
import warnings
from collections.abc import Callable
from typing import Any
from unittest import mock

from racky import http, values
from racky.control import away
from racky.engine import asks
from racky.places import package
from racky.places.gcp import ports
from racky.places.gcp.api import Google
from racky.places.gcp.token import of_service
from racky.places.repair import JUDGE, ORDERS, THINK
from racky.repair import box, think
from tests import test_aws_repair, test_azure_repair, test_gcp_repair
from tests.fakes.azure import container
from tests.helpers import Seen
from tests.test_engine_heal import FIX, NEW
from tests.test_repair_model import PATHS, Model
from tests.test_repair_world import SAYS, Away

Said = dict[str, Any]


class There(Away):
    """O pipeline de `Away`, com os arquivos e os papéis numa nuvem de mentira. `turn()` faz a nuvem abrir o que lhe pediram, e diz quantos."""

    engine_role: Callable[[], Any] = staticmethod(contextlib.nullcontext)      # com que permissões o motor anda, numa nuvem que as confere

    def moves(self, place: Any, shape: str, turn: Callable[[], int], person: Any = None) -> None:
        """`person`: o mesmo lugar com o login da pessoa, onde ela grava o que o motor não grava."""
        self.person = person or place
        for one in self.place.files.list(""):
            self.person.files.put(one.key, self.place.files.get(one.key) or b"")
        for keeper in (self.place, self.engine.kit):
            keeper.files, keeper.jobs = place.files, place.jobs
        self.turn, self.shape = turn, shape
        self.model = Model(self._test, shape, FIX)

    def play(self) -> bool:
        return self.turn() > 0

    def wait(self, seconds: float) -> None:
        with self.engine_role():
            super().wait(seconds)

    def log(self) -> list[dict[str, Any]]:
        self.engine.hands.save_log()
        files = self.place.files
        return [line for one in files.list("logs/") for line in values.from_lines(files.get(one.key) or b"")]

    def says(self, body: Said) -> Said:
        """O que o modelo responde. Quem conferiu o endereço e a assinatura foi a nuvem."""
        text = json.dumps(body).encode()
        signed = {"authorization": f"signed {len(text)}", **({"anthropic-version": "2026-10-21"} if self.shape == "foundry" else {})}
        status, said, *_ = self.model._answer(Seen("POST", PATHS[self.shape], {}, signed, text))
        self._test.assertEqual(status, 200, said)
        return said

    def ends(self) -> dict[str, Any]:
        """O relógio bate até o conserto acabar."""
        for _ in range(40):
            with self.engine_role():
                self.engine.tick()
            if not self.play() and self.state.dump("fix") and self.fix()["state"] not in ("thinking", "judging"):
                break
            self.settle(60)
        return self.fix()


class Joined:
    def whole(self, world: There, place: Any, no: bool) -> None:
        """`no`: a pessoa já voltou de um conserto como este."""
        test: Any = self
        if no:
            auto = world.state.get("meta", "auto_fix")
            world.state.put("meta", "auto_fix", asks.add(auto.data, "site", "bug"), expect=auto.version)
        started = list[str]()
        start = place.jobs.start
        test.enterContext(mock.patch.object(place.jobs, "start", lambda role, job: (started.append(role), start(role, job))[1]))
        # O pensador dorme no relógio do mundo: enquanto ele espera o veredito, o motor chama o juiz
        test.enterContext(mock.patch.object(think, "run", functools.partial(think.run, clock=world.clock, sleep=world.wait)))
        fix = world.ends()
        if no:
            return test.assertEqual((fix["state"], fix["why"], started), ("ready", asks.WENT_BACK, [THINK, JUDGE]), "nothing was put in code/")
        test.assertEqual((fix["says"], fix["round"], started[:2]), (SAYS, 1, [THINK, JUDGE]), fix)
        test.assertTrue(0 < fix["usd"] < 0.1, "the cost is what the thinker spent, not the limit")
        verdict = world.verdict(fix["repair"], 1)
        test.assertEqual((verdict["ok"], verdict["new"], verdict["waits"]), (True, fix["new"], ""), verdict)
        # O que o serviço abriria daqui, se este conserto esperasse a pessoa: o mesmo pacote que o juiz provou
        base = box.opened(world.person.files.get(f"code/{fix['base'][:12]}.zip") or b"")
        test.assertEqual(package.digest(away.content(place.files, fix, base)), fix["new"])
        test.assertTrue(away.tested(place.files, fix))
        test.assertEqual((fix["state"], fix["why"]), ("applied", ""), fix)
        world.settle(300)
        test.assertEqual([row["price"] for row in world.box.rows("table")], [f"{n + 200}.00" for n in range(10)])

    def test_the_whole_way(self):
        self.story(no=False)

    def test_it_waits_after_the_person_went_back(self):
        self.story(no=True)

    def story(self, no: bool) -> None:
        raise NotImplementedError

    def world(self) -> There:
        test: Any = self
        world = There(test)
        world.breaks(NEW)
        return world


class Aws(Joined, test_aws_repair.Running):
    def story(self, no: bool) -> None:
        self.start(**test_aws_repair.ON)
        self.host.settle()
        world = self.world()
        world.moves(self.place, "bedrock", self.host.fixes)
        world.engine_role = lambda: self.host.as_role(self.cli.made(), "work")
        self.aws.functions[test_aws_repair.ASK] = lambda body: (200, world.says(body))
        self.whole(world, self.place, no)


class Gcp(Joined, test_gcp_repair.Case):
    def story(self, no: bool) -> None:
        made = self.made(self.pipeline(**test_gcp_repair.ON))
        google = Google(of_service(f"{self.cloud.url}/metadata/{test_gcp_repair.WORK}", self.cloud.now), self.cloud.addresses(test_gcp_repair.WORK))
        self.addCleanup(google.close)
        place = ports.place(google, made.pipeline, made.names, now=self.cloud.now, measures=False)       # como a conta do motor, e não a pessoa
        world = self.world()

        def turn() -> int:
            who, many = self.cloud.containers.account, self.cloud.containers.work_jobs()
            self.cloud.containers.account = who          # o juiz abriu enquanto o pensador dormia: cada contêiner tem os metadados dele
            return many
        world.moves(place, "vertex", turn, self.deployer.connect(made))
        self.cloud.claude = world.says
        self.whole(world, place, no)

    def test_a_container_that_opens_before_its_order_waits_for_it(self):
        """O Google abre o contêiner no `:run`, e o pedido só pode ser gravado depois, porque leva o nome da execução."""
        made = self.made(self.pipeline(**test_gcp_repair.ON))
        put, opened = ports.StorageFiles.put, list[threading.Thread]()

        def late(files: Any, key: str, *args: Any, **more: Any) -> bool:
            if key.startswith(ORDERS):
                opened.append(threading.Thread(target=self.cloud.containers.work_jobs))
                opened[0].start()
                self.assertTrue(looked.wait(10))         # ele já procurou, e não achou
            return put(files, key, *args, **more)
        looked, get = threading.Event(), ports.FixFiles.get

        def seen(files: Any, key: str) -> bytes | None:
            found = get(files, key)
            if key.startswith(ORDERS) and found is None:
                looked.set()
            return found
        with test_gcp_repair.standing_in() as ran, mock.patch.object(ports.StorageFiles, "put", late), mock.patch.object(ports.FixFiles, "get", seen):
            self.deployer.connect(made).jobs.start(JUDGE, test_gcp_repair.JOB)
            opened[0].join(30)
        self.assertEqual([job["repair"] for _, _, job in ran], [test_gcp_repair.JOB["repair"]])


class Azure(Joined, test_azure_repair.FixCase):
    def story(self, no: bool) -> None:
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))
        made = self.create(self.pipeline(**test_azure_repair.shop.SCHEDULED, **test_azure_repair.ON))
        place = next(iter(self.host.doors._engines.values())).place
        world = self.world()
        world.moves(place, "foundry", lambda: len(container.run(self.cloud, self.root / "boxes")), self.deployer.connect(made))
        self.cloud.claude.says = world.says
        send = http.Client._send

        def near(client: http.Client, request: http.Request, timeout: float) -> http.Response:
            """O recurso do Foundry da pessoa é o do servidor daqui."""
            return send(client, dataclasses.replace(request, url=request.url.replace("https://ana-ai.services.ai.azure.com", f"{self.cloud.url}/claude")), timeout)
        self.enterContext(mock.patch.object(http.Client, "_send", near))
        self.whole(world, place, no)


if __name__ == "__main__":
    unittest.main()
