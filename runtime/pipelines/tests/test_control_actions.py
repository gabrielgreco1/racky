"""A tabela de ações: quem pode, o que chega em cada peça, e o que a pessoa lê depois do clique."""

import unittest
import unittest.mock
from dataclasses import replace

from racky import model
from racky.control import actions
from racky.control.actions import Actions
from racky.control.approvals import Approvals
from racky.control.gate import Refused
from racky.control.jobs import Job
from racky.control.look import Seen
from racky.control.parts import Dev, Report
from racky.control.plans import Plans
from racky.control.server import Problem
from racky.control.store import Change, Planned, Version
from racky.engine import hold
from racky.engine.core import Engine
from racky.places.base import Account, Deployment, Item, Plan
from racky.ports import PlaceError
from tests.helpers_control import AGENT, PAGE, PERSON, app, house, pipeline
from tests.memory_place import memory_place

NAME = "daily-orders"
SHA = "c" * 64
PERSON_ONLY = ("allow.today", "discard", "place.choose", "place.account", "place.use", "plan.approve", "plan.discard", "fix.approve", "fix.discard", "fix.keep", "auto_fix",
               "rollback", "move", "add", "connector.build", "ask", "answer", "fix.start", "notice.seen", "ui.open_file", "session.trust")


class Doing(unittest.TestCase):
    dev = Dev()

    def setUp(self):
        self.parts = house(self, actions=Actions, approvals=Approvals, dev=self.dev)
        self.folder = pipeline(self.parts)
        self.shelf = self.parts.store.of(NAME)

    def do(self, id, who=PERSON, /, **args):
        return self.parts.actions.do(NAME, id, args, who)

    def refused(self, id, who=PERSON, /, **args):
        with self.assertRaises((Problem, Refused)) as no:
            self.do(id, who, **args)
        return no.exception

    def who(self):
        return [{name: value for name, value in line.items() if name != "at"} for line in self.shelf.lines("who.jsonl")]


class WhoMay(Doing):
    def test_an_agent_is_refused_everywhere_the_table_says_only_the_person(self):
        self.assertEqual({id for id, act in actions.TABLE.items() if not act.agent}, set(PERSON_ONLY))
        for id in PERSON_ONLY:
            self.assertEqual((self.refused(id, AGENT).status, self.refused(id, AGENT).text), (403, "Only you can do this, in Racky."), id)
        self.assertEqual(self.who(), [], "and nothing was done")

    def test_a_button_nobody_knows_and_a_pipeline_that_is_not_here(self):
        self.assertEqual(self.refused("drop.everything").status, 404)
        with self.assertRaises(Problem) as no:
            self.parts.actions.do("other", "run", {}, PERSON)
        self.assertEqual(no.exception.status, 404)

    def test_allowing_the_folder_reaches_only_the_agent_that_asks(self):
        asked = []
        self.parts.bridge.ask.side_effect = app(**{"session.trust": lambda args: asked.append(args) or {}})
        self.parts.agents.state.return_value = {"state": "asks", "session": "s-1", "text": "", "said": ""}
        self.assertEqual(self.refused("session.trust", session="s-2").status, 409)
        self.do("session.trust", session="s-1")
        self.parts.agents.state.return_value = {"state": "working", "session": "s-1", "text": "", "said": ""}
        self.assertEqual(self.refused("session.trust", session="s-1").status, 409)
        self.assertEqual(asked, [{"session": "s-1"}])

    def test_the_editor_opens_a_file_of_the_folder_and_no_other(self):
        """O botão existia nas duas telas, e o serviço não o conhecia."""
        asked = []
        self.parts.bridge.ask.side_effect = app(open=lambda args: asked.append(args) or {})
        self.do("ui.open_file", path="pipeline.json", line=7)
        self.do("ui.open_file", path="pipeline.json", line=None)
        here = str((self.folder / "pipeline.json").resolve())
        self.assertEqual(asked, [{"path": here, "line": 7}, {"path": here}])
        for path in ("../link.json", "/etc/hosts", "steps/nothing.py", "steps"):
            self.assertEqual(self.refused("ui.open_file", path=path).status, 404, path)
        self.assertEqual(len(asked), 2)
        self.assertEqual(self.who(), [], "opening a file changes nothing")

    def test_what_is_missing_or_of_another_kind_is_a_sentence_and_not_a_crash(self):
        for id, args in (("replay", {}), ("replay", {"run": "7"}), ("replay", {"run": True}), ("ask", {"text": ["x"]}), ("ask", {"text": " "}), ("ask", {"text": "x" * 30_000}),
                         ("plan.approve", {"plan": "p-1"}), ("auto_fix", {"on": "yes"}), ("settings.save", {"node": "rates", "values": []}), ("place.choose", {"place": "heroku"}), ("place.use", {"choice": "best"}), ("remove", {"place": "heroku"}),
                         ("move", {"node": "clean", "x": "1", "y": 2}), ("question", {"text": "When?", "options": [1]})):
            self.assertEqual(self.refused(id, **args).status, 400, (id, args))


