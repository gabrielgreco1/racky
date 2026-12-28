"""O conserto com o Mac fechado, visto por quem abre o Racky depois: o motor de verdade numa nuvem na memória, o pensador com um modelo de mentira, o juiz de
verdade, e do outro lado o serviço de verdade (vigia, consertos, mudanças, ações e telas), com o resto de dublê."""

from __future__ import annotations

import unittest
import unittest.mock
from typing import Any

from racky.control import watch
from racky.control.actions import Actions
from racky.control.approvals import Approvals
from racky.control.changes import Changes
from racky.control.fix import Fix
from racky.control.folder import theirs, unzipped
from racky.control.server import Problem
from racky.control.store import Link
from racky.control.views import home, panel, pipeline, shapes
from racky.control.watch import Watch
from racky.engine import asks
from racky.places.base import Account, Deployment
from tests.helpers_control import PERSON, house
from tests.test_control_watch import Cloud
from tests.test_engine_heal import FIX, NEW
from tests.test_repair_model import tool
from tests.test_repair_world import SAYS, Away

NAME, SITE_FILE = "test-pipeline", "connectors/site/connector.py"


class Opened(unittest.TestCase):
    """`self.away(auto)`: o site mudou com o Mac fechado e a nuvem fez o que podia. `self.opens()`: a pessoa abre o Racky."""

    def away(self, auto: bool, script: Any = FIX) -> Away:
        world = self.world = Away(self, auto=auto)
        self.enterContext(unittest.mock.patch.object(watch._Eye, "start", lambda eye: eye.ask()))      # quem olha é o teste
        self.parts = house(self, watch=Watch, changes=Changes, fix=Fix, actions=Actions, approvals=Approvals)
        self.parts.store.add(NAME, Link(str(world.folder)))
        self.shelf, code = self.parts.store.of(NAME), world.state.get("meta", "code").data
        self.sync()
        self.shelf.deployment = Deployment("aws", NAME, Account("aws", "123456789012", "acme", "ana"), "us-east-1", code["version"], world.clock.at, code=code["sha256"])
        self.parts.changes.record(NAME, world.running(), by="app", why="Created", kind="plan")
        self.cloud = Cloud(self.parts.now)
        self.cloud.there = world.place
        self.parts.watch.places = {"aws": self.cloud}
        self.told: list[dict[str, Any]] = []
        self.parts.bridge.on = True
        self.parts.bridge.ask.side_effect = lambda op, args=None, wait=20.0: self.told.append(dict(args or {})) if op == "notify" else {}
        self.addCleanup(lambda: self.parts.watch.close())
        self.addCleanup(lambda: self.parts.fix.close())
        world.breaks(NEW)
        if script:
            world.heal(script)
        return world

    def sync(self) -> None:
        self.parts.now.at = self.world.clock.at

    def opens(self) -> None:
        self.sync()
        self.parts.watch.started(NAME)
        self.looks()

    def looks(self) -> None:
        """A vigia olha, e o que ela pôs para andar acaba."""
        self.sync()
        self.parts.watch._eyes[NAME].look()
        self.settle()

    def settle(self) -> None:
        for job in list(self.parts.jobs._jobs.values()):
            job.wait(60)

    # O que a pessoa vê e faz
    @property
    def needs(self) -> list[dict[str, Any]]:
        doc = home.document([self.parts.watch.look(NAME)], None)
        self.assertEqual(shapes.wrong("home", {"rev": 1, **doc}), [])
        return doc["needs"]

    def panel(self, tab: str = "fix") -> dict[str, Any]:
        doc = panel.document(self.parts, self.parts.watch.look(NAME), "steps", "site", tab, {})
        self.assertEqual(shapes.wrong("panel", {"rev": 1, **doc}), [])
        return doc

    def click(self, action: dict[str, Any]) -> dict[str, Any]:
        """O documento chegou à tela, passou o segundo de ler, e a pessoa clicou."""
        args = dict(action.get("args") or {})
        if "hash" in args:
            self.parts.approvals.offered(PERSON, f"{args['fix']}/{args['hash']}")
            self.world.clock.at += 2
            self.sync()
        said = self.parts.actions.do(NAME, action["id"], args, PERSON)
        self.settle()
        return said

    def button(self, doc: dict[str, Any], id: str) -> dict[str, Any]:
        return next(one for one in doc["actions"] if one["id"] == id)

    def prices(self) -> list[str]:
        return [row["price"] for row in self.world.box.rows("table")]


