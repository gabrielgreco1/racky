"""Os contratos no Azure, contra os serviços de mentira de `tests/fakes/azure`, que conferem token, cabeçalho e formato."""

from __future__ import annotations

import base64
import json
import unittest

from racky.places.azure import ports
from racky.places.azure.sign import Signer, managed
from racky.ports import ABSENT, Conflict, Depth, Message, PlaceError, Unavailable
from tests.fakes.azure import arm
from tests.fakes.azure.cloud import FakeAzure, close, quiet
from tests.fakes.azure.storage import OneMessage
from tests.fakes.azure.wire import Answer
from tests.ports_contract import PortsContract


class Case(unittest.TestCase):
    def setUp(self):
        self.cloud = FakeAzure()
        self.enterContext(self.cloud)
        self.here = self.open()

    def open(self, **options):
        place = ports.place("shop", self.cloud.addresses, self.cloud.signer(), job=arm.JOB, version="abc123", now=self.cloud.now, **options)
        place.jobs._sleep = lambda seconds: None
        self.addCleanup(close, place)
        return quiet(place)

    def lose_once(self, service, method, path=""):
        """O pedido chega e é feito; a resposta some no caminho. Só na primeira vez."""
        lost = []

        def lose(asked):
            if not lost and (asked.service, asked.method) == (service, method) and path in asked.path:
                lost.append(asked)
                return True
            return False
        self.cloud.lose = lose
        return lost


class Contract(PortsContract, Case):
    def place(self):
        return self.here

    def wait(self, seconds):
        self.cloud.pass_time(seconds)


class ContractAsThePipeline(Contract):
    """O mesmo, com a identidade do pipeline no lugar do login da pessoa."""

    def setUp(self):
        super().setUp()
        signer = Signer(managed(self.cloud.identity), self.cloud.now)
        self.here = ports.place("shop", self.cloud.addresses, signer, now=self.cloud.now)
        self.addCleanup(close, self.here)


class Files(Case):
    def test_an_id_from_outside_cannot_leave_the_container(self):
        for key in ("raw/shop/../../deploy/x", "raw/shop/..", "raw/./x", "raw/end.", "raw/a.b/c.json", "../deploy/y"):
            self.assertTrue(self.here.files.put(key, key.encode()))
            self.assertEqual(self.here.files.get(key), key.encode())
        self.assertEqual(self.cloud.blob.boxes["deploy"], {})
        self.assertEqual({one.key for one in self.here.files.list("raw/")},
                         {"raw/shop/../../deploy/x", "raw/shop/..", "raw/./x", "raw/end.", "raw/a.b/c.json"})
        self.assertEqual([one.key for one in self.here.files.list("raw/end.")], ["raw/end."])
        self.here.files.delete(["raw/shop/.."])
        self.assertIsNone(self.here.files.get("raw/shop/.."))

    def test_list_follows_pages_and_says_the_right_ones(self):
        self.cloud.blob.page = 3
        names = [f"stage/c/{i:03d}" for i in range(10)]
        for name in names:
            self.here.files.put(name, b"x")
        self.assertEqual([one.key for one in self.here.files.list("stage/c/")], names)
        self.assertEqual([one.key for one in self.here.files.list("stage/c/", after=names[2], limit=4)], names[3:7])
        self.assertEqual([one.key for one in self.here.files.list("stage/c/", after="stage/b")], names)
        self.assertEqual(self.here.files.list("stage/c/", after="stage/d"), [])

    def test_only_if_absent_knows_its_own_file_when_the_answer_is_lost(self):
        self.lose_once("blob", "PUT")
        self.assertTrue(self.here.files.put("raw/a", b"mine", if_absent=True))
        self.assertFalse(self.here.files.put("raw/a", b"other", if_absent=True))
        self.assertEqual(self.here.files.get("raw/a"), b"mine")


