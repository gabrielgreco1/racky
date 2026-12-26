"""O sim da pessoa: cada regra dele, com um teste que tenta furar."""

import unittest
from pathlib import Path

from racky.control.approvals import AUTOMATED, Approvals
from racky.control.gate import Refused, Who
from racky.control.parts import Dev
from racky.control.server import Problem
from racky.places.base import Account, NotApproved, Plan
from tests.helpers_control import AGENT, PAGE, PERSON, app, house

HASH, LINES = "a" * 64, ["Create Lambda: racky-orders-work"]


class TheYes(unittest.TestCase):
    def setUp(self):
        self.parts = house(self, approvals=Approvals)
        self.take = lambda who=PERSON, hash=HASH: self.parts.approvals.take(who, hash, "Create orders in AWS", LINES)

    def read(self, who=PERSON, hash=HASH, seconds=2.0):
        self.parts.approvals.offered(who, hash)
        self.parts.now.pass_(seconds)

    def refused(self, *args, **more):
        with self.assertRaises((Problem, Refused)) as no:
            self.take(*args, **more)
        return no.exception.text

    def test_a_click_in_the_app_is_enough(self):
        self.read()
        yes = self.take()
        self.assertEqual((yes.hash, yes.by, yes.at), (HASH, "app", self.parts.now()))
        self.parts.bridge.ask.assert_not_called()

    def test_what_was_never_on_the_screen_is_not_approved(self):
        self.assertIn("Read it first", self.refused())
        self.read(hash="b" * 64)
        self.assertIn("Read it first", self.refused())

    def test_the_click_that_was_already_coming_when_the_screen_changed_does_not_count(self):
        self.read(seconds=0.9)
        self.assertIn("Read it first", self.refused())
        self.parts.approvals.offered(PERSON, HASH)      # a mesma tela, redesenhada: conta desde a primeira vez
        self.parts.now.pass_(0.2)
        self.take()

    def test_a_clock_that_went_back_does_not_lock_the_button(self):
        self.read()
        self.parts.now.pass_(-3600)
        self.assertIn("Read it first", self.refused())   # não dá para saber há quanto tempo está na tela: conta de novo
        self.parts.now.pass_(1.5)
        self.take()

    def test_it_counts_only_where_it_was_read(self):
        self.read(who=PAGE)
        self.assertIn("Read it first", self.refused())
        self.assertIn("Read it first", self.refused(Who("web", "web-other")))

    def test_it_serves_once_everywhere(self):
        self.read()
        self.parts.approvals.offered(PAGE, HASH)
        self.parts.now.pass_(5)
        self.take()
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": {"ok": True}})
        for who in (PERSON, PAGE):
            self.assertIn("Read it first", self.refused(who))

    def test_an_agent_never_approves_even_what_a_person_read(self):
        self.read()
        self.parts.approvals.offered(AGENT, HASH)
        self.parts.now.pass_(5)
        self.assertEqual(self.refused(AGENT), "Only you can do this, in Racky.")
        with self.assertRaises(Refused):
            self.parts.approvals.confirm(AGENT, "Go back", [])
        self.take()                                     # e a tentativa dele não gasta o que ela leu

    def test_it_is_only_for_this_plan_and_for_30_minutes(self):
        plan = Plan("aws", "orders", Account("aws", "1", "acme"), "us-east-1", "v1", (), "Free")
        self.read(hash=plan.hash)
        yes = self.take(hash=plan.hash)
        yes.check(plan, self.parts.now() + 1700)
        with self.assertRaises(NotApproved):
            yes.check(plan, self.parts.now() + 1900)

    def test_a_long_day_does_not_fill_the_memory(self):
        self.read(seconds=0)
        for n in range(3000):
            self.parts.approvals.offered(PERSON, f"{n:064x}")
        self.parts.now.pass_(5)
        self.assertIn("Read it first", self.refused())
        self.take(hash=f"{2999:064x}")


class FromThePage(unittest.TestCase):
    def setUp(self):
        self.parts = house(self, approvals=Approvals)
        self.parts.approvals.offered(PAGE, HASH)
        self.parts.now.pass_(2)

    def take(self, lines=LINES):
        return self.parts.approvals.take(PAGE, HASH, "Create orders in AWS", lines)

    def test_the_mac_shows_what_will_be_done_and_asks(self):
        asked = []
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": lambda args: asked.append(args) or {"ok": True}})
        self.assertEqual(self.take().by, "web")
        self.assertEqual(asked, [{"title": "Create orders in AWS", "lines": LINES}])

    def test_no_and_no_app_change_nothing_and_it_can_be_tried_again(self):
        for answers in ({"person.confirm": {"ok": False}}, {}):
            self.parts.bridge.ask.side_effect = app(**answers)
            with self.assertRaises(Problem):
                self.take()
            self.parts.now.pass_(2)
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": {"ok": True}})
        self.take()

    def test_a_second_click_while_the_mac_asks_does_not_open_a_second_question(self):
        def answer(args):
            with self.assertRaises(Problem):
                self.take()
            return {"ok": True}
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": answer})
        self.take()
        self.assertEqual(self.parts.bridge.ask.call_count, 1)

    def test_what_a_text_from_outside_hides_is_shown_and_a_long_list_says_how_much_is_missing(self):
        asked = []
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": lambda args: asked.append(args) or {"ok": True}})
        self.take(["Delete \u202eelbat", *(f"Create {n}" for n in range(60))])
        lines = asked[0]["lines"]
        self.assertEqual(lines[0], "Delete \\u202eelbat")
        self.assertEqual((len(lines), lines[-1]), (40, "And 22 more. The page shows all of them."))


class WhileAProgramDrivesTheApp(unittest.TestCase):
    def yes(self, dev, who=PERSON):
        parts = house(self, dev=dev, approvals=Approvals)
        parts.bridge.ask.side_effect = app(**{"person.confirm": {"ok": True}})
        parts.approvals.offered(who, HASH)
        parts.now.pass_(5)
        parts.approvals.confirm(who, "Go back", [])
        return parts.approvals.take(who, HASH, "Create", [])

    def test_no_yes_counts(self):
        for who in (PERSON, PAGE):
            with self.assertRaises(Problem) as no:
                self.yes(Dev(automation=True), who)
            self.assertEqual((no.exception.text, no.exception.status), (AUTOMATED, 403))

    def test_only_a_development_service_lets_it(self):
        self.assertEqual(self.yes(Dev(automation=True, control=True)).hash, HASH)


class OneDoor(unittest.TestCase):
    def test_an_approval_is_born_in_one_file(self):
        control = Path(__file__).resolve().parents[1] / "racky" / "control"
        born = [file.name for file in control.rglob("*.py") if " Approval(" in file.read_text("utf-8").replace("class Approval(", "")]
        self.assertEqual(born, ["approvals.py"])

    def test_no_pipeline_code_is_imported_by_the_service(self):
        control = Path(__file__).resolve().parents[1] / "racky" / "control"
        self.assertEqual([file.name for file in control.rglob("*.py") if "InProcess" in file.read_text("utf-8")], [])


if __name__ == "__main__":
    unittest.main()
