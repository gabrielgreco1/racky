"""Um destino que fala com gente: cada mensagem sai uma vez, e a que talvez não tenha saído é dita, não repetida."""

from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from racky.engine.target import SENT
from racky.ports import Unavailable
from tests.memory_place import Crash
from tests.test_engine_runs import Base
from tests.test_engine_world import World, box, source

TALK = {
    "connectors/talk/connector.json": json.dumps({
        "racky": 1, "app": "talk", "title": "Talk", "logo": "talk", "settings": [
            {"name": "path", "title": "File"}, {"name": "text", "title": "Message"}, {"name": "link", "title": "Link"}],
        "writes": {"how": ["append"], "once": True}}),
    "connectors/talk/connector.py": """
def write(ctx, rows):
    with open(ctx.config["path"], "a") as talk:
        for row in rows:
            link = ctx.text(ctx.config.get("link") or "", row)
            talk.write(ctx.text(ctx.config["text"], row) + (f" <{link}>" if link else "") + "\\n")
"""}


def talk(id: str, *after: str, path: str = "", text: str = "{order_id} is {status}", **more: Any) -> dict[str, Any]:
    return {"id": id, "kind": "destination", "after": list(after), "connector": "talk", "how": "append", "config": {"path": path, "text": text, **more.pop("config", {})}, **more}


class Said:
    """O que as pessoas leram."""

    def __init__(self, test: unittest.TestCase, name: str = "talk"):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / name

    def all(self) -> list[str]:
        return self.path.read_text().splitlines() if self.path.exists() else []


class Live(unittest.TestCase):
    def talking(self) -> tuple[World, Said]:
        said = Said(self)
        return World(self, [source("shop"), box("orders", "shop", key=["order_id"]), talk("say", "orders", path=str(said.path))], files=TALK), said

    def paid(self, world: World, number: int, status: str = "paid", **more: Any) -> None:
        world.send("shop", {"id": number, "status": status}, type="orders/create", **more)
        world.settle()

    def test_each_change_is_told_once_and_a_repeated_event_says_nothing(self):
        world, said = self.talking()
        self.paid(world, 7, id="one")
        self.paid(world, 7, id="one")
        self.paid(world, 7, id="two")
        self.paid(world, 7, "shipped")
        world.minutes(2)
        self.assertEqual(said.all(), ["7 is paid", "7 is shipped"])
        self.assertEqual({one["done"] for one in world.state.dump("sent:say").values()}, {True})
        world.clock.pass_time(SENT)
        self.assertEqual(world.state.dump("sent:say"), {}, "after 90 days nobody remembers")

    def test_died_with_the_message_in_hand(self):
        """Antes ou depois de o app receber: de fora não dá para saber, então não se repete, e a faixa diz."""
        for how, there in (("crash", 0), ("crash_after", 1)):
            with self.subTest(how):
                world, said = self.talking()
                world.faults.plan = lambda n, name, write: how if name == "code.write" and world.code.did("write", "say") else None
                with self.assertRaises(Crash):
                    self.paid(world, 7)
                world.restart()
                world.clock.pass_time(400)
                world.minutes(5)
                self.assertEqual((len(said.all()), world.left()), (there, []))
                self.assertEqual([one["text"] for one in world.feed() if one["source"] == "say"], ["May not have been sent: 7 is paid"])
                self.paid(world, 8)
                self.assertEqual(said.all()[there:], ["8 is paid"])

    def test_the_app_refused_so_it_is_tried_again(self):
        world, said = self.talking()
        world.code.wrong = lambda job: {"kind": "retry", "text": "Slow down."} if job["do"] == "write" and job["node"]["id"] == "say" else None
        self.paid(world, 7)
        self.assertEqual((said.all(), world.state.dump("sent:say")), ([], {}))
        world.code.wrong = lambda job: None
        world.minutes(2)
        self.assertEqual((said.all(), [one for one in world.feed() if one["source"] == "say"]), (["7 is paid"], []))

    def test_the_place_failing_at_any_moment_never_silences_or_repeats_a_message(self):
        clean, _ = self.talking()
        first: list[int] = []  # daqui para a frente é com quem fala
        clean.faults.plan = lambda n, name, write: first.append(n) if name == "code.write" else None
        self.paid(clean, 7)
        calls = clean.faults.calls
        for how in ("fail", "lost"):
            for call in range(first[0], calls + 1):
                with self.subTest(how=how, call=call):
                    world, said = self.talking()
                    world.rough = True
                    world.send("shop", {"id": 7, "status": "paid"}, type="orders/create")
                    world.faults.restart()
                    world.faults.plan = lambda n, name, write: how if n == call and name != "code.write" else None
                    for _ in range(5):
                        with contextlib.suppress(Unavailable):  # um lugar que falhou chama de novo no minuto seguinte
                            world.settle(60)
                            world.engine.tick()
                    self.assertEqual(said.all(), ["7 is paid"])


class InRuns(Base):
    def test_a_replay_does_not_tell_people_again_and_a_new_run_does(self):
        said = Said(self)
        world = self.world([source("sheet", start={}), talk("say", "sheet", path=str(said.path), text="{email} has {plan}")], files=TALK)
        world.engine.start_run("person")
        world.settle()
        told = ["ana@x.com has gold", "bia@x.com has free"]
        self.assertEqual(sorted(said.all()), told)
        world.engine.replay(1)
        world.settle()
        self.assertEqual((sorted(said.all()), self.states(world, 2)["say"]), (told, "done"))
        self.assertEqual(self.run_of(world, 2)["nodes"]["say"]["note"], "2 messages not sent again.")
        world.engine.start_run("person")
        world.settle()
        self.assertEqual(len(said.all()), 4)

    def test_a_run_that_died_while_telling_goes_on_and_says_so(self):
        said = Said(self)
        world = self.world([source("sheet", start={}), talk("say", "sheet", path=str(said.path), text="{email} has {plan}")], files=TALK)
        world.engine.start_run("person")
        world.faults.plan = lambda n, name, write: "crash" if name == "code.write" else None
        with self.assertRaises(Crash):
            world.settle()
        world.restart()
        world.settle(1200)
        self.assertEqual((said.all(), self.states(world, 1)["say"]), ([], "done"))
        self.assertEqual(self.run_of(world, 1)["nodes"]["say"]["note"], "2 messages may not have been sent.")


if __name__ == "__main__":
    unittest.main()