class State(Case):
    def test_keys_keep_their_order_and_never_reach_azure_with_a_slash(self):
        keys = sorted(["a", "a+b", "a-b", "a.b", "a/b", "a0", "a:b", "a=b", "a@b", "aB", "a_b", "ab", "A", "0", "z" * 512])
        for key in keys:
            self.here.state.put("held:x/y", key, {"key": key})
        self.assertEqual([doc.key for doc in self.here.state.list("held:x/y")], keys)
        self.assertEqual([doc.key for doc in self.here.state.list("held:x/y", after="a-b", until="a/b")], ["a.b", "a/b"])
        self.assertFalse([at for at in self.cloud.table.rows if "/" in "".join(at)])

    def test_a_key_from_outside_is_refused_before_the_request(self):
        before = len(self.cloud.seen)
        for key in ("", "it's", "a b", "a,b", "ç", "x" * 513, "a\n"):
            with self.assertRaisesRegex(PlaceError, "not a valid key"):
                self.here.state.put("row:x", key, {})
        self.assertEqual(len(self.cloud.seen), before)

    def test_300_kb_of_any_text_comes_back_the_same(self):
        data = {"text": "ação 😀 " * 30_000, "half": "\ud83d", "nothing": None, "deep": [{"a": 1.5}]}
        self.here.state.put("run", "big", data)
        self.assertEqual(self.here.state.get("run", "big").data, data)
        self.here.state.put("run", "big", {"small": 1})
        self.assertEqual(self.here.state.get("run", "big").data, {"small": 1})

    def test_a_lost_answer_does_not_look_like_someone_else(self):
        state = self.here.state
        self.lose_once("table", "POST")
        first = state.put("lock", "flush", {"owner": "me"}, expect=ABSENT)
        self.assertEqual(state.get("lock", "flush").version, first)
        self.lose_once("table", "PUT")
        second = state.put("lock", "flush", {"owner": "me", "n": 2}, expect=first)
        self.assertEqual(state.get("lock", "flush").version, second)
        self.lose_once("table", "DELETE")
        state.delete("lock", "flush", expect=second)
        self.assertIsNone(state.get("lock", "flush"))

    def test_a_lost_answer_does_not_count_twice(self):
        self.here.state.add("count", "total", {"events": 1})
        lost = self.lose_once("table", "PUT")
        self.assertEqual(self.here.state.add("count", "total", {"events": 1}), {"events": 2})
        self.assertEqual(len(lost), 1)
        self.assertEqual(self.here.state.get("count", "total").data, {"events": 2})

    def test_an_expired_document_is_as_good_as_none(self):
        state = self.here.state
        version = state.put("lock", "flush", {"owner": "old"}, ttl=10)
        self.cloud.pass_time(11)
        with self.assertRaises(Conflict):
            state.put("lock", "flush", {"owner": "old"}, expect=version)
        state.delete("lock", "flush", expect=version)
        state.put("lock", "flush", {"owner": "old"}, ttl=10)
        self.cloud.pass_time(11)
        self.assertEqual(state.add("lock", "flush", {"n": 1}), {"n": 1})
        self.assertEqual(state.get("lock", "flush").data, {"n": 1})

    def test_add_keeps_the_time_to_expire(self):
        self.here.state.add("brake", "today", {"n": 1}, ttl=100)
        self.here.state.add("brake", "today", {"n": 1})
        self.cloud.pass_time(101)
        self.assertIsNone(self.here.state.get("brake", "today"))

    def test_list_goes_past_what_expired(self):
        self.cloud.table.page = 3
        for i in range(12):
            self.here.state.put("feed", f"{i:02d}", {"i": i}, ttl=10 if i < 8 else None)
        self.cloud.pass_time(11)
        self.assertEqual([doc.data["i"] for doc in self.here.state.list("feed", limit=2)], [8, 9])

    def test_tidy_goes_little_by_little_and_then_rests(self):
        state = self.here.state
        state.PAGES, self.cloud.table.page = 2, 3
        for i in range(10):
            state.put("seen:shop", f"old{i}", {}, ttl=10)
            state.put("seen:shop", f"new{i}", {}, ttl=9000)
            state.put("row:orders", f"{i}", {})
        self.cloud.pass_time(11)
        counts = [state.tidy(self.cloud.now()) for _ in range(4)]
        self.assertEqual(counts, [6, 4, 0, 0])
        self.assertEqual(len(state.list("seen:shop")) + len(state.list("row:orders")), 20)
        asked = len(self.cloud.asked("table"))
        state.tidy(self.cloud.now())
        self.assertEqual(len(self.cloud.asked("table")) - asked, 1)  # só olhou quando foi a última
        self.cloud.pass_time(9000 + state.SWEEP)
        self.assertEqual(sum(state.tidy(self.cloud.now()) for _ in range(4)), 10)

    def test_tidy_leaves_a_lock_that_someone_took_again(self):
        state = self.here.state
        state.put("lock", "flush", {"owner": "old"}, ttl=10)
        self.cloud.pass_time(11)

        def take_it_first(asked):
            if asked.method == "DELETE":
                self.cloud.refuse = lambda asked: None
                self.open().state.put("lock", "flush", {"owner": "new"}, expect=ABSENT)
        self.cloud.refuse = take_it_first
        state.tidy(self.cloud.now())
        self.assertEqual(state.get("lock", "flush").data, {"owner": "new"})