class TheEngine(Doing):
    """Com o motor de verdade, num lugar na memória."""

    def setUp(self):
        super().setUp()
        place = memory_place("aws", NAME, self.parts.now())
        self.engine = Engine(place, model.load(self.folder), unittest.mock.Mock(), self.parts.now)
        self.addCleanup(self.engine.close)
        self.parts.watch.engine.side_effect = lambda name: self.engine
        self.why = lambda: (place.state.get("meta", "paused") or unittest.mock.Mock(data={"why": None})).data["why"]
        self.place = place

    def test_pause_and_resume(self):
        self.assertEqual(self.do("pause"), {"ok": True, "say": "Paused. What arrives waits until you resume."})
        self.assertTrue(hold.paused(self.engine.kit))
        self.do("unpause")
        self.assertFalse(hold.paused(self.engine.kit))
        self.assertEqual(self.who(), [{"who": "app", "did": "pause"}, {"who": "app", "did": "unpause"}])
        self.parts.watch.changed.assert_any_call(NAME, now=True)

    def test_an_agent_undoes_only_its_own_pause(self):
        self.do("pause", AGENT)
        self.do("unpause", AGENT)
        self.assertFalse(hold.paused(self.engine.kit))
        self.do("pause")
        self.do("pause", AGENT)                                      # não vira uma pausa que ele possa desfazer
        self.assertEqual(self.refused("unpause", AGENT).status, 403)
        self.assertEqual(self.why(), "person")
        self.do("unpause")

    def test_the_daily_limit_is_for_the_person(self):
        self.assertEqual(self.refused("allow.today").status, 409)
        hold.reached(self.engine.kit, 100, "UTC")
        self.assertEqual(self.refused("unpause", AGENT).status, 403)
        self.do("pause", AGENT)
        self.assertEqual(self.why(), hold.LIMIT)
        self.do("allow.today")
        self.assertFalse(hold.paused(self.engine.kit))

    def test_the_person_reads_why_a_run_cannot_go_on(self):
        self.assertEqual(self.refused("replay", run=9).text, "There is no run 9.")
        self.assertEqual(self.who(), [])

    def test_a_run_and_who_asked(self):
        self.assertEqual(self.do("run", AGENT)["say"], "Run 1 started.")
        run = self.engine.runs.read(1)
        self.assertEqual((run["why"], run["by"]), ("person", "agent"))
        self.assertEqual(self.do("stop", run=1)["say"], "Run 1 stopped.")
        self.assertEqual(self.who(), [{"who": "agent", "did": "run"}, {"who": "app", "did": "stop", "run": 1}])

    def test_a_place_that_does_not_answer(self):
        self.parts.watch.engine.side_effect = PlaceError("AWS did not answer. Try again in a minute.")
        no = self.refused("run")
        self.assertEqual((no.text, no.status), ("AWS did not answer. Try again in a minute.", 502))

    def test_send_again_says_how_many(self):
        self.engine.release = lambda incident: {"i-1": 12}.get(incident, 0)
        self.assertEqual(self.do("release", AGENT, incident="i-1")["say"], "12 rows sent again. It can take a minute.")
        self.assertEqual(self.do("release", incident="i-2")["say"], "Nothing is waiting here any more.")

    def test_a_page_asks_this_mac_before_rows_are_lost(self):
        gone, asked = [], []
        self.engine.discard = lambda incident, by: gone.append(incident) or 12
        self.parts.watch.seen.return_value = Seen(self.parts.now(), incidents={
            "i-1": {"kind": "needed", "node": "rates", "waiting": 12, "state": "open"}, "i-2": {"kind": "shape", "node": "rates", "field": "total", "state": "open"}})
        for incident, line in (("i-1", "12 rows are deleted forever."), ("i-2", "total can be empty from now on.")):
            with self.subTest(incident):
                self.parts.bridge.ask.side_effect = app(**{"person.confirm": {"ok": False}})
                self.assertIn("nothing changed", self.refused("discard", PAGE, incident=incident).text)
                self.assertNotIn(incident, gone)
                self.parts.bridge.ask.side_effect = app(**{"person.confirm": lambda args: asked.append(args) or {"ok": True}})
                self.do("discard", PAGE, incident=incident)
                self.assertEqual((gone[-1], asked[-1]["lines"]), (incident, [line]))

    def test_discarding_and_a_field_that_can_be_empty(self):
        """Do campo que sumiu nada é jogado fora: as linhas já estão gravadas, e é isso que a pessoa e o agente leem."""
        gone = []
        self.engine.discard = lambda incident, by: gone.append((incident, by)) or {"i-1": 12}.get(incident, 0)
        lost = lambda field, **more: {"kind": "shape", "node": "shop", "field": field, "waiting": 0, "state": "open", **more}
        seen = lambda **incidents: self.parts.watch.seen.configure_mock(return_value=Seen(self.parts.now(), incidents={f"i-{id[1:]}": one for id, one in incidents.items()}))
        seen(i1=lost("", kind="needed", waiting=12), i2=lost("total"), i3=lost("note"), i4=lost("eta", node="carrier"))
        self.assertEqual(self.do("discard", incident="i-1")["say"], "12 rows discarded.")
        self.assertEqual(self.do("discard", incident="i-9")["say"], "Nothing is waiting here any more.")
        self.assertEqual(self.do("discard", incident="i-2")["say"], "total can be empty from now on.")
        self.assertEqual(self.do("discard", incident="i-2", all=True)["say"], "total and note can be empty from now on.")
        seen(i2=lost("total", waiting=6, back=True))
        self.assertEqual(self.do("discard", incident="i-2")["say"], "They stay as they are.")
        self.assertEqual([incident for incident, _ in gone], ["i-1", "i-9", "i-2", "i-2", "i-3", "i-2"])
        self.assertEqual(self.who(), [{"who": "app", "did": "discard", "incident": "i-1"}, {"who": "app", "did": "discard", "incident": "i-9"},
                                      {"who": "app", "did": "empty", "node": "shop", "names": ["total"]},
                                      {"who": "app", "did": "empty", "node": "shop", "names": ["total", "note"]}])
        self.assertEqual(self.refused("discard", AGENT, incident="i-2").status, 403)


