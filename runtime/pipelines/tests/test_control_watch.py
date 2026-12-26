"""A vigia: o que ela lê e quando, o que a tela mostra quando um lugar cala, e o que cada mudança causa."""

import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from racky import model
from racky.control import look, watch as watch_module
from racky.control.look import NO_ANSWER, SIGN_IN
from racky.control.parts import Dev, Missing
from racky.control.server import Problem
from racky.control.store import Version
from racky.control.views import shapes
from racky.control.watch import AT_ONCE, OPEN, SHUT, Watch
from racky.places.base import Account, Deployment, SignInNeeded
from racky.ports import PlaceError, Unavailable, newest_first_key
from tests.helpers_control import app, house, pipeline
from tests.memory_place import memory_place
from tests.test_engine_world import ORDERS, World, box, source, step
from tests.test_mac_sandbox import until

NAME = "daily-orders"
ACCOUNT = Account("aws", "123456789012", "acme", "ana@acme.example", choice="acme")


class Cloud:
    """Uma nuvem de mentira: um lugar na memória, e o defeito que o teste quiser em `connect`."""

    place = "aws"

    def __init__(self, clock):
        self.there, self.trouble, self.connected = memory_place(), None, 0
        self.there.state._clock = self.there.queue._clock = self.there.files._clock = clock

    def connect(self, deployment):
        self.connected += 1
        if self.trouble:
            raise self.trouble
        return self.there

    def event(self, id, at, text="Order of R$ 249.90", state="ok", events=1, **more):
        self.there.state.put("feed", newest_first_key(at, id), {"source": "rates", "type": "order", "text": text, "at": at, "state": state, "rows": 1, **more})
        if events:
            self.there.state.add("count", "day:2026-12-24", {"events": events})
        self.moved()

    def moved(self):
        self.there.state.add("meta", "now", {"n": 1})

    @property
    def asked(self):
        return sum(many for name, many in self.there.faults.names.items() if name != "state.put")


class WatchCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(unittest.mock.patch.object(watch_module._Eye, "start", lambda eye: eye.ask()))   # quem olha é o teste, na hora que quer
        self.parts = house(self, watch=Watch)
        self.watch, self.shelf = self.parts.watch, None
        self.addCleanup(lambda: self.parts.watch.close())
        pipeline(self.parts)
        self.shelf = self.parts.store.of(NAME)
        self.shown = []
        self.parts.screens = self.shown.append

    def cloud(self, state="ready"):
        self.shelf.deployment = Deployment("aws", NAME, ACCOUNT, "us-east-1", "abc", self.parts.now(), state=state)
        self.aws = Cloud(self.parts.now)
        self.watch.places = {**self.watch.places, "aws": self.aws}
        self.watch.started(NAME)
        return self.watch._eyes[NAME]

    def again(self):
        """O Racky fecha e abre."""
        self.watch.close()
        self.watch = self.parts.watch = Watch(self.parts)
        self.watch.places = {**self.watch.places, "aws": self.aws}
        self.watch.started(NAME)
        return self.watch._eyes[NAME]