class Queue(Case):
    def sent(self, queue="work"):
        return [json.loads(base64.b64decode(one.text)) for one in self.cloud.queue.queues[queue]]

    def trigger(self, message, count=1):
        """Como a Function entrega: já sem o base64, e sem recibo que o código possa usar."""
        return self.here.queue.open(message.id, base64.b64decode(message.text), count)

    def kill(self, times):
        """O processo morre com a mensagem na mão: ela volta quando o prazo acaba."""
        for _ in range(times):
            self.assertTrue(self.here.queue.receive(32, 30))
            self.cloud.pass_time(31)

    def test_never_expires_and_small_bodies_go_inside(self):
        self.here.queue.send([{"t": "event", "body": "ç" * 1000}])
        self.assertEqual(self.sent(), [{"body": {"t": "event", "body": "ç" * 1000}}])
        self.cloud.pass_time(30 * 86_400)
        self.assertEqual(self.here.queue.depth().waiting, 1)

    def test_a_big_body_waits_in_a_file_until_the_ack(self):
        self.here.queue.send([{"body": "x" * 60_000}])
        name = self.sent()[0]["file"]
        self.assertRegex(name, r"^queue/[0-9a-f]{32}\.json$")
        message = self.here.queue.receive(1, 30)[0]
        self.assertEqual(message.body, {"body": "x" * 60_000})
        self.here.queue.ack(message)
        self.assertEqual((self.cloud.queue.queues["work"], self.here.files.get(name)), ([], None))

    def test_the_largest_body_that_goes_inside_is_accepted(self):
        for size in (47_900, 47_983, 47_984, 48_100):  # `{"body":{"b":""}}` tem 17 letras
            self.here.queue.send([{"b": "x" * size}])
        self.assertEqual(["file" in one for one in self.sent()], [False, False, True, True])

    def test_a_message_without_its_file_was_already_done(self):
        self.here.queue.send([{"body": "x" * 60_000}])
        self.here.files.delete([self.sent()[0]["file"]])
        self.assertEqual(self.here.queue.receive(1, 30), [])
        self.assertEqual(self.cloud.queue.queues["work"], [])

    def test_retry_inside_a_function_is_a_copy_for_later_that_remembers_the_count(self):
        for body in ({"n": 1}, {"body": "x" * 60_000}):
            self.cloud.queue.queues["work"].clear()
            self.here.queue.send([body])
            original = self.cloud.queue.queues["work"].pop()
            self.here.queue.retry(self.trigger(original, 3), 60)
            self.assertEqual(self.here.queue.receive(1, 30), [])
            self.cloud.pass_time(61)
            again = self.here.queue.receive(1, 30)[0]
            self.assertEqual((again.body, again.deliveries), (body, 4))
            self.here.queue.ack(again)

    def test_ack_inside_a_function_leaves_the_message_to_azure(self):
        self.here.queue.send([{"n": 1}])
        before = len(self.cloud.seen)
        self.here.queue.ack(self.trigger(self.cloud.queue.queues["work"][0]))
        self.assertEqual(len(self.cloud.seen), before)

    def test_a_message_that_kills_twenty_times_is_dead_and_can_be_sent_again(self):
        self.here.queue.send([{"n": 1}, {"body": "x" * 60_000}])
        self.kill(20)
        self.assertEqual(self.here.queue.receive(32, 30), [])
        self.assertEqual(self.here.queue.depth(), Depth(waiting=0, working=0, dead=2))
        self.assertEqual({one.deliveries for one in self.here.queue.dead(10)}, {21})
        self.cloud.pass_time(30 * 86_400)
        self.assertCountEqual([one.body for one in self.here.queue.dead(10)], [{"n": 1}, {"body": "x" * 60_000}])
        self.assertEqual(self.here.queue.redrive(1), 1)
        self.assertEqual(self.here.queue.redrive(10), 1)
        again = self.here.queue.receive(10, 30)
        self.assertEqual({one.deliveries for one in again}, {1})
        self.assertIn({"body": "x" * 60_000}, [one.body for one in again])
        self.assertEqual(self.here.queue.depth().dead, 0)

    def test_what_is_put_back_keeps_counting_and_stops_after_twenty(self):
        """Dentro da Function cada volta é uma cópia nova, e o Azure recomeça a conta dela do 1."""
        self.here.queue.send([{"n": 1}])
        for tried in range(1, 21):
            message = self.trigger(self.cloud.queue.queues["work"].pop())
            self.assertEqual(message.deliveries, tried)
            self.here.queue.retry(message, 0)
        self.assertIsNone(self.trigger(self.cloud.queue.queues["work"].pop()))
        self.assertEqual(self.here.queue.depth(), Depth(waiting=0, working=0, dead=1))

    def test_what_did_not_come_from_the_queue_can_be_confirmed(self):
        self.here.queue.ack(Message("", {"t": "node", "node": "prices", "run": 1}))
        self.assertEqual(self.cloud.asked("queue"), [])

    def test_what_azure_itself_buried_is_understood(self):
        """O `maxDequeueCount` do host.json: quando nem o nosso código consegue subir, é o Azure que copia o texto para `work-poison`."""
        self.here.queue.send([{"n": 1}])
        self.cloud.queue.queues["work-poison"].append(self.cloud.queue.queues["work"].pop())
        self.assertEqual([one.body for one in self.here.queue.dead(10)], [{"n": 1}])
        self.here.queue.redrive(10)
        self.assertEqual(self.here.queue.receive(1, 30)[0].body, {"n": 1})

    def test_what_someone_typed_in_the_portal_does_not_break_the_queue(self):
        for text in ("hello", *(base64.b64encode(text).decode() for text in (b"hello", b'["body"]', b'{"body": {}, "tries": "many"}'))):
            self.cloud.queue.queues["work"].append(OneMessage(text, 0, None))
        self.assertEqual([(one.body, one.deliveries) for one in self.here.queue.receive(10, 30)], [({}, 1)] * 4)

    def test_depth_tells_waiting_from_working(self):
        self.here.queue.send([{"n": i} for i in range(5)])
        self.here.queue.receive(2, 30)
        self.here.queue.send([{"n": 9}], delay=600)
        depth = self.here.queue.depth()
        self.assertEqual((depth.waiting, depth.working, depth.dead), (3, 3, 0))

    def test_a_queue_that_fails_says_so(self):
        """O motor só responde 200 ao app depois que a mensagem está guardada."""
        self.cloud.refuse = lambda asked: Answer(
            503, "", {"x-ms-error-code": "ServerBusy", "retry-after": "7"}) if asked.service == "queue" else None
        with self.assertRaises(Unavailable) as said:
            self.here.queue.send([{"n": 1}])
        self.assertEqual((said.exception.retry_after, str(said.exception)), (7.0, "Storage Queue is not available now (503 ServerBusy)."))