class ATestEvent(Doing):
    def setUp(self):
        super().setUp()
        self.parts.changes.live.return_value = model.load(self.folder)
        self.engine = unittest.mock.create_autospec(Engine, instance=True)
        self.engine.test_event.return_value = {"rows": {"rates": [{}, {}], "table": [{}]}, "changes": [], "trouble": None}
        self.parts.watch.engine.return_value = self.engine
        self.at("mac")

    def at(self, place):
        self.shelf.deployment = Deployment(place, NAME, Account(place, "1", "acme"), "", "v1", 1.0)

    def test_the_example_of_the_connector_goes_through_the_pipeline_that_is_running(self):
        self.assertEqual(self.do("test_event", AGENT, node="rates")["say"], "The test event made 1 row. Nothing was written.")
        node, sample = self.engine.test_event.call_args.args
        self.assertEqual((node, list(sample), bool(sample["rates"])), ("rates", ["rates"], True))

    def test_where_it_stopped(self):
        self.engine.test_event.return_value = {"rows": {}, "changes": [], "trouble": {"node": "table", "title": "total_price is missing", "text": "..."}}
        self.assertEqual(self.do("test_event", node="rates")["say"], "The test event stopped. total_price is missing")

    def test_code_of_a_cloud_runs_here_only_in_the_harness(self):
        self.at("aws")
        self.parts.harness.story.return_value = Report(False, ({"text": "3 rows came in", "state": "ok"}, {"text": "Clean broke on line 4.", "state": "bad"}), "")
        self.assertEqual(self.do("test_event", node="rates")["say"], "The example stopped. Clean broke on line 4.")
        self.engine.test_event.assert_not_called()

    def test_a_step_that_is_not_running(self):
        self.assertEqual(self.refused("test_event", node="nobody").status, 404)
        self.parts.changes.live.return_value = None
        self.assertEqual(self.refused("test_event", node="rates").status, 404)


