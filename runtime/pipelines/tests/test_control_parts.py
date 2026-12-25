"""A base que as peças do serviço dividem: a foto de um pipeline, o trabalho que passa de um pedido e a casa de mentira dos testes."""
import json
import threading
import unittest

from racky.control import look
from racky.control.jobs import Jobs
from racky.control.look import Seen
from racky.control.parts import PIECES, Parts
from racky.control.server import Problem
from racky.control.store import Change, Repair
from tests.helpers_control import app, house, pipeline


class LookTests(unittest.TestCase):
    def setUp(self):
        self.parts = house(self)
        self.folder = pipeline(self.parts)

    def test_a_pipeline_that_never_ran_is_drawn_from_its_folder(self):
        seen = look.take(self.parts, "daily-orders")
        self.assertEqual(([node.id for node in seen.nodes], list(seen.problems), seen.live, seen.place), (["rates", "clean", "checks", "table"], [], None, "mac"))
        self.parts.changes.live.assert_not_called()
        self.assertRaises(Problem, look.take, self.parts, "nothing-here")

    def test_a_file_written_by_half_does_not_empty_the_screen(self):
        look.take(self.parts, "daily-orders")
        (self.folder / "pipeline.json").write_text('{"racky": 1, "name": "dai')
        seen = look.take(self.parts, "daily-orders")
        self.assertEqual(len(seen.nodes), 4)
        self.assertIn("not valid JSON", seen.problems[0].message)

    def test_the_folder_is_read_again_only_when_something_in_it_changed(self):
        first = look.take(self.parts, "daily-orders").draft
        self.assertIs(look.take(self.parts, "daily-orders").draft, first)
        design = json.loads((self.folder / "pipeline.json").read_text())
        design["nodes"][0]["title"] = "Dollar"
        (self.folder / "pipeline.json").write_text(json.dumps(design))
        self.assertEqual(look.take(self.parts, "daily-orders").nodes[0].title, "Dollar")
        before = look.fingerprint(self.folder)
        (self.folder / ".git").mkdir()
        (self.folder / ".git" / "index").write_text("x")
        self.assertEqual(look.fingerprint(self.folder), before)
        (self.folder / "steps" / "helpers.py").write_text("x = 1")
        self.assertNotEqual(look.fingerprint(self.folder), before)

    def test_new_boxes_of_the_draft_come_after_what_runs(self):
        live = look.take(self.parts, "daily-orders").draft
        self.parts.changes.live.return_value = live
        with_deployment = self.parts.store.of("daily-orders")
        from tests.test_control_store import ACCOUNT
        from racky.places.base import Deployment
        with_deployment.deployment = Deployment("aws", "daily-orders", ACCOUNT, "us-east-1", "v", 1.0)
        design = json.loads((self.folder / "pipeline.json").read_text())
        design["nodes"].append({"id": "copy", "kind": "destination", "title": "Copy", "after": ["checks"], "connector": "sqlite", "config": {"table": "copy"}, "key": ["date"]})
        del design["nodes"][3]
        (self.folder / "pipeline.json").write_text(json.dumps(design))
        seen = look.take(self.parts, "daily-orders")
        self.assertEqual([node.id for node in seen.nodes], ["rates", "clean", "checks", "table", "copy"])
        self.assertEqual(seen.place, "aws")

    def test_what_waits_for_the_person(self):
        shelf = self.parts.store.of("daily-orders")
        for id, state in (("c-00000001", "ready"), ("c-00000002", "discarded"), ("c-00000003", "ready")):
            shelf.keep(Change(id, "change", id, "", "claude", 1.0, "", "", state=state))
        shelf.keep(Repair("r-00000001", "i", "clean", "claude", 1.0, state="gave_up"))
        shelf.keep(Repair("r-00000002", "i", "clean", "claude", 1.0, state="testing"))
        seen = look.take(self.parts, "daily-orders")
        self.assertEqual(([change.id for change in seen.ready], seen.repair.id), (["c-00000001", "c-00000003"], "r-00000002"))

    def test_the_incident_that_holds_the_most_comes_first(self):
        seen = Seen(1.0, incidents={"a": {"state": "open", "waiting": 1, "last": 9}, "b": {"state": "closed", "waiting": 0}, "c": {"state": "open", "waiting": 12, "last": 1}})
        self.assertEqual(list(seen.open), ["c", "a"])


class JobsTests(unittest.TestCase):
    def test_the_same_request_waits_for_the_same_work(self):
        go, began = threading.Event(), []
        jobs = Jobs()

        def work(job):
            began.append(1)
            job.say("Reading page 2")
            go.wait(5)
            return "done"
        one = jobs.do("test:orders:abc", work)
        self.assertFalse(one.wait(0.01))
        two = jobs.do("test:orders:abc", work)
        self.assertIs(one, two)
        self.assertEqual(one.said, "Reading page 2")
        go.set()
        self.assertTrue(two.wait(5))
        self.assertEqual((jobs.take(two), len(began)), ("done", 1))
        self.assertIsNone(jobs.get("test:orders:abc"))
        self.assertIsNot(jobs.do("test:orders:abc", lambda job: "again"), one)

    def test_an_error_reaches_who_asked(self):
        over = threading.Event()
        jobs = Jobs(done=lambda job: over.set())

        def work(job):
            raise Problem("The site did not answer.")
        job = jobs.do("x", work)
        self.assertTrue(over.wait(5))
        self.assertTrue(job.wait(5))
        with self.assertRaisesRegex(Problem, "did not answer"):
            jobs.take(job)


class HouseTests(unittest.TestCase):
    def test_every_piece_has_its_double_and_the_double_keeps_the_contract(self):
        parts = house(self)
        self.assertEqual(set(PIECES), {name for name in Parts.__annotations__ if name not in ("home", "store", "work", "hub", "jobs", "dev", "now", "log", "version", "gate", "screens")})
        with self.assertRaises(TypeError):
            parts.plans.make("only-the-name")
        with self.assertRaises(AttributeError):
            parts.plans.create_everything
        self.assertRaisesRegex(Problem, "Open Racky", parts.bridge.ask, "open", {"url": "https://a.example"})
        parts.bridge.ask.side_effect = app(open=lambda args: args["url"])
        self.assertEqual(parts.bridge.ask("open", {"url": "https://a.example"}), "https://a.example")


if __name__ == "__main__":
    unittest.main()