class Secrets(Case):
    def test_names_are_legal_and_never_mix(self):
        for name in ("shopify", "google_acme.eu", "google-acme.eu", "Google_acme.eu"):
            self.here.secrets.put(name, {"token": name})
        for name in ("shopify", "google_acme.eu", "google-acme.eu", "Google_acme.eu"):
            self.assertEqual(self.here.secrets.get(name), {"token": name})
        self.assertIn("shopify", self.cloud.vault.secrets)

    def test_what_another_process_wrote_is_seen_at_once(self):
        """Quem renova um login grava o token novo: quem lesse o antigo derrubaria a conexão."""
        other = self.open()
        self.here.secrets.put("shopify", {"n": 1})
        self.assertEqual(self.here.secrets.get("shopify"), {"n": 1})
        other.secrets.put("shopify", {"n": 2})
        self.assertEqual(self.here.secrets.get("shopify"), {"n": 2})

    def test_the_value_never_reaches_an_address_or_an_error(self):
        self.cloud.refuse = lambda asked: Answer(
            403, {"error": {"code": "Forbidden", "message": "no"}}) if asked.service == "vault" else None
        with self.assertRaises(ports.NoPermission) as said:
            self.here.secrets.put("shopify", {"token": "shpat_secret"})
        self.assertNotIn("shpat_secret", str(said.exception) + "".join(one.raw + str(one.query) for one in self.cloud.seen))

    def test_a_large_one_goes_in_parts_and_leaves_no_old_ones_behind(self):
        """Os cookies de um site passam dos 25 KB que o Azure aceita. O nome de uma parte apagada fica preso: a próxima usa outro."""
        for size in (24_000, 60_000, 60_001, 200):
            self.here.secrets.put("site", {"cookies": "ç" * 1000 + "x" * size})
            self.assertEqual(self.here.secrets.get("site"), {"cookies": "ç" * 1000 + "x" * size})
        self.assertEqual(list(self.cloud.vault.secrets), ["site"])

    def test_who_reads_during_a_change_sees_one_of_the_two(self):
        self.here.secrets.put("site", {"n": 1, "cookies": "x" * 60_000})
        other, seen = self.open(), []

        def change(asked):
            """O outro processo troca tudo depois de este ter lido a lista das partes."""
            if asked.service == "vault" and "site-" in asked.path and not seen:
                seen.append(asked.path)
                other.secrets.put("site", {"n": 2, "cookies": "y" * 60_000})
        self.cloud.refuse = change
        self.assertEqual(self.here.secrets.get("site"), {"n": 2, "cookies": "y" * 60_000})

    def test_a_change_that_stops_in_the_middle_leaves_the_one_from_before(self):
        self.here.secrets.put("site", {"n": 1, "cookies": "x" * 60_000})
        self.cloud.refuse = lambda asked: Answer(
            403, {"error": {"code": "Forbidden", "message": "no"}}) if asked.method == "PUT" and asked.path == "secrets/site" else None
        with self.assertRaises(ports.NoPermission):
            self.here.secrets.put("site", {"n": 2, "cookies": "y" * 60_000})
        self.assertEqual(self.here.secrets.get("site"), {"n": 1, "cookies": "x" * 60_000})