class Reading(WatchCase):
    def test_only_one_document_is_read_while_nothing_moves(self):
        eye = self.cloud()
        self.aws.event("a", self.parts.now())
        eye.look()
        self.assertGreater(self.aws.asked, 10)
        self.aws.there.faults.names.clear()
        self.parts.now.pass_(2)
        eye.look()
        self.assertEqual(dict(self.aws.there.faults.names), {"state.get": 1})
        self.assertEqual(self.watch.seen(NAME).at, self.parts.now())

    def test_everything_a_screen_needs_is_there(self):
        eye, state, now = self.cloud(), self.aws.there.state, self.parts.now()
        for part, key, data in (
                ("meta", "code", {"sha256": "s1", "version": "v1"}), ("meta", "auto_fix", {"on": True}), ("node", "rates", {"state": "ok", "rows": 3}),
                ("sign-in", "shop", {"node": "rates"}),
                ("run", "9999999999997-2", {"id": 2}), ("run", "9999999999998-1", {"id": 1}), ("incident", "open", {"state": "open", "last": 1.0}),
                ("incident", "old", {"state": "closed", "last": now - 8 * 86400}), ("incident", "new", {"state": "closed", "last": now - 60}),
                ("fix", "open", {"state": "ready"}), ("notice", newest_first_key(now, "n"), {"text": "3 orders are late"}),
                ("count", "dest:table", {"rows": 7})):
            state.put(part, key, data)
        state.add("count", "total", {"events": 9})
        self.aws.there.queue.send([{"t": "event"}])
        eye.look()
        seen = self.watch.seen(NAME)
        self.assertEqual((seen.code["version"], seen.paused, seen.auto_fix["on"], seen.nodes["rates"]["rows"]), ("v1", None, True, 3))
        self.assertEqual(([run["id"] for run in seen.runs], list(seen.sign_ins), set(seen.incidents), list(seen.fixes)),
                         ([2, 1], ["shop"], {"open", "new"}, ["open"]))
        self.assertEqual((seen.notices[0]["text"], seen.into, seen.total["events"], seen.waiting), ("3 orders are late", {"table": {"rows": 7}}, 9, 1))

    def test_what_waits_for_a_box_that_left_is_nobody_to_solve(self):
        """Tirado o app do pipeline, o aviso dele não tem mais caixa para abrir. O que é do pipeline inteiro continua."""
        self.parts.changes.live.return_value = model.load(Path(self.shelf.link.folder))
        eye = self.cloud()
        for id, node in (("mine", "rates"), ("gone", "shop"), ("all", "")):
            self.aws.there.state.put("incident", id, {"state": "open", "last": 1.0, "node": node})
        eye.look()
        self.assertEqual(set(self.watch.seen(NAME).open), {"mine", "all"})

    def test_the_strip_reads_only_what_is_new_and_still_finds_one_that_came_late(self):
        eye, now = self.cloud(), self.parts.now()
        for n in range(60):
            self.aws.event(f"e{n}", now - 4000 + n * 60)
        eye.look()
        self.assertEqual(len(self.watch.seen(NAME).feed), 50)
        read, state = [], self.aws.there.state
        listed = state.list
        state.list = lambda part, **how: (found := listed(part, **how), read.append((part, len(found))))[0]
        self.aws.event("slow", now - 470, "Slow one")            # chegou antes do mais novo e só acabou agora
        eye.look()
        self.assertLess(dict(read)["feed"], 5)
        self.assertIn("Slow one", [one["text"] for one in self.watch.seen(NAME).feed])
        self.assertEqual(sorted((one["key"] for one in self.watch.seen(NAME).feed)), [one["key"] for one in self.watch.seen(NAME).feed])

    def test_an_event_that_was_held_and_passed_changes_in_the_strip(self):
        eye, now = self.cloud(), self.parts.now()
        self.aws.there.state.put("incident", "i", {"state": "open", "waiting": 1, "last": now})
        self.aws.event("bad", now - 3000, state="held")
        self.aws.event("good", now)
        eye.look()
        self.aws.there.state.put("incident", "i", {"state": "closed", "waiting": 0, "last": now})
        self.aws.event("bad", now - 3000, state="ok", events=0)
        eye.look()
        self.assertEqual([one["state"] for one in self.watch.seen(NAME).feed], ["ok", "ok"])

    def test_the_cloud_hears_once_a_minute_that_the_app_is_open(self):
        eye, state = self.cloud(), self.aws.there.state
        times = []
        for _ in range(61):
            eye.look()
            times.append(state.dump("meta")["app"]["at"])
            self.parts.now.pass_(2)
        self.assertEqual(len(set(times)), 3)

    def test_how_often(self):
        eye = self.cloud()
        eye.look()
        self.assertEqual(eye.rest(), SHUT)
        self.watch.watching(frozenset({NAME}))
        self.assertEqual(eye.rest(), OPEN)
        self.watch.watching(frozenset({"another-one"}))
        self.assertEqual(eye.rest(), SHUT)

    def test_a_new_day_starts_its_own_count(self):
        eye = self.cloud()
        self.aws.event("a", self.parts.now())
        eye.look()
        self.assertEqual(self.watch.seen(NAME).today, {"events": 1})
        self.parts.now.pass_(14 * 3600)                          # 01:00 do dia 25 em São Paulo, e nada mais aconteceu
        eye.look()
        self.assertEqual(self.watch.seen(NAME).today, {})