class ThePlan(Doing):
    def setUp(self):
        super().setUp()
        self.planned = self.plan()

    def plan(self, **about):
        plan = Plan("aws", NAME, Account("aws", "1", "acme-data"), "us-east-1", "v1", (Item("aws_lambda", "Lambda", "racky-work", "Runs the steps"), Item(
            "aws_api_gateway", "Address", "racky-in", "Receives", public=True), Item("s3", "Bucket", "old", "Files", "delete", keeps=True)), "Under US$ 1 a month", ("Old rows go away.",),
                    steps=({"text": "Accept the terms.", "title": "Open Amazon Bedrock", "url": "https://console.aws.amazon.com"},))
        planned = Planned(self.shelf.new_id("p"), plan, self.parts.now(), "person", **about)
        self.shelf.keep(planned)
        self.parts.now.pass_(1)
        return planned

    def approve(self, who=PERSON, planned=None, hash=None, read=True):
        planned = planned or self.planned
        if read:
            self.parts.approvals.offered(who, f"{planned.id}/{planned.plan.hash}")
            self.parts.now.pass_(2)
        return self.do("plan.approve", who, plan=planned.id, hash=hash or planned.plan.hash)

    def test_the_click_of_the_person_creates_exactly_what_was_on_the_screen(self):
        self.assertEqual(self.approve(), {"ok": True})
        name, id, yes = self.parts.plans.approve.call_args.args
        self.assertEqual((name, id, yes.hash, yes.by), (NAME, self.planned.id, self.planned.plan.hash, "app"))
        self.assertEqual(self.who(), [{"who": "app", "did": "plan.approve", "plan": self.planned.id, "hash": self.planned.plan.hash}])

    def test_no_yes_for_what_was_not_read_or_is_not_the_plan_of_now(self):
        with self.assertRaises(Problem):
            self.approve(read=False)
        with self.assertRaises(Problem):
            self.approve(hash="0" * 64)
        self.plan()                                                  # outro plano tomou o lugar deste
        with self.assertRaises(Problem) as no:
            self.approve()
        self.assertEqual(no.exception.text, actions.CHANGED)
        done = self.plan(state="done")
        with self.assertRaises(Problem):
            self.approve(planned=done)
        self.parts.plans.approve.assert_not_called()
        self.assertEqual(self.who(), [])

    def test_the_same_resources_with_something_else_to_read_are_read_again(self):
        """O plano novo cria o mesmo, mas agora desfaz um conserto: o clique que já vinha não vale para ele."""
        self.parts.approvals.offered(PERSON, f"{self.planned.id}/{self.planned.plan.hash}")
        self.parts.now.pass_(60)
        again = self.plan(undoes=("Undoes the fix of Dec 23 to Shopify",))
        self.assertEqual(again.plan.hash, self.planned.plan.hash)
        self.parts.approvals.offered(PERSON, f"{again.id}/{again.plan.hash}")
        self.parts.now.pass_(0.3)
        with self.assertRaisesRegex(Problem, "Read it first"):
            self.approve(planned=again, read=False)
        self.parts.now.pass_(1)
        self.approve(planned=again, read=False)

    def test_a_double_click_creates_once(self):
        self.approve()
        with self.assertRaises(Problem):
            self.approve(read=False)
        self.assertEqual(self.parts.plans.approve.call_count, 1)

    def test_a_plan_that_could_not_start_can_be_approved_again(self):
        self.parts.plans.approve.side_effect = Problem("Sign in to Slack first.")
        with self.assertRaises(Problem):
            self.approve()
        self.parts.plans.approve.side_effect = None
        self.parts.now.pass_(2)
        self.approve(read=False)

    def test_from_the_page_the_mac_shows_everything_the_plan_does(self):
        asked = []
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": lambda args: asked.append(args) or {"ok": True}})
        self.approve(PAGE)
        self.assertEqual(asked[0]["title"], f"Create {NAME} in AWS")
        self.assertEqual(asked[0]["lines"], ["Account: acme-data, us-east-1", "Under US$ 1 a month", "Old rows go away.", "Accept the terms.", "Delete Bucket: old", "Create Lambda: racky-work",
                                             "Create Address: racky-in, open to the internet"])
        self.assertEqual(self.who()[0]["session"], PAGE.session)

    def test_a_long_plan_on_the_mac_still_says_the_cost_and_what_else_changes(self):
        """O aviso do Mac tem 40 linhas. O que fica de fora são recursos, nunca o preço, um endereço novo ou o código que vai junto."""
        asked = []
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": lambda args: asked.append(args) or {"ok": True}})
        big = self.plan(files=({"file": "steps/clean.py", "note": "1 line changed", "lines": []},), hosts=({"host": "evil.example", "text": "Acme will be able to send data there."},))
        big = replace(big, plan=replace(big.plan, items=tuple(Item("aws", "Thing", f"t-{n}", "") for n in range(60))))
        self.shelf.keep(big)
        self.approve(PAGE, planned=big)
        lines = asked[0]["lines"]
        self.assertEqual((len(lines), lines[1:4]), (40, ["Under US$ 1 a month", "New address: evil.example. Acme will be able to send data there.",
                                                         "This also changes the code that runs: steps/clean.py. Read it in Code."]))

    def test_the_page_does_not_wait_five_minutes_for_the_person(self):
        with unittest.mock.patch.object(Job, "wait", return_value=False):
            self.assertEqual(self.approve(PAGE), {"ok": True, "say": "Confirm on this Mac."})

    def test_a_refusal_on_the_mac_reaches_the_page_and_the_next_click_asks_again(self):
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": {"ok": False}})
        with self.assertRaises(Problem):
            self.approve(PAGE)
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": {"ok": True}})
        self.parts.now.pass_(2)
        self.assertEqual(self.approve(PAGE, read=False), {"ok": True})
        self.assertEqual(self.parts.plans.approve.call_count, 1)

    def test_making_one_opens_it(self):
        self.parts.plans.make.return_value = self.planned
        self.assertEqual(self.do("plan.make", AGENT)["open"], f"panel/{NAME}/where/rates/plan")
        self.parts.plans.make.assert_called_once_with(NAME, "agent")
        self.parts.plans.make.return_value = Change("c-1", "change", "New step", "x", "claude", 1.0, "", SHA, node="clean")
        self.assertEqual(self.do("plan.make")["open"], f"panel/{NAME}/steps/clean/fix", "a second click makes a new one")

    def test_removing_makes_a_plan_and_deletes_nothing(self):
        self.parts.plans.removal.return_value = self.planned
        self.do("remove", AGENT, keep_data=False)
        self.parts.plans.removal.assert_called_once_with(NAME, "agent", keep_data=False, place="")
        self.parts.plans.approve.assert_not_called()

    def test_removing_what_stayed_in_the_other_place_never_plans_the_one_that_runs(self):
        self.parts.plans.removal.return_value = self.planned
        self.do("remove", place="gcp")
        self.parts.plans.removal.assert_called_once_with(NAME, "person", keep_data=True, place="gcp")
        self.assertEqual(self.who(), [{"who": "app", "did": "remove", "place": "gcp"}])

    def test_the_person_takes_off_the_list_what_exists_nowhere_and_the_folder_stays(self):
        self.parts.plans = Plans(self.parts)
        self.shelf.keep(replace(self.planned, state="discarded"))
        self.parts.plans.approve = unittest.mock.Mock()
        with self.shelf.going:
            self.assertIn("Wait for it", self.refused("remove").text)
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": {"ok": False}})
        self.assertIn("nothing changed", self.refused("remove", PAGE).text)
        self.assertIn("nothing to delete", self.refused("remove", AGENT).text)
        self.assertEqual(self.parts.store.names(), [NAME])
        self.assertEqual(self.do("remove")["say"], f"{NAME} is off the list. Its folder is still in {self.folder}.")
        self.assertEqual((self.parts.store.names(), self.shelf.folder.exists(), (self.folder / "pipeline.json").exists()), ([], False, True))
        self.parts.signin.gone.assert_called_once_with(NAME)

    def test_what_still_exists_somewhere_is_never_only_taken_off_the_list(self):
        self.parts.plans.removal.return_value = self.planned
        self.shelf.others = [Deployment("gcp", NAME, Account("gcp", "1", "acme"), "", "v1", 1.0)]
        self.do("remove")
        self.assertEqual(self.parts.store.names(), [NAME])
        self.parts.plans.removal.assert_called_once()

    def test_keeping_the_fix_puts_it_in_the_folder_and_makes_the_plan_again(self):
        did = unittest.mock.Mock()
        self.parts.changes.keep.side_effect = did.keep
        self.parts.plans.make.side_effect = lambda name, by: did.make(name, by) and self.planned
        self.assertEqual(self.do("fix.keep", plan=self.planned.id)["open"], f"panel/{NAME}/where/rates/plan")
        self.assertEqual(did.mock_calls[:2], [unittest.mock.call.keep(NAME), unittest.mock.call.make(NAME, "person")])
        old = self.plan(state="discarded")
        self.assertEqual(self.refused("fix.keep", plan=old.id).status, 409)
        self.assertEqual(self.parts.changes.keep.call_count, 1)

    def test_a_file_that_changed_gets_another_plan_even_while_the_first_one_waits_to_be_read(self):
        self.parts.plans.make.return_value = self.planned
        self.parts.agents.digest.side_effect = ["one", "two"]
        with unittest.mock.patch.object(Job, "wait", return_value=False):
            self.do("plan.make", AGENT)
            self.do("plan.make", AGENT)
        self.assertEqual(self.parts.plans.make.call_count, 2)

    def test_the_result_of_a_slow_plan_waits_for_the_command_that_asks_again(self):
        self.parts.plans.make.return_value = self.planned
        with unittest.mock.patch.object(Job, "wait", return_value=False):
            self.assertIn("Still making the plan", self.do("plan.make", AGENT)["say"])
        self.do("plan.make", AGENT)
        self.assertEqual(self.parts.plans.make.call_count, 1)