class Story(Opened):
    old, new = [f"{n + 100}.50" for n in range(10)], [f"{n + 200}.00" for n in range(10)]

    def test_it_waits_and_the_person_approves(self):
        world = self.away(auto=False)
        before = world.state.get("meta", "code").data["sha256"]
        self.opens()
        [need] = self.needs
        self.assertEqual((need["text"], need["action"]["label"]), ("Fix ready", "Review"))
        self.assertEqual([one["text"] for one in self.told], ["Fix ready for Site. Look at it before it is used."])
        doc = self.panel()
        body = doc["body"]
        self.assertEqual((doc["tab"], body["kind"], body["why"], [one["file"] for one in body["files"]], body["warnings"]), ("fix", "fix", SAYS, [SITE_FILE], []))
        self.assertTrue(body["tested"] and all(one["state"] == "ok" for one in body["tested"]), body["tested"])
        self.assertEqual((world.state.get("meta", "code").data["sha256"], self.prices()), (before, self.old), "nothing goes live by looking at it")
        self.looks()
        self.parts.fix.tick()
        self.assertEqual(len(self.shelf.changes), 1)

        self.click(self.button(doc, "fix.approve"))
        self.assertEqual(world.state.get("meta", "code").data["by"], "app")
        world.settle(300)
        world.minutes(2)
        self.assertEqual(self.prices(), self.new, "what had stopped goes on by itself")
        self.assertEqual(world.incidents(), {})
        self.assertEqual(world.run()["state"], "done")
        self.looks()
        self.assertEqual(self.needs, [])
        self.assertIn("em class=", (world.folder / SITE_FILE).read_text(), "and the folder of the person has it")

    def test_it_waits_and_the_person_throws_it_away(self):
        self.away(auto=False)
        self.opens()
        self.click(self.button(self.panel(), "fix.discard"))
        for _ in range(2):
            self.looks()
            self.parts.fix.tick()
        self.assertEqual([one.state for one in self.shelf.changes], ["discarded"])
        self.assertEqual(self.shelf.repairs, [], "and nobody starts another by itself")
        doc = self.panel()
        self.assertEqual((doc["body"]["kind"], doc["body"]["action"]["id"]), ("empty", "fix.start"))

    def test_it_went_live_alone_and_the_person_goes_back(self):
        world = self.away(auto=True)
        self.assertEqual(self.prices(), self.old)
        world.settle(300)
        self.assertEqual(self.prices(), self.new)
        self.opens()
        [need] = self.needs
        self.assertEqual((need["text"], need["action"]["label"], need["other"]["label"]), ("Fixed while your Mac was closed", "See", "Go back"))
        self.assertTrue(need["other"]["ask"])
        doc = self.panel()
        self.assertEqual((doc["body"]["why"], [one["file"] for one in doc["body"]["files"]], [one["id"] for one in doc["actions"]]), (SAYS, [SITE_FILE], ["rollback"]))
        self.assertIn("em class=", (world.folder / SITE_FILE).read_text())

        self.parts.harness.connector.return_value.ok = True         # voltar pergunta antes ao app, com o código velho
        self.click(need["other"])
        self.assertEqual({file: data for file, data in world.running().items() if theirs(file)},
                         {file: data for file, data in self.first(world).items() if theirs(file)})
        self.looks()
        self.assertEqual([one for one in self.needs if one["text"] == "Fixed while your Mac was closed"], [])

    def test_after_going_back_the_next_one_waits_for_the_person(self):
        world = self.away(auto=True)
        world.settle(300)
        self.opens()
        self.parts.harness.connector.return_value.ok = True
        self.click(self.needs[0]["other"])
        old = world.state.get("meta", "code").data["sha256"]
        world.clock.at += 86400                                     # no dia seguinte a nuvem conserta de novo
        world.breaks(NEW)
        world.heal(FIX)
        self.assertEqual((world.fix()["state"], world.fix()["why"], world.state.get("meta", "code").data["sha256"]), ("ready", asks.WENT_BACK, old))
        self.looks()
        self.assertEqual([one["text"] for one in self.needs], ["Fix ready"])
        doc = self.panel()
        self.assertEqual(doc["body"]["warnings"], ["You went back from the last fix of this part"])
        self.click(self.button(doc, "fix.approve"))
        self.assertEqual(world.state.get("meta", "auto_fix").data["asks"], {})
        world.settle(300)
        self.assertEqual(self.prices(), self.new)

    def first(self, world: Away) -> dict[str, bytes]:
        return unzipped(world.place.files.get(f"code/{self.shelf.versions[0].version}.zip"))

    def test_opening_what_went_live_alone(self):
        self.away(auto=True).settle(300)
        self.opens()
        [need] = self.needs
        self.assertEqual(self.click(need["action"])["open"], f"panel/{NAME}/steps/site/fix")
        self.assertEqual(self.needs, [])
        self.assertEqual(self.panel()["body"]["kind"], "fix", "the notice left, and the fix is still there")

    def test_it_gave_up_and_the_person_asks_here(self):
        self.away(auto=True, script=[tool("give_up", why="The site asks for a new password.")])
        self.opens()
        body = self.panel()["body"]
        self.assertEqual((body["action"]["id"], body["action"]["label"]), ("fix.start", "Fix with Claude"))
        self.assertRegex(body["text"], "^Claude tried in the cloud and could not fix it. ")
        self.assertEqual(self.shelf.repairs, [])
        self.click(body["action"])
        self.assertEqual(len(self.shelf.repairs), 1)

    def test_opening_in_the_middle(self):
        """O app abriu com o conserto andando: a tela diz, ninguém começa outro, e o fim aparece sem ninguém pedir."""
        world = self.away(auto=False, script=None)
        world.engine.tick()
        self.opens()
        look, title = self.parts.watch.look(NAME), "Being fixed in the cloud"
        self.assertEqual((self.needs, pipeline.document(look, "steps")["badge"]["text"], self.panel()["body"]["title"]), ([], title, title))
        with self.assertRaisesRegex(Problem, "being fixed in the cloud"):
            self.click({"id": "fix.start", "args": {"incident": world.fix()["incident"]}})
        world.heal(FIX)
        self.looks()
        self.assertEqual([one["text"] for one in self.needs], ["Fix ready"])
        self.assertEqual(self.shelf.repairs, [])


if __name__ == "__main__":
    unittest.main()