class Silent(WatchCase):
    def test_an_expired_sign_in_keeps_the_last_picture_and_is_not_insisted_on(self):
        eye = self.cloud()
        self.aws.event("a", self.parts.now())
        self.watch.watching(frozenset({NAME}))
        eye.look()
        at = self.parts.now()
        self.parts.now.pass_(600)
        with unittest.mock.patch.object(self.aws.there.state, "get", side_effect=SignInNeeded("Sign in to AWS.", ["aws", "login"])):
            eye.look()
        seen = self.watch.seen(NAME)
        self.assertEqual((seen.problem, seen.at, len(seen.feed), eye.rest()), (SIGN_IN, at, 1, SHUT))
        eye._news.clear()
        self.watch.changed()                                     # a pessoa entrou de novo: `connections.fresh` avisa sem dizer nome
        self.assertTrue(eye._news.is_set())
        eye.look()
        self.assertEqual((self.watch.seen(NAME).problem, self.watch.seen(NAME).at), ("", self.parts.now()))

    def test_a_place_that_does_not_answer_is_said_only_after_a_minute(self):
        eye = self.cloud()
        eye.look()
        at = self.parts.now()
        self.aws.there.faults.plan = lambda call, name, write: "fail"
        self.aws.trouble = Unavailable("no network")
        found = []
        for _ in range(4):
            self.parts.now.pass_(25)
            eye.look()
            found.append(self.watch.seen(NAME).problem)
        self.assertEqual((found, self.watch.seen(NAME).at), (["", "", "", NO_ANSWER], at))
        self.aws.there.faults.restart()
        self.aws.trouble = None
        eye.look()
        self.assertEqual(self.watch.seen(NAME).problem, "")

    def test_the_last_picture_is_there_when_racky_opens_with_an_expired_sign_in(self):
        eye = self.cloud()
        self.aws.event("a", self.parts.now())
        eye.look()
        at = self.parts.now()
        self.parts.now.pass_(12 * 3600)
        self.aws.trouble = SignInNeeded("Sign in to AWS.", ["aws", "login"])
        eye = self.again()
        eye.look()
        seen = self.watch.seen(NAME)
        self.assertEqual((seen.problem, seen.at, seen.feed[0]["text"]), (SIGN_IN, at, "Order of R$ 249.90"))

    def test_one_dead_place_holds_nobody(self):
        self.cloud()
        go = threading.Event()
        self.addCleanup(go.set)
        self.aws.connect = lambda deployment: go.wait(20)
        slow = threading.Thread(target=self.watch._eyes[NAME].look, daemon=True)
        slow.start()
        began = time.monotonic()
        pipeline(self.parts, "other-one")
        self.parts.store.of("other-one").deployment = Deployment("gcp", "other-one", ACCOUNT, "", "v", 1.0)
        gcp = Cloud(self.parts.now)
        self.watch.places = {**self.watch.places, "gcp": gcp}
        self.watch.started("other-one")
        self.watch._eyes["other-one"].look()
        self.assertIsNotNone(self.watch.seen("other-one"))
        self.assertEqual([one.name for one in self.watch.looks()], [NAME, "other-one"])
        self.watch.saw(NAME, "x")
        self.watch.changed(NAME, now=True)
        self.watch.watching(frozenset({NAME}))
        self.assertLess(time.monotonic() - began, 2)

    def test_what_is_being_deleted_is_not_opened_again(self):
        eye = self.cloud(state="removing")
        eye.look()
        self.assertEqual(self.aws.connected, 0)


