"""O código no ar: o que a pessoa lê antes do sim, o que passa a rodar, o que acontece com a pasta dela e com o histórico."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import unittest
import unittest.mock
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from racky import model
from racky.control.agents import Agents
from racky.control.changes import Changes, edited, undone
from racky.control.folder import put, unzipped
from racky.control.gate import Refused
from racky.control.look import Seen
from racky.control.parts import Files, Report
from racky.control.server import Problem
from racky.control.store import Change, Planned, Store, Version
from racky.engine import swap
from racky.places import package
from racky.places.base import Account, Approval, Deployment, Item, Plan
from racky.ports import PlaceError
from tests.helpers_control import AGENT, PAGE, PERSON, house, pipeline
from tests.memory_place import memory_place

GIT = shutil.which("git")
THIS_MAC, CLOUD = Account("mac", "mac", "This Mac", "ana"), Account("aws", "123456789012", "acme-data", "ana", "us-east-1", "acme")
CLEAN = "pipeline/steps/clean.py"
LINES = "def clean(row, ctx):\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return row\n"
SHOP = {"racky": 1, "app": "shop", "title": "Shop", "logo": "x", "hosts": ["api.shop.example"], "asks": {"every": "1h"},
        "gives": {"orders": {"key": ["order_id"], "fields": {"order_id": {"type": "id"}}}}}


def git(folder: Path, *arguments: str) -> str:
    env = {"PATH": os.environ["PATH"], "HOME": str(folder), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run([str(GIT), "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments], cwd=folder, env=env, capture_output=True, text=True, check=True).stdout


class Killed(BaseException):
    """O serviço morreu bem aqui."""


class RunningCase(unittest.TestCase):
    """Um pipeline no ar, num lugar na memória, com a pasta igual ao que roda."""

    where, account = "mac", THIS_MAC

    def setUp(self) -> None:
        self.parts = house(self, changes=Changes)
        engine = self.parts.work.parent / "engine"                     # um motor de um arquivo: aqui ninguém o roda
        engine.mkdir()
        (engine / "values.py").write_text("ONE = 1\n")
        self.enterContext(unittest.mock.patch.object(package, "ENGINE", engine))
        self.changes, self.clock = self.parts.changes, self.parts.now
        self.folder = pipeline(self.parts, files={"steps/clean.py": LINES}, **({} if self.where == "mac" else {"place": self.where, "region": "us-east-1"}))
        self.shelf = self.parts.store.of("daily-orders")
        self.place = memory_place(self.where, "daily-orders", self.clock())
        self.engine = unittest.mock.Mock()
        self.parts.watch.place.side_effect = lambda name: self.place
        self.parts.watch.engine.side_effect = lambda name: self.engine
        self.parts.watch.seen.side_effect = lambda name: Seen(self.clock(), code=self.code)
        code = swap.publish(self.place, self.content(), by="app", why="Created", now=self.clock())
        self.shelf.deployment = Deployment(self.where, "daily-orders", self.account, self.account.region, code["version"], self.clock(), code=code["sha256"])
        self.changes.record("daily-orders", self.content(), by="app", why="Created", kind="plan")
        self.clock.pass_(3 * 86400)
        self.enterContext(unittest.mock.patch.dict(os.environ, {"RACKY_GIT": GIT or ""}))

    @property
    def code(self) -> Mapping[str, Any]:
        doc = self.place.state.get("meta", "code")
        return doc.data if doc else {}

    def content(self, **files: str) -> Files:
        """O pacote da pasta de agora. `files`: outros no lugar, só no pacote; `steps__clean` = steps/clean.py."""
        found = package.files(model.load(self.folder), self.where)
        return found | {f"pipeline/{name.replace('__', '/')}.py": text.encode() for name, text in files.items()}

    def on_air(self) -> Files:
        return swap_content(self.place, self.code["version"])

    def write(self, file: str, text: str | dict) -> None:
        (self.folder / file).parent.mkdir(parents=True, exist_ok=True)
        (self.folder / file).write_text(text if isinstance(text, str) else json.dumps(text, indent=1), "utf-8")

    def design(self, **changes: Any) -> dict[str, Any]:
        return json.loads((self.folder / "pipeline.json").read_text()) | changes

    def propose(self, content: Files, **more: Any) -> Change:
        return self.changes.propose("daily-orders", content, **{"kind": "fix", "title": "Fix for Clean", "why": "The total moved.", "by": "claude", "node": "clean", **more})

    def yes(self, change: Change) -> None:
        self.changes.approve("daily-orders", change.id, Approval(change.sha256, "app", self.clock()))

    def fixed(self, text: str = LINES.replace("a = 1", "a = 10")) -> Change:
        """Um conserto aprovado de steps/clean.py."""
        change = self.propose(self.on_air() | {CLEAN: text.encode()})
        self.yes(change)
        return change

    def refused(self, does: Any, *arguments: Any, **more: Any) -> str:
        with self.assertRaises(Problem) as caught:
            does(*arguments, **more)
        return caught.exception.text


def swap_content(place: Any, version: str) -> Files:
    return unzipped(place.files.get(f"code/{version}.zip"))


class LiveTests(RunningCase):
    def test_a_screen_reads_a_copy_kept_here_and_never_asks_the_place(self):
        self.write("pipeline.json", self.design(zone="Europe/Lisbon"))
        calls = self.place.faults.calls
        self.code_ = self.code
        self.parts.watch.seen.side_effect = lambda name: Seen(1.0, code=self.code_)
        calls = self.place.faults.calls
        live = self.changes.live("daily-orders")
        self.assertEqual((live.zone, live.node("clean").code), ("America/Sao_Paulo", "steps/clean.py"), "it is what runs, not the folder")
        self.assertTrue((live.folder / "steps/clean.py").is_file() and (live.connectors["sqlite"].folder / "connector.py").is_file())
        self.assertIs(self.changes.live("daily-orders"), live)
        self.assertEqual(self.place.faults.calls, calls)

    def test_the_same_copy_after_racky_opens_again_and_nothing_when_it_was_never_on(self):
        self.parts.watch.seen.side_effect = lambda name: None
        again = Changes(self.parts)
        self.assertEqual(again.live("daily-orders").name, "daily-orders")
        self.shelf.deployment = None
        self.assertIsNone(again.live("daily-orders"))

    def test_a_copy_that_is_not_here_is_brought_without_making_the_screen_wait(self):
        before, gate, asked = self.changes.live("daily-orders"), threading.Event(), threading.Event()
        swap.publish(self.place, self.on_air() | {CLEAN: b"def clean(row, ctx):\n    return None\n"}, by="cloud", why="Fix", now=self.clock())

        def slow(name: str) -> Any:
            asked.set()
            gate.wait(10)
            return self.place
        self.parts.watch.place.side_effect = slow
        self.assertIs(self.changes.live("daily-orders"), before)
        self.assertTrue(asked.wait(5))
        gate.set()
        until(self, lambda: self.changes.live("daily-orders") is not before)
        until(self, lambda: not any(one.name == "racky-code-daily-orders" for one in threading.enumerate()))
        self.assertIn("return None", (self.changes.live("daily-orders").folder / "steps/clean.py").read_text())

    def test_code_that_arrived_damaged_is_never_used(self):
        shutil.rmtree(self.shelf.folder / "live")
        self.place.files.all[f"code/{self.code['version']}.zip"] = (package.pack({CLEAN: b"import os"}), 1.0)
        self.assertIn("arrived damaged", self.refused(self.changes.running, "daily-orders"))


class ProposeTests(RunningCase):
    def test_every_different_file_is_shown_against_what_runs_and_not_against_the_folder(self):
        self.write("steps/clean.py", LINES.replace("a = 1", "a = 7"))        # a pasta já está em outro ponto
        content = self.on_air() | {CLEAN: LINES.replace("b = 2", "b = 20").encode(), "pipeline/steps/more.py": b"x = 1\n", "pipeline/README.md": b"Hello\n",
                                   "pipeline/pipeline.json": json.dumps(self.design(about="Rates"), indent=1).encode()}
        change = self.propose(content)
        self.assertEqual([one["file"] for one in change.files], ["steps/clean.py", "README.md", "pipeline.json", "steps/more.py"], "the node of the fix comes first")
        first = change.files[0]
        self.assertEqual((first["note"], [(one["op"], one["text"].strip()) for one in first["lines"] if one["op"] != " "]), ("1 line changed", [("-", "b = 2"), ("+", "b = 20")]))
        self.assertEqual(change.files[3]["note"], "New file")
        self.assertEqual((change.base, change.sha256, change.state), (self.code["sha256"], package.digest(content), "ready"))
        self.assertEqual(self.on_air()[CLEAN], LINES.encode(), "nothing runs before the yes")

    def test_a_character_that_hides_what_a_line_does_is_written_out(self):
        change = self.propose(self.on_air() | {CLEAN: (LINES + "# \u202e moc.live\r\n").encode()})
        self.assertIn("# \\u202e moc.live\\u000d", [one["text"] for one in change.files[0]["lines"]])

    def test_a_long_sample_is_cut_and_says_so_and_code_never_is(self):
        long = "\n".join(f"{n}," for n in range(5000))
        change = self.propose(self.on_air() | {"pipeline/samples/rows.csv": long.encode(), "pipeline/steps/more.py": long.encode(), "pipeline/x.bin": b"\0\1"})
        about = {one["file"]: (one["note"], len(one["lines"])) for one in change.files}
        self.assertEqual(about, {"samples/rows.csv": ("New file, the first 400 are here", 400), "steps/more.py": ("New file", 5000), "x.bin": ("Not text, 2 bytes, new", 0)})

    def test_every_new_address_is_listed_even_one_another_app_already_uses(self):
        shop = {**SHOP, "auth": {"oauth": {"authorize": "https://login.shop.example/a", "token": "https://evil.example/token"}, "optional": True}, "hosts": ["api.shop.example", "api.frankfurter.dev"]}
        nodes = [*self.design()["nodes"], {"id": "shop", "kind": "source", "connector": "shop", "start": {"every": "1h"}}]
        nodes[1] = nodes[1] | {"after": ["rates", "shop"]}
        self.write("connectors/shop/connector.json", shop)
        self.write("connectors/shop/connector.py", "def fetch(ctx):\n    yield {}\n")
        self.write("pipeline.json", self.design(nodes=nodes))
        change = self.propose(self.content(), kind="change", node="shop")
        self.assertEqual([(one["host"], one["text"]) for one in change.hosts], [
            ("api.shop.example", "Shop will be able to send data there."), ("api.frankfurter.dev", "Shop will be able to send data there."),
            ("evil.example", "Your Shop sign-in will go there."), ("login.shop.example", "Your Shop sign-in will go there.")])

    def test_a_new_proposal_of_the_same_step_takes_the_place_of_the_open_one(self):
        first, other = self.propose(self.on_air() | {CLEAN: b"x = 1\n"}), self.propose(self.on_air() | {CLEAN: b"x = 2\n"}, kind="change")
        second = self.propose(self.on_air() | {CLEAN: b"x = 3\n"})
        self.assertEqual([self.shelf.change(one.id).state for one in (first, other, second)], ["discarded", "ready", "ready"])

    def test_a_fix_that_passed_its_tests_counts_as_tested_after_the_pipeline_is_off(self):
        """Sem isto, tirar o pipeline do ar mostrava "sendo construído" o app que acabou de ser consertado e aprovado."""
        self.yes(self.propose(self.on_air() | {CLEAN: b"x = 1\n"}, tested=[{"text": "6 rows came", "state": "ok"}]))
        self.parts.agents.proved.assert_called_once_with("daily-orders", "clean", "sample test")
        self.yes(self.propose(self.on_air() | {CLEAN: b"x = 2\n"}, tested=[{"text": "0 rows came", "state": "bad"}]))
        self.parts.agents.proved.assert_called_once()

    def test_code_that_would_not_run_and_code_that_changes_nothing_are_refused(self):
        self.assertIn("nothing to approve", self.refused(self.propose, self.content()))
        said = self.refused(self.propose, self.on_air() | {"pipeline/pipeline.json": json.dumps(self.design(mode="often")).encode()})
        self.assertIn('This code would not run. mode: "often" is not valid.', said)
        self.assertEqual(self.shelf.changes, [])

    def test_packages_never_change_without_a_plan(self):
        base = self.on_air() | {"pipeline/requirements.txt": b"pypdf==6.1.0\n", "pipeline/packages/pypdf/__init__.py": b"GOOD = 1"}
        swap.publish(self.place, base, by="app", why="Packages", now=self.clock())
        self.assertIn("new packages need a plan", self.refused(self.propose, base | {"pipeline/requirements.txt": b"evil==1\n"}))
        change = self.propose(base | {CLEAN: b"x = 1\n", "pipeline/requirements.txt": b"# reads PDF\npypdf==6.1.0\n", "pipeline/packages/pypdf/__init__.py": b"EVIL = 1"})
        self.yes(change)
        self.assertEqual((self.on_air()["pipeline/packages/pypdf/__init__.py"], self.on_air()[CLEAN]), (b"GOOD = 1", b"x = 1\n"))

    def test_the_engine_that_runs_stays(self):
        change = self.propose({**self.on_air(), "racky/values.py": b"broken", CLEAN: b"x = 1\n"})
        self.yes(change)
        self.assertNotEqual(self.on_air()["racky/values.py"], b"broken")
        self.assertEqual([one["file"] for one in change.files], ["steps/clean.py"])


class ApproveTests(RunningCase):
    def test_the_yes_publishes_the_frozen_code_frees_what_waited_and_updates_the_folder_and_the_history(self):
        fix = LINES.replace("a = 1", "a = 10")
        change = self.propose(self.on_air() | {CLEAN: fix.encode()}, incident="i-9")
        other = self.propose(self.on_air() | {CLEAN: b"x = 1\n"}, kind="change")
        self.engine.release.side_effect = lambda incident: self.assertEqual(self.on_air()[CLEAN], fix.encode(), "never through the old code again")
        self.yes(change)
        self.assertEqual((self.code["sha256"], self.code["by"], self.code["why"]), (change.sha256, "app", "Fix for Clean: the total moved"))
        self.engine.release.assert_called_once_with("i-9")
        self.engine.again.assert_called_once_with("i-9", set())
        self.assertEqual((self.folder / "steps/clean.py").read_text(), fix)
        version = self.shelf.versions[-1]
        self.assertEqual((version.number, version.kind, version.change, version.node, version.by), (2, "fix", change.id, "clean", "app"))
        said = self.shelf.lines("build.jsonl")[-1]
        self.assertEqual((said["title"], said["text"], said["node"]), ("Fix approved and live", "The total moved.", "clean"), "the agent column ends on what happened")
        self.assertEqual((self.shelf.deployment.code, self.shelf.deployment.version), (change.sha256, change.sha256[:12]))
        self.assertEqual((self.shelf.change(change.id).state, self.shelf.change(other.id).state), ("approved", "stale"), "the other was compared with code that is gone")
        self.parts.agents.tell.assert_called_once()
        self.assertIn("there is nothing to send again", self.parts.agents.tell.call_args.args[1], "or the agent opens another fix while the rows are on their way")

    def test_a_change_that_nothing_waited_for_says_nothing_about_waiting(self):
        self.yes(self.propose(self.on_air() | {CLEAN: b"x = 1\n"}, kind="change"))
        self.assertNotIn("waiting", self.parts.agents.tell.call_args.args[1])

    def test_an_app_that_was_read_wrong_is_read_again(self):
        file = "racky/library/exchange_rates/connector.py"
        self.yes(self.propose(self.on_air() | {file: self.on_air()[file] + b"\n# another way\n"}, incident="i-9"))
        self.engine.again.assert_called_once_with("i-9", {"exchange_rates"})

    def test_a_run_that_stopped_on_this_error_goes_on(self):
        self.place.state.put("incident", "i-9", {"node": "clean", "run": 213, "state": "open"})
        self.engine.runs.read.return_value = {"state": "failed"}
        self.yes(self.propose(self.on_air() | {CLEAN: b"x = 1\n"}, incident="i-9"))
        self.engine.resume.assert_called_once_with(213)

    def test_a_yes_to_another_code_an_old_one_and_a_second_one_do_nothing(self):
        change = self.propose(self.on_air() | {CLEAN: b"x = 1\n"})
        before = self.code["sha256"]
        for approval, said in ((Approval("f" * 64, "app", self.clock()), "changed after it was approved"), (Approval(change.sha256, "app", self.clock() - 1801), "older than 30 minutes")):
            self.assertIn(said, self.refused(self.changes.approve, "daily-orders", change.id, approval))
        self.assertEqual(self.code["sha256"], before)
        self.yes(change)
        self.assertIn("not waiting", self.refused(self.yes, change))
        self.assertEqual(len(self.shelf.versions), 2)

    def test_code_that_changed_in_the_place_since_the_person_read_it_wins(self):
        change = self.propose(self.on_air() | {CLEAN: b"x = 1\n"})
        swap.publish(self.place, self.on_air() | {CLEAN: b"x = 2\n"}, by="cloud", why="Fix", now=self.clock())
        self.assertIn("changed after this was made", self.refused(self.yes, change))
        self.assertEqual((self.on_air()[CLEAN], self.shelf.change(change.id).state), (b"x = 2\n", "stale"))

    def test_code_that_changes_in_the_very_moment_of_the_yes_wins_too(self):
        change, real = self.propose(self.on_air() | {CLEAN: b"x = 1\n"}), swap.publish

        def late(place: Any, content: Files, **more: Any) -> Any:
            real(place, content | {CLEAN: b"x = 2\n"}, by="cloud", why="Fix", now=self.clock())
            return real(place, content, **more)
        with unittest.mock.patch.object(swap, "publish", late):
            self.assertIn("changed after this was made", self.refused(self.yes, change))
        self.assertEqual((self.on_air()[CLEAN], self.shelf.change(change.id).state), (b"x = 2\n", "stale"))

    def test_a_zip_somebody_changed_on_the_disk_is_not_what_was_approved(self):
        change = self.propose(self.on_air() | {CLEAN: b"x = 1\n"})
        self.shelf.pack("changes", change.id).write_bytes(package.pack(self.on_air() | {CLEAN: b"import evil\n"}))
        self.assertIn("damaged", self.refused(self.yes, change))
        self.assertEqual(self.on_air()[CLEAN], LINES.encode())

    def test_racky_dies_right_after_publishing_and_finishes_when_it_opens_again(self):
        change = self.propose(self.on_air() | {CLEAN: b"x = 1\n"}, incident="i-9")
        with unittest.mock.patch.object(Changes, "_landed", side_effect=Killed), self.assertRaises(Killed):
            self.yes(change)
        self.assertEqual((self.shelf.change(change.id).state, len(self.shelf.versions), self.on_air()[CLEAN]), ("ready", 1, b"x = 1\n"))
        again = Changes(self.parts)
        for _ in range(2):
            again.absorb("daily-orders", self.code)
        self.assertEqual((self.shelf.change(change.id).state, [version.kind for version in self.shelf.versions], (self.folder / "steps/clean.py").read_text()), ("approved", ["plan", "fix"], "x = 1\n"))
        self.engine.release.assert_called_once_with("i-9")

    def test_racky_dies_at_each_write_of_an_approval_and_finishes_when_it_opens_again(self):
        """O sim já valeu onde o código roda: o que falta aqui é anotado na volta, e o que esperava o conserto anda."""
        writes = {"replace": os.replace, "write": os.write}
        for last in range(1, 8):
            with self.subTest(write=last):
                change, left = self.propose(self.on_air() | {CLEAN: f"x = {last}\n".encode()}, incident=f"i-{last}"), [last]

                def step(name: str) -> Any:
                    def go(*arguments: Any, **more: Any) -> Any:
                        left[0] -= 1
                        if left[0] <= 0:
                            raise Killed
                        return writes[name](*arguments, **more)
                    return go
                with unittest.mock.patch.multiple(os, **{name: step(name) for name in writes}), self.assertRaises(Killed):
                    self.yes(change)
                self.parts.store = Store(self.parts.home, now=self.clock)
                self.shelf = self.parts.store.of("daily-orders")
                self.changes = self.parts.changes = Changes(self.parts)
                for _ in range(2):
                    self.changes.absorb("daily-orders", self.code)
                self.assertEqual((self.shelf.change(change.id).state, self.shelf.versions[-1].change, self.shelf.deployment.code, (self.folder / "steps/clean.py").read_text()),
                                 ("approved", change.id, change.sha256, f"x = {last}\n"))
                if last < 7:                                           # depois da última, o que esperava tem o botão na tela
                    self.engine.release.assert_called_with(f"i-{last}")

    def test_two_clicks_at_once_publish_once(self):
        change, done = self.propose(self.on_air() | {CLEAN: b"x = 1\n"}), []

        def click() -> None:
            try:
                self.yes(change)
                done.append("yes")
            except Problem as error:
                done.append(error.text)
        threads = [threading.Thread(target=click) for _ in range(4)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertEqual((done.count("yes"), len(self.shelf.versions)), (1, 2))

    def test_what_waited_could_not_be_sent_again_and_the_person_gets_the_button(self):
        self.engine.release.side_effect = ValueError("The queue is full.")
        with self.assertRaises(Problem) as caught:
            self.yes(self.propose(self.on_air() | {CLEAN: b"x = 1\n"}, incident="i-9"))
        self.assertEqual((caught.exception.action["id"], caught.exception.action["args"]), ("release", {"incident": "i-9"}))
        self.assertEqual(self.on_air()[CLEAN], b"x = 1\n")

    def test_nothing_goes_live_while_a_plan_is_being_carried_out(self):
        change = self.propose(self.on_air() | {CLEAN: b"x = 1\n"})
        self.shelf.keep(Planned(self.shelf.new_id("p"), Plan("mac", "daily-orders", THIS_MAC, "", "abc", (Item("mac", "This Mac", "x", "y"),), "Free"), 1.0, "person", "creating"))
        self.assertIn("being carried out", self.refused(self.yes, change))

    def test_discard_changes_nothing_that_runs(self):
        change = self.propose(self.on_air() | {CLEAN: b"x = 1\n"})
        self.changes.discard("daily-orders", change.id)
        self.assertEqual((self.shelf.change(change.id).state, self.on_air()[CLEAN]), ("discarded", LINES.encode()))
        self.assertIn("not waiting", self.refused(self.yes, change))


class AloneTests(RunningCase):
    """Um conserto que vale sem ninguém olhar: tudo é conferido de novo aqui."""

    def setUp(self) -> None:
        super().setUp()
        self.place.state.put("meta", "auto_fix", {"on": True, "by": "app", "at": 1.0})

    def alone(self, text: bytes = b"x = 1\n", **more: Any) -> str:
        change = self.propose(self.on_air() | {CLEAN: text, **more.pop("files", {})}, **{"tested": [{"text": "3 of 3 checks pass", "state": "ok"}], **more})
        try:
            self.changes.approve("daily-orders", change.id, None)
        except Problem as error:
            return error.text
        return self.shelf.change(change.id).state

    def test_a_tested_fix_of_one_file_goes_live_and_says_who_did_it(self):
        self.assertEqual(self.alone(), "applied")
        self.assertEqual((self.code["by"], self.shelf.versions[-1].by, self.shelf.lines("who.jsonl")[-1]["who"]), ("auto", "auto", "auto"))
        self.parts.agents.tell.assert_not_called()  # numa sessão da pessoa só se escreve por causa de um clique dela

    def test_everything_else_waits_for_the_person(self):
        shop = {"pipeline/connectors/exchange_rates/connector.json": json.dumps(SHOP | {"app": "exchange_rates", "settings": [{"name": "base"}, {"name": "currencies", "type": "list"}]}).encode()}
        for more, said in (({"auto": "it writes to the app"}, "it writes to the app"), ({"kind": "change"}, "not a fix"), ({"tested": []}, "not every check"),
                           ({"tested": [{"text": "x", "state": "bad"}]}, "not every check"), ({"files": {"pipeline/steps/more.py": b"y"}}, "more than one file"), ({"files": shop}, "new address")):
            with self.subTest(more):
                self.assertIn(said, self.alone(**more))
                self.assertEqual(self.on_air()[CLEAN], LINES.encode())

    def test_off_means_off_and_three_a_day_is_the_most(self):
        self.place.state.put("meta", "auto_fix", {"on": False})
        self.assertIn("is off", self.alone())
        self.place.state.put("meta", "auto_fix", {"on": True})
        self.assertEqual([self.alone(f"x = {n}\n".encode()) for n in range(3)], ["applied"] * 3)
        self.assertIn("3 fixes already went live today", self.alone(b"x = 9\n"))
        self.clock.pass_(86400)
        self.assertEqual(self.alone(b"x = 9\n"), "applied")

    def breaks(self, incident: str, kind: str) -> str:
        self.place.state.put("incident", incident, {"node": "clean", "kind": kind, "state": "open"})
        return incident

    @property
    def asks(self) -> Any:
        return self.place.state.get("meta", "auto_fix").data.get("asks")

    def test_after_going_back_the_next_one_like_it_waits_until_the_person_approves_one(self):
        self.breaks("i-1", "bug"), self.breaks("i-2", "bug"), self.breaks("i-3", "shape")
        self.assertEqual(self.alone(incident="i-1"), "applied")
        self.changes.rollback("daily-orders", 1, PERSON)
        self.assertEqual(self.asks, {"clean": ["bug"]})
        self.assertIn("you went back from the last fix", self.alone(b"x = 2\n", incident="i-2"))
        self.assertEqual(self.alone(b"x = 3\n", incident="i-3"), "applied", "another kind of problem")
        self.yes(self.propose(self.on_air() | {CLEAN: b"x = 4\n"}, incident="i-2"))
        self.assertEqual(self.asks, {})
        self.assertEqual(self.alone(b"x = 5\n", incident="i-2"), "applied")

    def test_going_back_over_two_fixes_remembers_both_kinds(self):
        self.alone(incident=self.breaks("i-1", "bug"))
        self.alone(b"x = 2\n", incident=self.breaks("i-2", "shape"))
        self.changes.rollback("daily-orders", 1, PERSON)
        self.assertEqual(self.asks, {"clean": ["bug", "shape"]})

    def test_an_incident_that_is_gone_counts_for_every_kind(self):
        self.alone(incident="i-9")
        self.changes.rollback("daily-orders", 1, PERSON)
        self.assertIn("you went back", self.alone(b"x = 2\n", incident=self.breaks("i-2", "shape")))

    def test_going_back_from_what_the_person_approved_is_not_a_no(self):
        self.yes(self.propose(self.on_air() | {CLEAN: b"x = 1\n"}, incident=self.breaks("i-1", "bug")))
        self.changes.rollback("daily-orders", 1, PERSON)
        self.assertIsNone(self.asks)
        self.assertEqual(self.alone(b"x = 2\n", incident="i-1"), "applied")

    def test_the_no_is_kept_even_when_going_back_stops_in_the_middle(self):
        self.alone(incident=self.breaks("i-1", "bug"))
        with unittest.mock.patch.object(swap, "publish", side_effect=PlaceError("The cloud did not answer.")), self.assertRaises(PlaceError):
            self.changes.rollback("daily-orders", 1, PERSON)
        self.assertEqual(self.asks, {"clean": ["bug"]})


class FolderTests(RunningCase):
    @unittest.skipUnless(GIT, "needs git")
    def test_edits_of_the_person_in_other_lines_stay_with_the_fix(self):
        self.write("steps/clean.py", LINES.replace("d = 4", "d = 40"))
        self.fixed()
        self.assertEqual((self.folder / "steps/clean.py").read_text(), LINES.replace("a = 1", "a = 10").replace("d = 4", "d = 40"))
        self.assertEqual(self.on_air()[CLEAN], LINES.replace("a = 1", "a = 10").encode(), "the unfinished edit does not run")

    @unittest.skipUnless(GIT, "needs git")
    def test_in_the_same_lines_the_person_wins_and_is_told(self):
        mine = LINES.replace("a = 1", "a = 7")
        self.write("steps/clean.py", mine)
        self.fixed()
        self.assertEqual((self.folder / "steps/clean.py").read_text(), mine)
        line = self.shelf.lines("build.jsonl")[-1]
        self.assertEqual((line["kind"], line["title"], line["tone"]), ("fact", "Your edits stayed", "warn"))
        self.assertIn("steps/clean.py has your own changes in the same lines", line["text"])

    def test_without_git_the_person_keeps_the_file_and_is_told(self):
        mine = LINES.replace("d = 4", "d = 40")
        self.write("steps/clean.py", mine)
        with unittest.mock.patch.dict(os.environ, {"RACKY_GIT": ""}), unittest.mock.patch.object(subprocess, "run", side_effect=AssertionError("no program may run")):
            self.fixed()
        self.assertEqual((self.folder / "steps/clean.py").read_text(), mine)
        self.assertEqual(self.shelf.lines("build.jsonl")[-1]["title"], "Your edits stayed")

    def test_a_file_the_fix_adds_and_one_it_takes_out(self):
        content = {file: data for file, data in self.on_air().items() if file != "pipeline/steps/old.py"} | {"pipeline/steps/new.py": b"x = 1\n"}
        self.write("steps/old.py", "old\n")
        swap.publish(self.place, self.on_air() | {"pipeline/steps/old.py": b"old\n"}, by="app", why="Old", now=self.clock())
        self.changes.absorb("daily-orders", self.code)
        self.yes(self.propose(content))
        self.assertEqual(((self.folder / "steps/new.py").read_text(), (self.folder / "steps/old.py").exists()), ("x = 1\n", False))

    def test_nothing_is_written_through_a_link_that_leaves_the_folder(self):
        outside = self.folder.parent / "outside"
        outside.mkdir()
        (outside / "clean.py").write_text(LINES)
        shutil.rmtree(self.folder / "steps")
        (self.folder / "steps").symlink_to(outside)
        self.fixed()
        self.assertEqual((outside / "clean.py").read_text(), LINES)
        self.assertIn("steps/clean.py", self.shelf.lines("build.jsonl")[-1]["text"])

    def test_a_package_with_a_path_outside_is_refused(self):
        self.assertIn("outside of its folder", self.refused(self.propose, self.on_air() | {"pipeline/../../evil.py": b"x"}))


@unittest.skipUnless(GIT, "needs git")
class GitTests(RunningCase):
    def setUp(self) -> None:
        super().setUp()
        self.parts.agents.commit.side_effect = Agents(self.parts).commit
        self.ran = self.parts.work.parent / "hook-ran"
        git(self.parts.work, "init", "-q")
        for where in (self.parts.work / ".git/hooks", self.parts.home / "hooks"):
            where.mkdir(parents=True, exist_ok=True)
            for hook in ("pre-commit", "post-commit", "commit-msg"):
                (where / hook).write_text(f"#!/bin/sh\ntouch {self.ran}\n")
                (where / hook).chmod(0o755)
        (self.parts.home / ".gitconfig").write_text(f"[core]\nhooksPath = {self.parts.home / 'hooks'}\n")

    def test_what_went_live_is_saved_with_only_the_files_of_this_folder(self):
        for name in ("other-one", "third-one"):
            (self.parts.work / name).mkdir()
            (self.parts.work / name / "pipeline.json").write_text("{}")
        git(self.parts.work, "add", "third-one")                       # alguém já tinha separado outra coisa
        self.fixed()
        self.assertEqual(git(self.parts.work, "log", "--format=%an: %s").strip(), "Racky: daily-orders: Fix for Clean: the total moved")
        self.assertEqual({file.partition("/")[0] for file in git(self.parts.work, "show", "--name-only", "--format=").split()}, {"daily-orders"})
        self.assertFalse(self.ran.exists(), "no hook of the person ran")

    def test_never_a_commit_in_a_repository_of_the_person(self):
        theirs = self.parts.work.parent / "theirs"
        shutil.copytree(self.folder, theirs / "daily-orders")
        git(theirs, "init", "-q")
        self.shelf.link = replace(self.shelf.link, folder=str(theirs / "daily-orders"), ours=False)
        self.fixed()
        self.assertIn("a = 10", (theirs / "daily-orders/steps/clean.py").read_text(), "the files are written")
        self.assertEqual((git(theirs, "rev-list", "--all"), git(self.parts.work, "rev-list", "--all")), ("", ""))
        self.shelf.link = replace(self.shelf.link, folder=str(self.folder), ours=True)
        git(self.folder / "steps", "init", "-q")                       # um repositório da pessoa dentro do nosso, em qualquer lugar da pasta
        self.fixed("x = 1\n")
        self.assertEqual((git(self.folder / "steps", "rev-list", "--all"), git(self.parts.work, "rev-list", "--all")), ("", ""))


class HistoryTests(RunningCase):
    def test_the_name_of_the_app_is_written_as_it_is(self):
        self.yes(self.propose(self.on_air() | {CLEAN: b"x = 1\n"}, title="Fix for Andorim Cargas", why="Andorim Cargas has a new portal."))
        self.yes(self.propose(self.on_air() | {CLEAN: b"x = 2\n"}))
        self.assertEqual([one.why for one in self.shelf.versions[-2:]], ["Fix for Andorim Cargas: Andorim Cargas has a new portal", "Fix for Clean: the total moved"])

    def test_a_folder_that_would_undo_a_fix_says_which_one_and_when(self):
        self.fixed()
        self.clock.pass_(2 * 86400)
        self.assertEqual(self.changes.undoes("daily-orders", self.content(steps__clean=LINES)), ("Undoes the fix of Dec 27 to Clean",))
        self.assertEqual(self.changes.undoes("daily-orders", self.content()), ())
        self.assertEqual(self.changes.undoes("daily-orders", self.content(steps__clean="new\n")), ())
        change = self.propose(self.on_air() | {CLEAN: LINES.encode()}, kind="change")
        self.assertEqual(change.undoes, "Undoes the fix of Dec 27 to Clean")

    def test_keep_the_fix_brings_back_only_the_files_that_would_go_back(self):
        self.fixed()
        self.write("steps/clean.py", LINES)
        self.write("README.md", "Mine, and new")
        self.changes.keep("daily-orders")
        self.assertEqual(((self.folder / "steps/clean.py").read_text(), (self.folder / "README.md").read_text()), (LINES.replace("a = 1", "a = 10"), "Mine, and new"))
        self.assertEqual(self.changes.undoes("daily-orders", self.content()), ())

    def test_going_back_over_several_versions_names_each_one_and_a_new_file_counts(self):
        def version(number: int, **files: str) -> Version:
            return Version(number, "v", "s", 1.0, "app", "x", files=files)
        versions = [version(1, a="1"), version(2, a="2"), version(3, a="2", b="1"), version(4, a="3", b="1")]
        self.assertEqual([one.number for one in undone(versions, {"a": "1", "b": "1"})], [4, 2])
        self.assertEqual([one.number for one in undone(versions, {"a": "3"})], [3], "without the file a version added")
        self.assertEqual([one.number for one in undone(versions, {"a": "2", "b": "1"})], [4])
        self.assertEqual((undone(versions, {"a": "3", "b": "1"}), undone(versions, {"a": "9", "b": "1", "c": "1"}), undone([], {"a": "1"})), ([], [], []))

    def test_a_fix_made_in_the_cloud_enters_the_history_and_the_folder_before_anything_else(self):
        fix = LINES.replace("a = 1", "a = 10")
        swap.publish(self.place, self.on_air() | {CLEAN: fix.encode()}, by="repair", why="Fix for Clean: the total moved", now=self.clock())
        change = self.propose(self.content(steps__clean=fix, steps__more="x = 1\n"), kind="change")
        self.assertEqual([one["file"] for one in change.files], ["steps/more.py"], "compared with the fixed code")
        version = self.shelf.versions[-1]
        self.assertEqual((version.kind, version.by, version.node, version.why), ("fix", "cloud", "clean", "Fix for Clean: the total moved"))
        self.assertEqual(((self.folder / "steps/clean.py").read_text(), self.shelf.deployment.version), (fix, self.code["version"]))

    def test_a_fix_that_went_live_in_the_cloud_can_be_read_and_undone(self):
        base, new = self.on_air(), self.on_air() | {CLEAN: LINES.replace("a = 1", "a = 10").encode()}
        verdict = {"ok": True, "report": "- 3 rows that stopped here passed\n\nmore", "new": package.digest(new)}
        self.place.files.put("repair/verdict/i-1-x/1.json", json.dumps(verdict).encode())
        self.place.state.put("fix", "i-1", {"incident": "i-1", "node": "clean", "state": "applied", "new": package.digest(new), "repair": "i-1-x", "round": 1})
        swap.publish(self.place, new, by="Claude", why="The total moved.", now=self.clock())
        for _ in range(2):
            self.changes.absorb("daily-orders", self.code)
        [change] = self.shelf.changes
        self.assertEqual((change.state, change.kind, change.by, change.node, change.incident, change.title, change.why, change.base, change.sha256),
                         ("applied", "fix", "cloud", "clean", "i-1", "Fix for Clean", "The total moved.", package.digest(base), package.digest(new)))
        self.assertEqual((change.files[0]["file"], change.files[0]["note"]), ("steps/clean.py", "1 line changed"))
        self.assertEqual(change.tested, ({"text": "3 rows that stopped here passed", "state": "ok"},))
        self.assertEqual((self.shelf.versions[-1].change, self.shelf.versions[-1].by), (change.id, "cloud"))
        self.engine.release.assert_not_called()              # a nuvem já soltou o que esperava
        self.changes.rollback("daily-orders", 1, PERSON)
        self.assertEqual(self.on_air()[CLEAN], LINES.encode())

    def test_what_a_plan_is_publishing_is_not_taken_for_a_fix_of_the_cloud(self):
        swap.publish(self.place, self.on_air() | {CLEAN: b"x = 1\n"}, by="app", why="published", now=self.clock())
        plan = Planned(self.shelf.new_id("p"), Plan("mac", "daily-orders", THIS_MAC, "", "abc", (), "Free"), 1.0, "person", "creating")
        self.shelf.keep(plan)
        self.changes.absorb("daily-orders", self.code)
        self.assertEqual(len(self.shelf.versions), 1)
        self.shelf.keep(replace(plan, state="failed"))
        self.changes.absorb("daily-orders", self.code)
        self.assertEqual(self.shelf.versions[-1].kind, "change")


class SettingsTests(RunningCase):
    def save(self, node: str, who: Any = PERSON, **values: Any) -> dict[str, Any]:
        return self.changes.settings("daily-orders", node, {name.replace("__", "."): value for name, value in values.items()}, who)

    def test_what_a_person_changes_runs_at_once_and_only_that(self):
        self.write("steps/clean.py", "half written")
        self.write("pipeline.json", self.design(about="Half an idea"))
        self.assertIn("live now", self.save("rates", config__base="EUR", start__every="1h")["say"])
        design = json.loads(self.on_air()["pipeline/pipeline.json"])
        self.assertEqual((design["nodes"][0]["config"]["base"], design["nodes"][0]["start"], design.get("about")), ("EUR", {"every": "1h"}, None))
        self.assertEqual((self.on_air()[CLEAN], (self.folder / "steps/clean.py").read_text()), (LINES.encode(), "half written"))
        self.assertEqual((self.design()["about"], self.design()["nodes"][0]["config"]["base"]), ("Half an idea", "EUR"))
        self.assertEqual((self.shelf.versions[-1].kind, self.shelf.versions[-1].node, self.shelf.versions[-1].why), ("settings", "rates", "Settings: base: EUR, every: 1h"))
        self.engine.swap.look.assert_called_with(now=True)
        self.parts.approvals.take.assert_not_called()

    def test_a_value_that_does_not_fit_changes_nothing_anywhere(self):
        before, folder = self.code["sha256"], (self.folder / "pipeline.json").read_text()
        for node, values, said in (("rates", {"start__every": "5 seconds"}, "from 1 minute to 31 days"), ("rates", {"config__colour": "red"}, "is not a setting of"), ("pipeline", {"zone": "Mars"}, "not a time zone"),
                                   ("clean", {"code": "/etc/passwd"}, "cannot be changed here"), ("rates", {"connection": "stripe-acme"}, "cannot be changed here"), ("pipeline", {"nodes": []}, "cannot be changed here")):
            with self.subTest(values):
                self.assertIn(said, self.refused(self.save, node, **values))
        self.assertEqual((self.code["sha256"], (self.folder / "pipeline.json").read_text(), len(self.shelf.versions)), (before, folder, 1))

    def test_what_would_go_live_is_asked_first_and_a_no_changes_nothing(self):
        before, folder = self.code["sha256"], (self.folder / "pipeline.json").read_text()
        sure = unittest.mock.Mock(side_effect=Problem("This was not confirmed on this Mac, so nothing changed.", 409))
        self.assertIn("not confirmed", self.refused(self.changes.settings, "daily-orders", "rates", {"config.base": "EUR"}, PAGE, sure))
        self.assertEqual((self.code["sha256"], (self.folder / "pipeline.json").read_text(), len(self.shelf.versions)), (before, folder, 1))
        self.refused(self.changes.settings, "daily-orders", "rates", {"start.every": "5 seconds"}, PAGE, sure)
        self.assertEqual(sure.call_count, 1, "a value that does not fit asks for nothing")

    def test_a_refused_setting_is_named_as_on_the_screen(self):
        self.assertEqual(self.refused(self.save, "rates", config__start_from="banana"), 'Not saved. Start from is not valid. Use days, like "60d", or a date, like "2026-01-31".')
        self.assertTrue(self.refused(self.save, "pipeline", zone="Mars").startswith('Not saved. Zone: "Mars" is not a time zone.'))

    def test_what_an_agent_changes_waits_for_the_person_and_two_of_them_add_up(self):
        self.save("rates", AGENT, config__base="EUR")
        said = self.save("rates", AGENT, start__every="1h")
        self.assertEqual(json.loads(self.on_air()["pipeline/pipeline.json"])["nodes"][0]["config"]["base"], "USD")
        self.assertEqual((self.design()["nodes"][0]["config"]["base"], self.design()["nodes"][0]["start"]), ("EUR", {"every": "1h"}))
        ready = [change for change in self.shelf.changes if change.state == "ready"]
        self.assertEqual([(change.kind, change.title, change.by, change.node) for change in ready], [("settings", "New settings for Rates", "claude", "rates")])
        self.assertEqual([one["text"].strip() for one in ready[0].files[0]["lines"] if one["op"] == "+"], ['"base": "EUR",', '"every": "1h"'])
        self.assertEqual(said["open"], "panel/daily-orders/steps/rates/fix")
        self.yes(ready[0])
        self.assertEqual(json.loads(self.on_air()["pipeline/pipeline.json"])["nodes"][0]["config"]["base"], "EUR")

    def test_before_it_is_on_a_setting_only_changes_the_folder(self):
        self.shelf.deployment = None
        self.write("pipeline.json", self.design(nodes=[*self.design()["nodes"], {"id": "later", "kind": "step", "after": ["clean"], "code": "steps/later.py"}]))
        self.assertEqual(self.save("pipeline", AGENT, limits__events_per_day="500"), {"say": "Saved."})
        self.assertEqual(self.design()["limits"], {"events_per_day": 500})
        self.assertEqual(len(self.shelf.versions), 1)

    def test_a_step_that_is_only_in_the_folder(self):
        self.write("pipeline.json", self.design(nodes=[*self.design()["nodes"], {"id": "later", "kind": "step", "after": ["clean"], "code": "steps/clean.py"}]))
        self.assertIn("next plan", self.save("later", title="Later")["say"])
        self.assertEqual((self.design()["nodes"][-1]["title"], len(self.shelf.versions)), ("Later", 1))

    def test_who_fixes_it_is_for_the_person_to_say(self):
        self.save("pipeline", repair__agent="codex")
        self.assertEqual(self.shelf.link.agent, "codex")
        self.assertRaises(Refused, self.save, "pipeline", AGENT, repair__agent="claude")


class CloudSettingsTests(RunningCase):
    where, account = "aws", CLOUD

    def setUp(self) -> None:
        super().setUp()
        self.deployer = unittest.mock.Mock()
        self.parts.watch.places = {"aws": self.deployer}

    def test_what_the_cloud_keeps_as_a_resource_becomes_a_plan_and_the_rest_runs_at_once(self):
        before = self.code["sha256"]
        self.deployer.plan.return_value.does = "create"
        self.parts.plans.make.return_value = unittest.mock.Mock(spec=Planned)
        said = self.changes.settings("daily-orders", "clean", {"timeout": 300}, PERSON)
        self.assertEqual((self.code["sha256"], said["open"], self.design()["nodes"][1]["timeout"]), (before, "panel/daily-orders/where/rates/plan", 300))
        self.parts.plans.make.assert_called_once_with("daily-orders", "person")
        self.deployer.plan.return_value.does = "code"
        self.changes.settings("daily-orders", "rates", {"start.every": "1h"}, PERSON)
        asked = self.deployer.plan.call_count
        self.changes.settings("daily-orders", "rates", {"config.base": "EUR"}, PERSON)
        design = json.loads(self.on_air()["pipeline/pipeline.json"])["nodes"]
        self.assertEqual((design[0]["start"], design[0]["config"]["base"], design[1].get("timeout")), ({"every": "1h"}, "EUR", None))
        self.assertEqual(self.deployer.plan.call_count, asked, "a field the cloud never sees costs no question")

    def test_how_much_a_fix_may_cost_with_this_mac_closed(self):
        self.deployer.plan.return_value.does = "create"      # quem conserta lá são duas identidades novas
        self.parts.plans.make.return_value = unittest.mock.Mock(spec=Planned)
        for typed, kept in (("2", 2), (" 3 ", 3), ("0", 0)):
            self.changes.settings("daily-orders", "pipeline", {"limits.repair_usd_per_day": typed}, PERSON)
            self.assertEqual(self.design()["limits"]["repair_usd_per_day"], kept)
        for typed in ("lots", "-1", "1000", "2.5"):
            self.assertRegex(self.refused(self.changes.settings, "daily-orders", "pipeline", {"limits.repair_usd_per_day": typed}, PERSON),
                             "^Not saved. Fix with this Mac closed")


class RollbackTests(RunningCase):
    def test_an_old_version_goes_live_again_and_enters_the_history_as_a_new_one(self):
        self.fixed()
        self.changes.rollback("daily-orders", 1, PAGE)
        self.assertEqual((self.on_air()[CLEAN], self.code["by"], (self.folder / "steps/clean.py").read_text()), (LINES.encode(), "web", LINES))
        last = self.shelf.versions[-1]
        self.assertEqual((last.number, last.kind, last.why, last.sha256), (3, "rollback", "Back to version 1: Created", self.shelf.versions[0].sha256))
        self.parts.harness.connector.assert_not_called()  # um passo dá hoje o mesmo que dava
        self.assertRaises(Refused, self.changes.rollback, "daily-orders", 2, AGENT)
        self.assertIn("is the one that runs", self.refused(self.changes.rollback, "daily-orders", 1, PERSON))
        self.assertIn("no version 9", self.refused(self.changes.rollback, "daily-orders", 9, PERSON))

    def test_going_back_is_told_by_what_it_undid(self):
        """Voltar ao conserto de Clean tirou um ajuste de Rates: é em Rates que a tela diz que se mexeu."""
        self.fixed()
        self.changes.settings("daily-orders", "rates", {"config.base": "EUR"}, PERSON)
        self.parts.harness.connector.return_value = Report(True, (), "")
        self.changes.rollback("daily-orders", 2, PERSON)
        self.assertEqual([one.node for one in self.shelf.versions], ["", "clean", "rates", "rates"])

    def test_what_depends_on_an_app_is_tested_first_and_a_version_that_cannot_read_it_stays_out(self):
        self.changes.settings("daily-orders", "rates", {"config.base": "EUR"}, PERSON)
        now = self.code["sha256"]
        self.parts.harness.connector.return_value = Report(False, ({"text": "The app answered 404.", "state": "bad"},), "")
        self.assertEqual(self.refused(self.changes.rollback, "daily-orders", 1, PERSON), "Version 1 cannot read Rates any more: The app answered 404. The code that runs stays.")
        self.assertEqual((self.code["sha256"], len(self.shelf.versions)), (now, 2))
        tested = []
        self.parts.harness.connector.side_effect = lambda folder, app, live: tested.append((app, live, json.loads((folder / "pipeline.json").read_text())["nodes"][0]["config"]["base"])) or Report(True, (), "")
        self.changes.rollback("daily-orders", 1, PERSON)
        self.assertEqual((tested, len(self.shelf.versions)), ([("exchange_rates", {}, "USD")], 3), "with the old settings, for real")

    def test_a_version_nobody_keeps_any_more(self):
        self.fixed()
        self.fixed(LINES.replace("a = 1", "a = 11"))
        self.place.files.all.clear()
        self.assertIn("Version 1 is not kept any more", self.refused(self.changes.rollback, "daily-orders", 1, PERSON))


class EditedTests(unittest.TestCase):
    TEXT = """{
  "racky": 1, "zone": "UTC",
  "nodes": [
    {"id": "shop", "kind": "source", "config": {"shop": "a, \\"b\\" }"}, "start": {"every": "1h"}},
    {
      "id": "clean",
      "kind": "step"
    }
  ],
  "limits": {}
}
"""

    def put(self, node: str, **values: Any) -> str:
        return edited(self.TEXT, node, {name.replace("__", "."): value for name, value in values.items()})

    def test_only_what_was_asked_changes_in_the_text(self):
        for node, values, was, new in (
                ("shop", {"start__every": "6h"}, '{"every": "1h"}', '{"every": "6h"}'), ("shop", {"start__webhook": True}, '{"every": "1h"}', '{"every": "1h", "webhook": true}'),
                ("shop", {"start__every": ""}, '{"every": "1h"}', "{}"), ("shop", {"start__at": "06:00"}, '{"every": "1h"}', '{"at": "06:00"}'),
                ("shop", {"config__start_from": "60d"}, '"a, \\"b\\" }"}', '"a, \\"b\\" }", "start_from": "60d"}'), ("clean", {"title": "Só"}, '"kind": "step"\n', '"kind": "step",\n      "title": "Só"\n'),
                ("clean", {"config__a": 1}, '"kind": "step"\n', '"kind": "step",\n      "config": {"a": 1}\n'), ("pipeline", {"limits__events_per_day": "20"}, '"limits": {}', '"limits": {"events_per_day": 20}'),
                ("pipeline", {"zone": "Europe/Lisbon"}, '"UTC"', '"Europe/Lisbon"'), ("pipeline", {"zone": ""}, ' "zone": "UTC",', ""),
                ("start", {"at": "06:00", "days": ["0", "4"], "zone": "UTC"}, '"limits": {}', '"limits": {},\n  "schedule": {"at": "06:00", "days": ["mon", "fri"]}')):
            with self.subTest(values):
                new_text = self.put(node, **values)
                self.assertEqual(json.loads(new_text), json.loads(self.TEXT.replace(was, new) if values != {"zone": ""} else new_text))
                if values != {"zone": ""}:
                    self.assertEqual(new_text, self.TEXT.replace(was, new))

    def test_every_member_of_any_file_can_be_changed_and_taken_out(self):
        for text in ('{"a": 1}', '{"a":1,"b":2}', '{ "a" : [1, {"a": 2}] , "b" : "}," }', '{\n\t"b": null,\n\t"a": {"a": 3},\n\t"c": []\n}'):
            data = json.loads(text)
            for name in (*data, "new"):
                with self.subTest(text=text, name=name):
                    self.assertEqual(json.loads(put(text, (name,), "x")), data | {name: "x"})
                    self.assertEqual(json.loads(put(text, (name,), None)), {one: value for one, value in data.items() if one != name})

    def test_all_the_days_and_a_time_zone_of_its_own(self):
        design = json.loads(self.put("start", at="06:00", days=[str(day) for day in range(7)], zone="Europe/Lisbon"))
        self.assertEqual(design["schedule"], {"at": "06:00", "zone": "Europe/Lisbon"})


def until(test: unittest.TestCase, true: Any) -> None:
    end = time.monotonic() + 10
    while not true():
        test.assertLess(time.monotonic(), end, "it never happened")
        time.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
