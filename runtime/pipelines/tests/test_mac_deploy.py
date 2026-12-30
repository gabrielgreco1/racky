"""Ligar, mudar, pausar e apagar um pipeline deste Mac: o que a pessoa lê antes do sim, o que fica no disco e o que volta quando o Racky abre."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import time
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest import mock

from racky.connect import auth
from racky.engine import swap
from racky.engine.core import Engine
from racky.places import package
from racky.places.base import Account, Approval, Command, Deployment, NotApproved, Plan, Unfinished
from racky.places.mac.deploy import MacDeployer
from racky.places.mac.ports import FileVault
from racky.ports import Place, PlaceError
from tests.test_mac_engine import HERE, LIVE, ORDERS, STEPS, ThisMac, rows, write
from tests.test_mac_sandbox import ROOT, until

SHEET = {"racky": 1, "app": "sheet", "title": "Sheet", "logo": "x", "hosts": ["{shop}.example.com", "sheet.example.com"],
         "auth": {"fields": [{"name": "shop", "title": "Shop"}, {"name": "key", "title": "Key", "secret": True}],
                  "send": {"headers": {"X-Key": "{key}"}}}, "writes": {"how": ["append"]}}
UV = '''#!/bin/sh
printf '%s\\n' "$@" >> "$(dirname "$0")/asked"
grep -q missing-package "$(dirname "$0")/../code/requirements.txt" && { echo "error: missing-package was not found" >&2; exit 1; }
while [ "$1" != --target ]; do shift; done
mkdir -p "$2/rare" && echo "TIMES = 5" > "$2/rare/__init__.py"
'''


def package_of(place: Place, version: str) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(place.files.get(f"code/{version}.zip"))) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


class Killed(BaseException):
    """O Racky morreu bem aqui: nada do que vem depois acontece."""


class Deploying(ThisMac):
    def setUp(self):
        super().setUp()
        self.vault = FileVault(self.home / "vault")
        self.here = self.home / "pipelines" / "shop-orders"
        self.said: list[str] = []
        self.saved: list[Deployment] = []
        self.racky = self.open()

    def open(self, **options) -> MacDeployer:
        """O Racky abre: outro serviço, com a mesma casa."""
        made = MacDeployer(self.keeper(**options), Command(str(self.home / "bin" / "uv")))
        self.addCleanup(made.close)
        return made

    def reopen(self, **options) -> dict[str, str]:
        self.racky.close()
        self.racky = self.open(**options)
        return self.racky.wake()

    def planned(self, pipeline, current: Deployment | None = None) -> Plan:
        return self.racky.plan(pipeline, *self.racky.accounts(), current)

    def yes(self, plan: Plan) -> Approval:
        return Approval(plan.hash, "app", time.time())

    def create(self, pipeline, current: Deployment | None = None, save=None) -> Deployment:
        plan = self.planned(pipeline, current)
        return self.racky.create(pipeline, plan, self.yes(plan), {}, self.said.append, save or self.saved.append)

    def remove(self, deployment: Deployment, data: bool = True, save=None) -> list:
        plan = self.racky.removal("shop-orders", deployment, data)
        return self.racky.remove(plan, deployment, self.yes(plan), self.said.append, save or self.saved.append)

    def live(self, **changes):
        return self.pipeline("live", {"shop": LIVE, **changes})

    def disk(self) -> set[str]:
        return {path.name for path in self.here.iterdir()} if self.here.exists() else set()


class WhatThePersonReads(Deploying):
    def test_one_line_for_what_turns_on_each_sign_in_each_destination_and_the_packages(self):
        write(self.home / "code", {"connectors/sheet/connector.json": SHEET, "connectors/sheet/connector.py": "def write(ctx, rows): pass",
                                   "requirements.txt": "# tables\npandas==2.3.3\nopenpyxl  # Excel\n"})
        pipeline = self.live(table={"connector": "sheet", "connection": "sheet-acme", "config": {}, "how": "append"})
        before = sorted(self.home.rglob("*"))
        self.assertEqual([item.detail for item in self.planned(pipeline).items if item.name == "sheet-acme"], ["Not signed in yet"])
        self.assertEqual(sorted(self.home.rglob("*")), before, "a plan writes nothing")
        self.vault.write("sheet-acme", json.dumps(auth.filled(pipeline.connectors["sheet"], {"shop": "acme", "key": "k1-secret"}, 1.0)))
        plan = self.planned(pipeline)
        self.assertEqual([(item.service, item.name, item.detail) for item in plan.items], [
            ("This Mac", "shop-orders", "Always on while Racky is open. Pauses after 20,000 events in a day"),
            ("Your Sheet sign-in", "sheet-acme", "Goes only to acme.example.com, sheet.example.com"),
            ("Sheet", "Sheet", "Adds rows"),
            ("Python packages", "requirements.txt", "pandas==2.3.3, openpyxl. They come from PyPI")])
        self.assertEqual((plan.does, plan.cost, plan.warnings),
                         ("create", "Free", ("Stops while this Mac sleeps or Racky is closed. It catches up when Racky opens again.",)))
        self.assertNotIn("k1-secret", str(plan))

    def test_when_a_pipeline_of_runs_starts(self):
        for schedule, words in (({"at": "06:00", "zone": "America/Sao_Paulo"}, "Every day, 06:00, America/Sao Paulo. Checked every minute"),
                                (None, "Only when you run it")):
            write(self.home / "code", {"pipeline.json": json.loads((self.pipeline("runs", {}).folder / "pipeline.json").read_text())
                                       | {"schedule": schedule, "limits": {"events_per_day": 500}}})
            with self.subTest(words):
                item, *_ = self.planned(self.reload()).items
                self.assertEqual(item.detail, f"{words}. Pauses after 500 events in a day")

    def reload(self):
        from racky import model
        return model.load(self.home / "code")

    def test_the_same_plan_has_the_same_hash_and_any_change_has_another(self):
        first = self.planned(self.live())
        self.assertEqual(self.planned(self.live()).hash, first.hash)
        write(self.home / "code", {"steps/clean.py": STEPS.replace("* 2", "* 3")})
        self.assertNotEqual(self.planned(self.live()).hash, first.hash)

    def test_packages_come_from_pypi_and_from_nowhere_else(self):
        for line in ("--index-url https://evil.example", "rare @ https://evil.example/rare.whl", "./rare", "git+https://evil.example/rare", "-e ."):
            write(self.home / "code", {"requirements.txt": f"pandas\n{line}\n"})
            with self.subTest(line), self.assertRaisesRegex(PlaceError, "can only name packages of PyPI"):
                self.planned(self.live())

    def test_only_what_changes_for_one_that_is_on(self):
        current = self.create(self.live())
        plan = self.planned(self.live(), current)
        self.assertEqual((plan.does, plan.items, plan.warnings), ("code", (), ()))
        plan = self.planned(self.live(table={"how": "merge", "key": ["order_id", "total"]}), current)
        self.assertEqual([(item.name, item.change) for item in plan.items], [("Table", "update")])
        self.assertEqual(plan.does, "create")


class TurningOn(Deploying):
    def test_nothing_happens_without_a_yes_to_this_very_plan(self):
        pipeline = self.live()
        plan = self.planned(pipeline)
        gone = replace(plan, account=Account("mac", "mac", "This Mac", "somebody-else"))
        for name, asked, approval in (("another plan", plan, Approval("0" * 64, "app", time.time())),
                                      ("an old yes", plan, Approval(plan.hash, "app", time.time() - 1801)),
                                      ("another person", gone, self.yes(gone)),
                                      ("a plan to remove", replace(plan, does="remove"), self.yes(replace(plan, does="remove")))):
            with self.subTest(name), self.assertRaises(NotApproved):
                self.racky.create(pipeline, asked, approval, {}, self.said.append, self.saved.append)
        write(self.home / "code", {"steps/clean.py": STEPS + "\n"})
        with self.assertRaisesRegex(NotApproved, "The code changed"):
            self.racky.create(pipeline, plan, self.yes(plan), {}, self.said.append, self.saved.append)
        self.assertEqual((self.saved, self.disk()), ([], set()))

    def test_the_approved_copy_runs_whatever_happens_to_the_folder(self):
        pipeline = self.live()
        plan = self.planned(pipeline)
        done = self.create(pipeline)
        shutil.rmtree(self.home / "code")
        self.everything_arrived()
        place = self.racky.connect(done)
        code = place.state.get("meta", "code").data
        self.assertEqual((code["sha256"], code["by"], done.code, done.version, done.state), (plan.code, "app", plan.code, plan.version, "ready"))
        self.assertEqual(self.racky.running(*self.racky.accounts()), [done])
        self.assertEqual(self.saved[-1], done)
        self.assertEqual([(one.state, [(thing["kind"], thing["state"]) for thing in one.things]) for one in self.saved], [
            ("creating", [("state", "making"), ("files", "making")]), ("creating", [("state", "made"), ("files", "made")]),
            ("creating", [("state", "made"), ("files", "made"), ("code", "making")]),
            ("creating", [("state", "made"), ("files", "made"), ("code", "made")]),
            ("ready", [("state", "made"), ("files", "made"), ("code", "made")])])
        self.assertEqual(stat.S_IMODE((self.here / "versions" / done.version).stat().st_mode), 0o700)

    def test_the_first_question_does_not_wait_for_the_clock(self):
        with mock.patch.object(Engine, "tick", return_value={}):
            self.create(self.live())
            self.everything_arrived()

    def test_racky_closed_at_any_point_of_it(self):
        """Quem morre no meio deixa no registro tudo que está no disco. Continuar termina, e apagar limpa."""
        pipeline = self.live(table=HERE)
        total = len(self.steps(lambda save: self.create(pipeline, save=save)))
        self.assertGreater(total, 6)
        for stop in range(total):
            for then in ("continue", "remove"):
                with self.subTest(stop=stop, then=then):
                    self.remove(Deployment("mac", "shop-orders", *self.racky.accounts(), "", "", 0.0))
                    self.assertEqual(self.disk(), set())
                    with self.assertRaises(Killed):
                        self.steps(lambda save: self.create(pipeline, save=save), stop)
                    self.reopen()
                    left = self.saved[-1]
                    known = {thing["kind"] for thing in left.things}
                    self.assertLessEqual({item.name for item in self.racky.removal("shop-orders", left, True).items},
                                         {thing["id"] for thing in left.things}, "nothing on the disk is unknown")
                    self.assertTrue(known)
                    if then == "continue":
                        self.assertEqual(self.create(pipeline, left).state, "ready")
                    else:
                        self.assertEqual((self.remove(left), self.disk()), ([], set()))

    def steps(self, do, stop: int = 1000) -> list[Deployment]:
        """Faz `do`; o Racky morre logo depois da gravação `stop` do registro."""
        def save(deployment: Deployment) -> None:
            seen.append(deployment)
            self.saved.append(deployment)
            if len(seen) > stop:
                raise Killed
        seen: list[Deployment] = []
        do(save)
        return seen

    def test_what_fails_says_what_is_there(self):
        pipeline = self.live()
        self.here.mkdir(parents=True)
        (self.here / "versions").write_text("a file where the folder goes")
        with self.assertRaises(Unfinished) as caught:
            self.create(pipeline)
        self.assertRegex(str(caught.exception), "^shop-orders is not on yet. ")
        self.assertEqual((caught.exception.deployment.state, self.saved[-1]), ("creating", caught.exception.deployment))
        self.assertIsInstance(caught.exception.__cause__, OSError)

    def test_a_change_of_code_does_not_stop_what_is_in_the_middle(self):
        self.world.slow = "/table"
        current = self.create(self.live())
        running = self.racky.connect(current)
        self.assertTrue(self.world.waiting.wait(30))
        write(self.home / "code", {"steps/clean.py": STEPS.replace("* 2", "* 3")})
        changed = self.create(self.live(), current)
        self.assertNotEqual(changed.version, current.version)
        self.assertIs(self.racky.connect(changed), running, "it never stopped")
        self.world.slow = ""
        self.world.gate.set()
        self.assertTrue(until(lambda: len(self.world.table) == ORDERS, 30))
        self.assertEqual(self.reopen(), {})
        self.assertEqual(os.listdir(self.here / "versions"), [changed.version], "the one from before left")

    def test_new_code_the_engine_does_not_open_is_not_called_ready(self):
        current = self.create(self.live())
        write(self.home / "code", {"steps/clean.py": STEPS + "\n"})
        with mock.patch.object(swap.Swap, "_load", side_effect=OSError("No space left on device")):
            with self.assertRaisesRegex(Unfinished, "The new code could not be opened, so the one from before is still running"):
                self.create(self.live(), current)
        self.assertEqual(self.racky._keeper.get("shop-orders").engine.swap.version, current.version)

    def test_packages_come_only_after_the_yes_and_go_with_the_code(self):
        write(self.home, {"bin/uv": UV, "code/requirements.txt": "rare==1.0\n",
                          "code/steps/clean.py": "import rare\n" + STEPS.replace("* 2", "* rare.TIMES")})
        (self.home / "bin" / "uv").chmod(0o700)
        pipeline = self.live()
        plan = self.planned(pipeline)
        self.assertFalse((self.home / "bin" / "asked").exists())
        done = self.create(pipeline)
        asked = (self.home / "bin" / "asked").read_text().split()
        self.assertEqual(asked[:6], ["pip", "install", "--only-binary", ":all:", "--default-index", "https://pypi.org/simple"])
        self.everything_arrived(times=5)
        self.assertNotEqual(done.version, plan.version, "what runs has the packages inside")
        with self.subTest("a change of code takes the same ones, without asking anybody"):
            write(self.home / "code", {"steps/clean.py": "import rare\n" + STEPS.replace("* 2", "* rare.TIMES + 0")})
            done, before = self.create(self.live(), done), done
            self.assertNotEqual(done.version, before.version)
            content = package_of(self.racky.connect(done), done.version)
            self.assertEqual(content["pipeline/packages/rare/__init__.py"], b"TIMES = 5\n")
            self.assertEqual((self.home / "bin" / "asked").read_text().split(), asked)
        with self.subTest("a fix takes its packages too, and so does the next start"):
            here = self.racky.connect(done)
            content = package.files(pipeline, "mac") | {"pipeline/packages/rare/__init__.py": b"TIMES = 7"}
            fixed = swap.publish(here, content, by="app", why="A newer rare", now=time.time())["version"]
            for again in (False, True):
                if again:
                    self.assertEqual(self.reopen(), {})
                    self.assertEqual(os.listdir(self.here / "versions"), [fixed])
                self.world.table.clear()
                self.racky.connect(done).state.delete("cursor", "shop")
                engine = self.racky._keeper.get("shop-orders").engine
                engine.swap.look(now=True)
                node = engine.pipeline.node("clean")
                [(row, _)] = engine.hands.step(node, [{"order_id": "1", "total": 2}], time.time() + 20)
                self.assertEqual(row["more"], 14)

    def test_packages_that_do_not_exist(self):
        write(self.home, {"bin/uv": UV, "code/requirements.txt": "missing-package\n"})
        (self.home / "bin" / "uv").chmod(0o700)
        with self.assertRaisesRegex(PlaceError, "^The packages in requirements.txt could not be installed: missing-package was not found$"):
            self.create(self.live())
        self.assertEqual((self.saved, self.disk()), ([], set()))
        (self.home / "bin" / "uv").unlink()
        with self.assertRaisesRegex(PlaceError, "uv is not installed on this Mac"):
            self.create(self.live())


class WhenRackyOpens(Deploying):
    def test_what_was_on_is_on_again_and_a_broken_one_does_not_hold_it(self):
        done = self.create(self.live())
        broken = self.home / "pipelines" / "broken" / "files" / "racky"
        broken.mkdir(parents=True)
        (broken / "deployment.json").write_text((self.here / "files" / "racky" / "deployment.json").read_text().replace("shop-orders", "broken"))
        self.assertEqual(self.reopen(), {"broken": "The approved code of broken is not on this Mac."})
        self.everything_arrived()
        self.assertEqual([crash["text"] for crash in self.racky.crashes(replace(done, pipeline="broken"), 0)],
                         ["The approved code of broken is not on this Mac."])
        self.assertEqual(self.racky.crashes(done, 0), [])
        self.assertEqual(self.racky.wake(), {"broken": "The approved code of broken is not on this Mac."}, "asking again starts nothing twice")

    def test_damaged_code_does_not_run(self):
        done = self.create(self.live())
        self.racky.close()
        shutil.rmtree(self.here / "versions")
        archive = self.here / "files" / "code" / f"{done.version}.zip"
        archive.write_bytes(package.pack({"pipeline/pipeline.json": b"{}"}))
        self.assertEqual(self.reopen(), {"shop-orders": f"The code of version {done.version} is damaged on this Mac."})

    def test_paused_it_stays_paused_until_the_person_says_so(self):
        done = self.create(self.live())
        self.everything_arrived()
        self.racky.pause(done, True)
        self.assertEqual(self.reopen(), {})
        place = self.racky.connect(done)
        self.assertEqual(place.state.get("meta", "paused").data["why"], "person")
        self.world.table.clear()
        place.queue.send([{"t": "poll", "source": "shop", "slot": "later"}])
        self.assertTrue(until(lambda: place.state.list("held:paused")))
        self.assertEqual(self.world.table, {})
        self.racky.pause(done, False)
        self.assertIsNone(place.state.get("meta", "paused"))
        self.assertTrue(until(lambda: not place.state.list("held:paused")))

    def test_reading_one_that_is_not_running(self):
        done = self.create(self.live())
        self.racky._keeper.stop("shop-orders")
        self.assertEqual(self.racky.connect(done).state.get("meta", "code").data["version"], done.version)
        self.racky.pause(done, True)
        self.assertIs(self.racky.connect(done), self.racky.connect(done))
        with self.assertRaisesRegex(PlaceError, "^gone is not on this Mac any more.$"):
            self.racky.connect(replace(done, pipeline="gone"))
        self.assertFalse((self.home / "pipelines" / "gone").exists())

    def test_what_the_engine_could_not_tell(self):
        done = self.create(self.live())
        engine = self.racky._keeper.get("shop-orders").engine
        engine.work = lambda messages, deadline: 1 / 0
        self.racky.connect(done).queue.send([{"t": "poll", "source": "shop", "slot": "x"}])
        self.assertTrue(until(lambda: self.racky.crashes(done, 0)))
        crash = self.racky.crashes(done, 0)[0]
        self.assertEqual((crash["kind"], "division by zero" in crash["text"]), ("ZeroDivisionError", True))
        self.assertEqual(self.racky.crashes(done, time.time() + 60), [])


class TurningOff(Deploying):
    def on(self) -> Deployment:
        done = self.create(self.live(table=HERE))
        write(self.here, {"link.json": "{}", "plans/1.json": "{}"})  # do serviço, não do lugar
        self.assertTrue(until(lambda: len(rows(self.racky.connect(done))) == ORDERS, 30))
        return done

    def test_everything_of_ours_leaves_and_nothing_else(self):
        done = self.on()
        self.vault.write("shop", "{}")
        plan = self.racky.removal("shop-orders", done, True)
        self.assertEqual([(item.name, item.change, item.keeps) for item in plan.items], [
            ("versions", "delete", False), ("state.sqlite3", "delete", True), ("files", "delete", True), ("tables.sqlite3", "delete", True)])
        self.assertEqual(plan.warnings, ("Everything shop-orders kept on this Mac is deleted forever: state, files, tables.",))
        for asked, approval in ((plan, Approval("0" * 64, "app", time.time())), (self.planned(self.live()), self.yes(self.planned(self.live())))):
            with self.assertRaises(NotApproved):
                self.racky.remove(asked, done, approval, self.said.append, self.saved.append)
        self.assertIsNotNone(self.racky._keeper.get("shop-orders"))
        self.assertEqual(self.remove(done), [])
        self.assertEqual(self.disk(), {"link.json", "plans"})
        self.assertEqual((self.saved[-1].state, self.saved[-1].things, self.racky.running(*self.racky.accounts())), ("removing", (), []))
        self.assertEqual((self.reopen(), self.vault.read("shop")), ({}, "{}"))

    def test_the_data_stays_when_the_person_asks_and_the_next_one_goes_on_from_it(self):
        done = self.on()
        plan = self.racky.removal("shop-orders", done, False)
        self.assertEqual(({item.name for item in plan.items if item.change == "keep"}, plan.warnings), ({"state.sqlite3", "files", "tables.sqlite3"}, ()))
        self.assertEqual({(item.name, item.change) for item in self.remove(done, data=False)},
                         {("state.sqlite3", "keep"), ("files", "keep"), ("tables.sqlite3", "keep")})
        self.assertEqual((self.reopen(now=lambda: time.time() + 120), self.racky.running(*self.racky.accounts())), ({}, []), "it does not turn on by itself")
        self.assertFalse((self.here / "versions").exists())
        asked = len(self.server.seen)
        self.create(self.live(table=HERE))
        self.assertTrue(until(lambda: len(self.server.seen) > asked))
        self.assertEqual(self.server.seen[asked].query["after"], str(ORDERS), "it asks only for what is new")

    def test_racky_closed_in_the_middle_of_it(self):
        for stop in range(5):
            with self.subTest(stop):
                done = self.on()
                saves: list[Deployment] = []

                def save(deployment: Deployment) -> None:
                    saves.append(deployment)
                    if len(saves) > stop:
                        raise Killed
                with self.assertRaises(Killed):
                    self.remove(done, save=save)
                self.assertEqual({thing["id"] for thing in saves[-1].things}, self.disk() & {"versions", "state.sqlite3", "files", "tables.sqlite3"})
                self.reopen()
                self.assertEqual(self.remove(saves[-1]), [])
                self.assertEqual(self.disk(), {"link.json", "plans"})

    def test_what_is_not_in_the_record_is_shown_as_found(self):
        done = self.on()
        items = self.racky.removal("shop-orders", replace(done, things=done.things[:1]), True).items
        self.assertEqual([item.name for item in items if item.detail.endswith("Found, made by Racky")], ["versions", "files", "tables.sqlite3"])

    def test_another_racky_that_is_running_it(self):
        done = self.on()
        other = self.open()
        plan = other.removal("shop-orders", done, True)
        with self.assertRaisesRegex(PlaceError, "^shop-orders is already running on this Mac.$"):
            other.remove(plan, done, self.yes(plan), self.said.append, self.saved.append)
        self.assertTrue((self.here / "state.sqlite3").exists())

    def test_what_does_not_leave_is_told(self):
        done = self.on()
        locked = self.here / "files" / "locked"
        locked.write_bytes(b"x")
        os.chflags(locked, stat.UF_IMMUTABLE)
        self.addCleanup(lambda: locked.exists() and os.chflags(locked, 0))
        left = self.remove(done)
        self.assertEqual([(item.name, item.change) for item in left], [("files", "delete")])
        self.assertEqual([thing["id"] for thing in self.saved[-1].things], ["files"])
        os.chflags(locked, 0)
        self.assertEqual(self.remove(self.saved[-1]), [])


class NoCodeOfAPipelineInHere(unittest.TestCase):
    OUTSIDE = re.compile(r"InProcess|worker\.execute|worker import .*\bexecute\b|racky\.engine\.start\b|racky\.engine import .*\bstart\b")

    def test_the_service_never_runs_it_in_its_own_process(self):
        """`InProcess`, e o `engine.start` que o usa, rodam o código de fora no processo de quem chama: na nuvem ele está sozinho, aqui está o cofre."""
        self.assertRegex((ROOT / "racky/engine/start.py").read_text("utf-8"), self.OUTSIDE)  # é assim que se faz numa nuvem
        for folder in ("racky/control", "racky/places/mac"):
            files = list((ROOT / folder).rglob("*.py"))
            self.assertTrue(files)
            for path in files:
                with self.subTest(str(path)):
                    self.assertNotRegex(path.read_text("utf-8"), self.OUTSIDE)


if __name__ == "__main__":
    unittest.main()