class Causes(WatchCase):
    def pulses(self):
        listener = self.parts.hub.listen([f"pulse/{NAME}"])
        self.addCleanup(self.parts.hub.leave, listener)
        return lambda: [listener._pulses.popleft()["pulse"] for _ in range(len(listener._pulses))]

    def test_a_new_event_is_a_pulse_and_the_past_is_not(self):
        eye, came = self.cloud(), self.pulses()
        self.aws.event("old", self.parts.now() - 5)
        eye.look()
        self.assertEqual(came(), [])
        self.aws.event("new", self.parts.now(), "Order of R$ 10.00")
        self.aws.event("try", self.parts.now(), "A test", events=0, test=True)
        eye.look()
        found = came()
        self.assertEqual([one["text"] for one in found], ["Order of R$ 10.00"])
        self.assertEqual(shapes.wrong("pulse", found[0]), [])
        self.assertEqual([found[0][name] for name in ("at", "count", "tone", "source")], ["11:00:00", "2 events today", "good", "rates"])

    def test_what_came_while_racky_was_closed_is_not_a_pulse(self):
        eye, came = self.cloud(), self.pulses()
        self.aws.event("old", self.parts.now())
        eye.look()
        eye = self.again()
        self.assertEqual(len(self.watch.seen(NAME).feed), 1)     # a foto guardada
        self.aws.event("meanwhile", self.parts.now())
        eye.look()
        self.assertEqual((came(), len(self.watch.seen(NAME).feed)), ([], 2))

    def test_six_a_second_and_the_rest_only_counts(self):
        eye, came = self.cloud(), self.pulses()
        eye.look()
        for n in range(20):
            self.aws.event(f"e{n:02}", self.parts.now() + n / 1000, f"Order {n}")
        eye.look()
        self.assertEqual([(one["text"], one["count"]) for one in came()], [(f"Order {n}", f"{n + 1} events today") for n in range(14, 20)])
        self.aws.event("more", self.parts.now() + 0.1)
        eye.look()
        self.assertEqual(came(), [])
        self.parts.now.pass_(1.1)
        self.aws.event("later", self.parts.now())
        eye.look()
        self.assertEqual([one["count"] for one in came()], ["22 events today"])

    def test_the_night_does_not_run_through_the_drawing_when_the_mac_wakes(self):
        eye, came = self.cloud(), self.pulses()
        eye.look()
        self.parts.now.pass_(8 * 3600)
        self.aws.event("night", self.parts.now() - 3600)
        eye.look()
        self.assertEqual((came(), len(self.watch.seen(NAME).feed)), ([], 1))

    def alert(self, id, text):
        self.aws.there.state.put("notice", newest_first_key(self.parts.now(), id), {"text": text, "at": self.parts.now()})
        self.aws.moved()

    def told(self):
        return [call.args[1]["text"] for call in self.parts.bridge.ask.call_args_list if call.args[0] == "notify"]

    def opens(self):
        return [call.args[1]["open"] for call in self.parts.bridge.ask.call_args_list if call.args[0] == "notify"]

    def test_each_alert_reaches_the_mac_once_and_waits_until_it_is_opened(self):
        eye = self.cloud()
        self.parts.bridge.on = True
        self.parts.bridge.ask.side_effect = app(notify=None)
        self.alert("before", "Before this Mac")
        eye.look()
        self.assertEqual(self.told(), [])                        # a primeira leitura de todas é passado
        self.alert("late", "3 orders are late")
        for _ in range(3):
            eye.look()
        eye = self.again()
        eye.look()
        self.assertEqual(self.told(), ["3 orders are late"])
        self.assertEqual({one["text"] for one in self.watch.seen(NAME).notices}, {"3 orders are late", "Before this Mac"})
        for one in self.watch.seen(NAME).notices:
            self.watch.saw(NAME, one["key"])
        self.assertEqual(self.watch.seen(NAME).notices, ())
        eye = self.again()
        eye.look()
        self.assertEqual(self.watch.seen(NAME).notices, ())

    def test_an_alert_waits_for_the_app_and_many_become_one(self):
        eye = self.cloud()
        eye.look()
        self.alert("a", "One is late")
        eye.look()
        self.parts.bridge.on = True
        self.parts.bridge.ask.side_effect = app(notify=None)
        eye.look()
        self.assertEqual(self.told(), ["One is late"])
        for n in range(AT_ONCE + 1):
            self.alert(f"b{n}", f"Late {n}")
            self.parts.now.pass_(1)
        eye.look()
        self.assertEqual(self.told()[1:], [f"{AT_ONCE + 1} new alerts. The last one: Late {AT_ONCE}"])
        self.assertEqual(self.opens(), [f"panel/{NAME}/steps/rates/data"] * 2)

    def test_the_person_is_called_once_for_what_only_they_can_solve(self):
        eye = self.cloud()
        self.parts.bridge.on = True
        self.parts.bridge.ask.side_effect = app(notify=None)
        self.parts.changes.live.return_value = look.folder(Path(self.shelf.link.folder), NAME)[0]
        gone = (Missing("shop-prod", "exchange_rates", "Rates", ("rates",), "again", "Rates needs you"),)

        def after(seconds, missing):
            self.parts.signin.missing.return_value = missing
            self.parts.now.pass_(seconds)
            eye.look()
            return self.told()
        says = "Rates needs you. It goes on from where it stopped as soon as you sign in."
        self.assertEqual((after(0, gone), after(30, gone), after(60, gone)), ([], [], [says]))
        eye = self.again()                                                                              # o Racky fechou e abriu
        self.assertEqual((after(60, gone), after(3600, gone)), ([says], [says]))
        self.assertEqual(self.opens(), [f"panel/{NAME}/steps/rates/arrives"])
        self.assertEqual((after(20, ()), after(20, gone), after(70, gone)), ([says], [says], [says, says]))      # resolveu, e parou outra vez

    def test_what_solves_itself_calls_nobody(self):
        eye = self.cloud()
        self.parts.bridge.on = True
        self.parts.bridge.ask.side_effect = app(notify=None)
        self.parts.changes.live.return_value = look.folder(Path(self.shelf.link.folder), NAME)[0]
        for missing in ((Missing("a", "x", "Rates", ("rates",), "again", "Rates needs you"),), (), ()):
            self.parts.signin.missing.return_value = missing
            self.parts.now.pass_(40)
            eye.look()
        self.assertEqual(self.told(), [])

    def test_code_from_elsewhere_is_brought_home_and_ours_is_not(self):
        eye, state = self.cloud(), self.aws.there.state
        self.shelf.add_version(Version(0, "ours", "ours-sha", 1.0, "app", "First"))
        state.put("meta", "code", {"version": "ours", "sha256": "ours-sha"})
        eye.look()
        self.parts.changes.absorb.assert_not_called()
        state.put("meta", "code", {"version": "fixed", "sha256": "fixed-sha", "by": "auto"})
        self.aws.moved()
        self.parts.changes.absorb.side_effect = PlaceError("the file is not there yet")
        eye.look()
        eye.look()
        self.parts.changes.absorb.assert_called_once_with(NAME, {"version": "fixed", "sha256": "fixed-sha", "by": "auto"})
        self.parts.now.pass_(61)
        eye.look()
        self.assertEqual(self.parts.changes.absorb.call_count, 2)

    def test_the_fixer_hears_every_change_and_only_changes(self):
        eye = self.cloud()
        eye.look()
        eye.look()
        self.assertEqual(self.parts.fix.notice.call_count, 1)
        self.parts.fix.notice.side_effect = RuntimeError("a bug of someone else")
        self.aws.event("a", self.parts.now())
        with self.assertLogs("racky.control", "ERROR"):
            eye.look()
        self.assertEqual(self.parts.fix.notice.call_args.args, (NAME, self.watch.seen(NAME)))

    def test_what_still_reaches_the_old_address_is_asked_for_once_a_minute(self):
        eye, late = self.cloud(), self.parts.plans.late
        eye.look()
        self.assertEqual(late.call_count, 0, "it never moved")
        self.shelf.others = [Deployment("gcp", NAME, Account("gcp", "acme-1", "Acme"), "us-central1", "abc", self.parts.now(), state="ready")]
        eye.look(), eye.look()
        self.assertEqual(late.call_args_list, [unittest.mock.call(NAME)])
        self.parts.now.pass_(watch_module.AGAIN)
        late.side_effect = SignInNeeded("Sign in to Google Cloud again.", ["gcloud"])
        eye.look()
        self.parts.now.pass_(watch_module.AGAIN)
        eye.look()
        self.assertEqual(late.call_count, 2, "each try runs the tool of that cloud")
        self.parts.now.pass_(watch_module.AGAIN * 10)
        eye.look()
        self.assertEqual(late.call_count, 3)

    def test_the_first_real_data_is_told_once(self):
        eye = self.cloud()
        self.parts.changes.live.return_value = look.folder(Path(self.shelf.link.folder), NAME)[0]
        self.parts.agents.proved.side_effect = lambda name, node, stage: self.shelf.log("stage", stage=stage, node=node, print="", text="", by="")
        self.aws.there.state.put("node", "rates", {"state": "ok", "rows": 2, "real": 5.0})
        self.aws.there.state.put("node", "clean", {"state": "waiting"})
        eye.look()
        eye = self.again()
        self.aws.moved()
        eye.look()
        self.parts.agents.proved.assert_called_once_with(NAME, "rates", "ready")
        self.parts.agents.tell.assert_called_once_with(NAME, "The first real data went through rates.")

    def test_only_what_changed_repaints(self):
        eye = self.cloud()
        eye.look()
        self.shown.clear()
        self.parts.now.pass_(2)
        eye.look()
        self.assertEqual(self.shown, [])
        self.aws.event("a", self.parts.now())
        eye.look()
        self.assertEqual(self.shown, [NAME])