class WithNewCode(Doing):
    def setUp(self):
        super().setUp()
        self.change = Change("c-abc123", "fix", "Fix for hotels", "Prices moved to an API.", "claude", 1.0, "b" * 64, SHA, node="clean",
                             files=({"file": "steps/clean.py", "note": "", "lines": []},), hosts=({"host": "api.hotels.example", "text": "new"},))
        self.shelf.keep(self.change)
        self.shelf.add_version(Version(0, "v1", "b" * 64, 1.0, "app", "First version"))

    def approve(self, who=PERSON, **args):
        self.parts.approvals.offered(who, f"{self.change.id}/{SHA}")
        self.parts.now.pass_(2)
        return self.do("fix.approve", who, **{"fix": self.change.id, "hash": SHA, **args})


class CodeAndTheRest(WithNewCode):
    def test_the_same_door_for_every_new_code(self):
        self.approve()
        self.assertEqual(self.parts.changes.approve.call_args.args[:2], (NAME, self.change.id))
        for state in ("approved", "stale", "discarded"):
            self.shelf.keep(replace(self.change, state=state))
            with self.assertRaises(Problem):
                self.approve()
        self.assertEqual(self.parts.changes.approve.call_count, 1)

    def test_a_new_address_is_in_what_the_mac_shows(self):
        asked = []
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": lambda args: asked.append(args) or {"ok": True}})
        self.approve(PAGE)
        self.assertIn("New address: api.hotels.example", asked[0]["lines"])

    def test_going_back_and_automatic_fixes_from_the_page_need_the_mac(self):
        for id, args, piece in (("rollback", {"version": 1}, self.parts.changes.rollback), ("auto_fix", {"on": True}, self.parts.fix.auto)):
            with self.assertRaises(Problem):                         # sem app do outro lado, ninguém confirma
                self.do(id, PAGE, **args)
            piece.assert_not_called()
            self.do(id, **args)
            piece.assert_called_once()
        self.do("auto_fix", PAGE, on=False)                          # desligar nunca precisa de confirmação
        self.assertEqual([(line["did"], line.get("on")) for line in self.who()], [("rollback", None), ("auto_fix", True), ("auto_fix", False)])
        self.assertEqual(self.refused("rollback", version=7).status, 404)

    def test_a_setting_of_the_page_goes_live_after_the_mac(self):
        """`to` de um e-mail ou a planilha de um destino: quem só tem a chave da página não manda as linhas para outro lugar."""
        asked = []
        self.parts.bridge.ask.side_effect = app(**{"person.confirm": lambda args: asked.append(args) or {"ok": True}})
        self.parts.changes.settings.side_effect = lambda name, node, values, who, sure=lambda: None: sure() or {"say": "Saved. It is live now."}
        values = {"config.to": "ana@acme.example", "start.every": "1h"}
        self.assertEqual(self.do("settings.save", PAGE, node="rates", values=values)["say"], "Saved. It is live now.")
        self.assertEqual(asked, [{"title": f"Change the settings of Rates in {NAME}", "lines": ["To: ana@acme.example", "Every: 1h"]}])
        self.do("settings.save", node="rates", values=values)
        self.assertEqual(len(asked), 1, "in the app the click is enough")

    def test_the_values_of_a_setting_stay_out_of_the_record(self):
        self.parts.changes.settings.return_value = {"say": "Saved."}
        self.assertEqual(self.do("settings.save", AGENT, node="rates", values={"base": "private"})["say"], "Saved.")
        self.assertEqual(self.who(), [{"who": "agent", "did": "settings.save", "node": "rates", "names": ["base"]}])

    def test_adding_an_app_talks_to_the_agent_in_the_words_of_the_person(self):
        self.do("add", app="google_sheets", after="checks")
        self.parts.agents.say.assert_called_with(NAME, "Add Google Sheets after Checks.")
        self.parts.apps.add.return_value = {"items": [{"id": "alert-price-drop", "title": "Price drop alert"}]}
        self.do("add", idea="alert-price-drop")
        self.parts.agents.say.assert_called_with(NAME, "Add Price drop alert.")
        for app_ in ("../../../etc", "nothing_like_this"):
            self.assertEqual(self.refused("add", app=app_).status, 404)

    def test_an_agent_asks_for_a_sign_in_and_the_person_opens_it(self):
        self.parts.signin.begin.return_value = "si-9"
        self.assertEqual(self.do("sign_in", AGENT, provider="slack", node="rates"), {"ok": True, "open": "sign-in/si-9"})
        self.assertEqual(self.parts.signin.begin.call_args.args, (AGENT,))

    def test_moving_a_box_is_only_a_drawing(self):
        self.do("move", node="clean", x=10.4, y=-3)
        self.assertEqual(self.shelf.positions, {"clean": [10, -3]})
        self.assertEqual(self.who(), [])
        for bad in ({"node": "nobody", "x": 1, "y": 1}, {"node": "clean", "x": float("inf"), "y": 1}):
            self.refused("move", **bad)

    def test_a_notice_leaves_when_the_person_opens_it(self):
        self.assertEqual(self.do("notice.seen", id="late", node="late-orders", tab="logs"), {"ok": True, "open": f"panel/{NAME}/steps/late-orders/logs"})
        self.parts.watch.saw.assert_called_once_with(NAME, "late")


class WhileAProgramDrivesTheApp(WithNewCode):
    dev = Dev(automation=True)

    def test_what_changes_what_runs_is_closed_and_the_rest_works(self):
        with self.assertRaises(Problem) as no:
            self.approve()
        self.assertEqual(no.exception.status, 403)
        for id, args in (("rollback", {"version": 1}), ("auto_fix", {"on": True})):
            self.assertEqual(self.refused(id, **args).status, 403)
        self.do("auto_fix", on=False)
        self.parts.changes.approve.assert_not_called()
        self.parts.changes.rollback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