class Jobs(Case):
    def test_starts_with_the_order_in_a_file_the_container_waits_for(self):
        name = self.here.jobs.start("prices", {"run": 7, "node": "prices"})
        kept = json.loads(self.here.files.get(f"jobs/{name}.json"))
        self.assertEqual(kept, {"node": "prices", "version": "abc123", "payload": {"run": 7, "node": "prices"}})
        self.assertEqual(self.cloud.asked("arm")[0].body, b"")

    def test_the_container_runs_the_code_of_who_asked(self):
        """Depois de dez trocas o código publicado com o app já não está em `code/`."""
        name = self.here.jobs.start("prices", {"t": "node", "code": "def456"})
        self.assertEqual(json.loads(self.here.files.get(f"jobs/{name}.json"))["version"], "def456")

    def test_every_word_azure_uses_has_a_meaning(self):
        name = self.here.jobs.start("prices", {})
        meanings = {"Processing": "starting", "Running": "running", "Unknown": "running", "Succeeded": "done", "Failed": "failed",
                    "Degraded": "failed", "Stopped": "failed"}
        for said, meaning in meanings.items():
            self.cloud.arm.executions[name] = said
            self.assertEqual(self.here.jobs.state(name), meaning)
        self.assertEqual(self.here.jobs.state("racky-shop-job-never"), "gone")

    def test_stop_and_stop_again(self):
        name = self.here.jobs.start("prices", {})
        self.here.jobs.stop(name)
        self.assertEqual(self.here.jobs.state(name), "failed")
        self.here.jobs.stop("racky-shop-job-never")

    def test_waits_when_azure_says_the_name_later(self):
        self.cloud.arm.later = 3
        name = self.here.jobs.start("prices", {})
        self.assertIn(name, self.cloud.arm.executions)

    def test_the_token_does_not_follow_an_address_elsewhere(self):
        self.cloud.refuse = lambda asked: Answer(202, b"", {"location": "http://127.0.0.1:9/steal"}) if asked.service == "arm" else None
        with self.assertRaisesRegex(PlaceError, "did not say which job started"):
            self.here.jobs.start("prices", {})


class Refusals(Case):
    def test_a_token_for_another_service_is_refused_and_named(self):
        signer = self.cloud.signer()
        place = ports.place("shop", self.cloud.addresses, signer)
        place.files._service = ports.Service("Blob Storage", self.cloud.addresses.blob,
                                             signer.bearer("https://vault.azure.net"), ports.Blobs.VERSION)
        self.addCleanup(place.files._service._client.close)
        with self.assertRaisesRegex(ports.NoPermission, r"Blob Storage did not give permission \(401 InvalidAuthenticationInfo\)"):
            place.files.get("raw/a")

    def test_a_missing_container_is_not_a_missing_file(self):
        self.cloud.blob.boxes.clear()
        with self.assertRaisesRegex(PlaceError, "404 ContainerNotFound"):
            self.here.files.get("raw/a")

    def test_no_network_is_unavailable(self):
        place = quiet(ports.place("shop", ports.Addresses(*["http://127.0.0.1:9"] * 6), self.cloud.signer()))
        with self.assertRaisesRegex(Unavailable, "Table Storage did not answer: the connection was refused"):
            place.state.get("meta", "paused")


class Addresses(unittest.TestCase):
    def test_real_addresses(self):
        at = ports.Addresses.of("racky0123", "racky-0123")
        self.assertEqual((at.blob, at.queue), ("https://racky0123.blob.core.windows.net", "https://racky0123.queue.core.windows.net"))
        self.assertEqual((at.table, at.vault), ("https://racky0123.table.core.windows.net", "https://racky-0123.vault.azure.net"))


if __name__ == "__main__":
    unittest.main()