class Rows(WatchCase):
    """As primeiras linhas de cada parte e o que espera, de um lugar em que o motor de verdade trabalhou."""

    def world(self, nodes, **about):
        world = World(self, nodes, **about)
        self.parts.now.at = world.clock.at
        self.parts.watch._parts.now = world.clock
        eye = self.cloud()
        self.aws.there = world.place
        return world, eye

    def peeks(self):
        return {id: [{**row} for row in one["rows"]] for id, one in self.watch.seen(NAME).peeks.items()}

    def test_the_boxes_of_a_run_show_the_first_rows_only_with_a_screen_open(self):
        nodes = [source("sheet", start={}), step("price", "sheet"), box("plans", "price", key=["email"])]
        silver = {"steps.py": "def price(row, ctx):\n    return {**row, 'plan': 'silver'}\n"}
        world, eye = self.world(nodes, files=silver, mode="runs", schedule={"every": "24h"})
        world.fill([{"email": f"p{number}@x.com", "plan": "gold"} for number in range(5)])
        world.engine.start_run("manual", "person")
        world.settle(300)
        eye.look()
        self.assertEqual(self.peeks(), {})
        self.watch.watching(frozenset({NAME}))
        eye.look()                                               # nada mudou lá: só a tela abriu
        came = [{"email": f"p{number}@x.com", "plan": "gold"} for number in range(3)]
        self.assertEqual((self.peeks()["sheet"], self.peeks()["price"]), (came, [{**row, "plan": "silver"} for row in came]))
        self.assertEqual(set(self.watch.seen(NAME).peeks["sheet"]["request"]), {"method", "address", "status"})
        read = []
        kept = world.place.files.get
        self.enterContext(unittest.mock.patch.object(world.place.files, "get", lambda key: (read.append(key), kept(key))[1]))
        eye.look()
        self.assertEqual(read, [])
        world.fill([{"email": "new@x.com", "plan": "gold"}])
        world.engine.start_run("manual", "person")
        world.settle(300)
        eye.look()
        self.assertEqual(self.peeks()["price"], [{"email": "new@x.com", "plan": "silver"}])

    def test_the_box_of_a_live_source_shows_its_last_event_without_its_password(self):
        world, eye = self.world(ORDERS)
        self.watch.watching(frozenset({NAME}))
        for number in (1, 2):
            world.send("shop", {"id": number, "status": "paid", "api_token": "s3cret", "more": {"a": 1}}, type="orders/create")
            world.minutes()
        eye.look()
        self.assertEqual(self.peeks(), {"shop": [{"id": 2, "status": "paid", "api_token": "(hidden)"}]})
        self.assertEqual(self.watch.seen(NAME).peeks["shop"]["request"]["status"], 200)

    def test_a_file_that_is_gone_or_crooked_costs_only_its_box(self):
        world, eye = self.world(ORDERS)
        self.watch.watching(frozenset({NAME}))
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.minutes()
        with unittest.mock.patch.object(world.place.files, "get", lambda key: b"{not json"):
            eye.look()
        self.assertEqual((self.peeks(), self.watch.seen(NAME).problem, len(self.watch.seen(NAME).feed)), ({}, "", 1))

    def test_what_arrives_while_paused_is_counted_and_a_question_is_not_an_event(self):
        world, eye = self.world([source("shop"), source("sheet", start={"every": "5m"}), box("orders", "shop", "sheet", key=["order_id"])])
        world.minutes()
        world.engine.pause(True)
        for number in range(3):
            world.send("shop", {"id": number, "status": "paid"}, type="orders/create")
        world.minutes(12)
        eye.look()
        self.assertEqual((self.watch.seen(NAME).paused["why"], self.watch.seen(NAME).waiting), ("person", 3))


