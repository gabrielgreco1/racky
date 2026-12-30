"""Um site em que a pessoa entrou, do cofre até o conserto: o cookie que ele troca volta para o cofre, e as respostas dele ficam para quem conserta."""

from __future__ import annotations

import json
import re
import unittest
from collections.abc import Iterator, Mapping
from typing import Any

from racky.ports import Unavailable
from tests.helpers import FakeServer
from tests.test_engine_runs import Base
from tests.test_engine_world import World, box, source

PORTAL = {
    "connectors/portal/connector.json": json.dumps({
        "racky": 1, "app": "portal", "title": "Portal", "logo": "portal", "settings": [{"name": "url", "title": "Address"}], "hosts": ["127.0.0.1"],
        "auth": {"session": {"start": "http://127.0.0.1/login"}}, "asks": {"every": "1h"},
        "gives": {"rows": {"key": ["id"], "fields": {"id": {"type": "id", "needed": True}, "name": {"type": "text"}}}}}),
    "connectors/portal/connector.py": """
def fetch(ctx):
    for page in range(1, 6):
        found = ctx.http.get(f"{ctx.config['url']}/rows", params={"page": page}).json()
        if "login" in found:
            ctx.sign_in()
        yield found["rows"]
"""}


class Portal:
    """Troca o cookie a cada resposta e só aceita o último que deu."""

    def __init__(self, test: unittest.TestCase):
        self.now, self.broken, self.odd = 1, "", False  # a página que não existe: uma, ou "all"
        server = FakeServer(self.answer)
        test.enterContext(server)
        self.url, self.seen = server.url, server.seen

    def value(self, number: int) -> str:
        return f"visit-number-{number:06d}"

    def answer(self, seen: Any) -> tuple:
        if seen.headers.get("cookie") != f"sid={self.value(self.now)}":
            return 200, {"login": True}
        if self.broken in ("all", seen.query["page"]):
            return 404, {"error": f"gone for {self.value(self.now)}"}
        self.now += 1
        name = {"title": "Ana"} if self.odd else {"name": f"Ana {self.value(self.now)}"}
        return 200, {"rows": [{"id": seen.query["page"], **name}]}, {"set-cookie": f"sid={self.value(self.now)}; Path=/; HttpOnly"}


class ASite(Base):
    def site(self, files: Mapping[str, str] = {}) -> tuple[World, Portal]:
        portal = Portal(self)
        nodes = [source("portal", start={}, connection="ana", config={"url": portal.url}, tries=1), box("people", "portal", key=["id"])]
        session = {"kind": "session", "account": "ana", "fields": {}, "cookies": [
            {"name": "sid", "value": portal.value(1), "domain": "127.0.0.1", "path": "/", "expires": -1, "httpOnly": True, "secure": False, "sameSite": "Lax"}]}
        return self.world(nodes, files={**PORTAL, **files}, secrets={"ana": session}), portal

    def go(self, world: World) -> int:
        number = world.engine.start_run("person")
        world.settle()
        return number

    def saved(self, world: World) -> list[str]:
        return sorted(name for name in world.place.files.all if "/answers/" in name or "/evidence/" in name)

    def kept(self, world: World) -> str:
        return json.loads(world.place.secrets.all["ana"])["cookies"][0]["value"]

    def test_the_new_cookie_goes_back_to_the_vault_and_nowhere_else(self):
        world, portal = self.site()
        for _ in range(2):
            self.assertEqual(self.states(world, self.go(world))["portal"], "done")
        self.assertEqual((portal.now, self.kept(world)), (11, portal.value(11)))
        everything = json.dumps([*world.log(), *world.feed(), *world.box.rows("people")]) + "".join(
            data.decode("utf-8", "replace") for data, _ in world.place.files.all.values()) + repr(world.state.all)
        self.assertNotRegex(everything, r"visit-number-\d")

    def test_the_cookie_of_a_job_that_failed_is_kept_too(self):
        world, portal = self.site()
        portal.broken = "3"
        self.assertEqual(self.states(world, self.go(world))["portal"], "failed")
        self.assertEqual(self.kept(world), portal.value(3))

    def test_a_vault_that_fails_does_not_undo_the_work(self):
        world, portal = self.site()
        put = world.place.secrets.put
        world.place.secrets.put = lambda name, doc: (_ for _ in ()).throw(Unavailable("the vault is away"))
        self.assertEqual(self.states(world, self.go(world))["portal"], "done")
        world.place.secrets.put = put
        self.assertIn("could not be kept", " ".join(one["text"] for one in world.log()))

    def test_only_the_answers_of_the_last_good_run_and_of_the_failed_one(self):
        world, portal = self.site()
        self.go(world)
        self.go(world)
        good = [f"runs/2/portal/answers/{number}.json" for number in (1, 2, 3)]
        self.assertEqual(self.saved(world), good)
        last = json.loads(world.place.files.all[good[-1]][0])
        self.assertEqual(last, {"method": "GET", "url": f"{portal.url}/rows?page=5", "status": 200, "body": {"rows": [{"id": "5", "name": "Ana ••••"}]}})
        portal.broken = "all"
        self.go(world)
        self.go(world)
        self.assertEqual(self.saved(world), [*good, "runs/4/portal/answers/1.json"])
        self.assertEqual(json.loads(world.place.files.all["runs/4/portal/answers/1.json"][0])["body"], {"error": "gone for ••••"})
        portal.broken = ""
        self.go(world)
        self.assertEqual({re.sub(r"/\d\.json", "", name) for name in self.saved(world)}, {"runs/4/portal/answers", "runs/5/portal/answers"})

    def test_a_run_that_stopped_later_does_not_take_the_place_of_the_good_one(self):
        """O app mudou de formato: a busca deu certo, e quem conserta precisa ver o antes e o agora."""
        world, portal = self.site()
        world.nodes.insert(1, {"id": "good", "kind": "check", "after": ["portal"], "rules": [{"rule": "present", "field": "name"}]})
        world.nodes[-1]["after"] = ["good"]
        world.restart()
        self.assertEqual(self.states(world, self.go(world))["people"], "done")
        portal.odd = True
        self.assertEqual(self.states(world, self.go(world))["good"], "failed")
        self.assertEqual({name.split("/")[1] for name in self.saved(world)}, {"1", "2"})

    def test_what_a_browser_saw_when_it_failed_stays_with_the_run(self):
        """O código de fora escreve no mesmo rascunho: um atalho para um arquivo do Mac não é seguido."""
        world, _ = self.site({"connectors/portal/connector.py": """
import os
def fetch(ctx):
    (ctx.scratch / "evidence").mkdir()
    (ctx.scratch / "evidence" / "page.html").write_text("<p>changed</p>")
    os.symlink("/etc/hosts", ctx.scratch / "evidence" / "requests.json")
    ctx.stop("The page is different.")
"""})
        self.go(world)
        self.assertEqual({name: world.place.files.all[name][0] for name in self.saved(world)}, {"runs/1/portal/evidence/page.html": b"<p>changed</p>"})

    def test_a_person_who_left_meanwhile_stays_out(self):
        world, _ = self.site()
        run = world.code.run

        def leave(job: Any) -> Iterator[dict[str, Any]]:
            for message in run(job):
                if "done" in message:
                    world.place.secrets.all.pop("ana", None)
                yield message
        world.code.run = leave
        self.go(world)
        self.assertNotIn("ana", world.place.secrets.all)


if __name__ == "__main__":
    unittest.main()