class Doing(WatchCase):
    def test_a_missing_sign_in_comes_with_its_button(self):
        self.cloud()
        self.aws.trouble = SignInNeeded("Sign in to AWS.", ["aws", "login"])
        with self.assertRaises(Problem) as no:
            self.watch.place(NAME)
        button = no.exception.action
        self.assertEqual((button["id"], button["args"], shapes.either(shapes.action)(button, "")), ("sign_in", {"provider": "aws"}, []))

    def test_nothing_running_is_a_sentence(self):
        for ask in (self.watch.place, self.watch.engine):
            with self.assertRaisesRegex(Problem, "is not running yet. Make a plan first."):
                ask(NAME)

    def test_the_engine_of_a_cloud_writes_there_and_never_runs_its_code(self):
        self.cloud()
        self.parts.changes.live.return_value = look.folder(Path(self.shelf.link.folder), NAME)[0]
        engine = self.watch.engine(NAME)
        self.assertIs(self.watch.engine(NAME), engine)
        engine.pause(True)
        self.assertEqual(self.aws.there.state.dump("meta")["paused"]["why"], "person")
        with self.assertRaisesRegex(PlaceError, "only runs in its own cloud"):
            engine.hands._code.run({"do": "fetch"})
        self.shelf.deployment = Deployment("aws", NAME, ACCOUNT, "us-east-1", "new", self.parts.now() + 1)
        self.assertIsNot(self.watch.engine(NAME), engine)

    def test_in_development_no_cloud_program_of_this_mac_is_ever_found(self):
        watch = Watch(house(self, dev=Dev(control=True)))
        for place in ("aws", "gcp", "azure"):
            with self.subTest(place), self.assertRaisesRegex(PlaceError, "not installed"):
                watch.places[place].accounts()

    def test_a_record_that_cannot_be_read_does_not_take_the_others_away(self):
        pipeline(self.parts, "other-one")
        for file in ("deployment.json", "deployment.copy.json"):
            (self.shelf.folder / file).write_text("{")
        found = {one.name: one for one in self.watch.looks()}
        self.assertEqual(set(found), {NAME, "other-one"})
        self.assertIn("It may still be running", found[NAME].problems[0].message)


class Threads(unittest.TestCase):
    """Com as threads de verdade."""

    def test_a_screen_that_opens_is_read_now_and_a_closed_house_does_nothing(self):
        parts = house(self, watch=Watch)
        pipeline(parts)
        self.addCleanup(parts.watch.close)
        parts.watch.open()
        self.assertTrue(until(lambda: not any(thread.name == "racky-wake" for thread in threading.enumerate())))
        self.assertFalse([thread.name for thread in threading.enumerate() if thread.name.startswith("racky-watch")])   # nada ligado: nem uma thread
        aws = Cloud(parts.now)
        parts.watch.places = {**parts.watch.places, "aws": aws}
        parts.store.of(NAME).deployment = Deployment("aws", NAME, ACCOUNT, "", "v", 1.0)
        parts.watch.started(NAME)
        self.assertTrue(until(lambda: parts.watch.seen(NAME) is not None, 5))
        time.sleep(0.3)
        before = aws.asked
        time.sleep(0.6)
        self.assertEqual(aws.asked, before)
        aws.event("a", parts.now())
        parts.watch.watching(frozenset({NAME}))
        self.assertTrue(until(lambda: parts.watch.seen(NAME).feed, 5))


if __name__ == "__main__":
    unittest.main()
