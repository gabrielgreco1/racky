"""Os contratos no Google Cloud contra o servidor de mentira que confere token e formato, e o que só dá errado na nuvem de verdade."""

import json
import unittest
import warnings

from racky.places.gcp.api import Google, Refused
from racky.places.gcp.names import names
from racky.places.gcp.ports import PubSubQueue, StorageFiles, place
from racky.places.gcp.token import Token
from racky.ports import ABSENT, Conflict, PlaceError, Unavailable
from tests.fakes.gcp.server import NUMBER, PROJECT, REGION, FakeGoogle, packet
from tests.fakes.gcp.wire import Wrong
from tests.ports_contract import PortsContract

NAMES = {"project": PROJECT, "number": NUMBER, "region": REGION, "base": "racky-hotel-prices", "bucket": f"{NUMBER}-racky-hotel-prices",
         "database": "(default)", "topic": "racky-hotel-prices", "dead": "racky-hotel-prices_dead", "job:hotels": "racky-hotel-prices-hotels"}


class OnFakeGoogle(unittest.TestCase):
    def setUp(self):
        self.cloud = FakeGoogle().__enter__()
        self.addCleanup(self.cloud.__exit__)
        self.cloud.jobs["racky-hotel-prices-hotels"] = {}
        self.slept = []
        self.google = Google(Token(lambda: (self.cloud.tokens[-1], 3600)), self.cloud.addresses(), sleep=self.slept.append)
        self.addCleanup(self.google.close)
        self.here = place(self.google, "hotel-prices", NAMES, now=self.cloud.now)

    def place(self):
        return self.here

    def asked(self, operation):
        return [asked for name, asked in self.cloud.seen if name == operation]


class Contract(OnFakeGoogle, PortsContract):
    def setUp(self):
        super().setUp()
        # As threads do contrato terminam com a conexão delas aberta, e o Python a fecha.
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))

    def wait(self, seconds):
        self.cloud.pass_time(seconds)


class WhenAnAnswerIsLost(OnFakeGoogle):
    """O Google fez e a resposta não chegou: repetir não pode contar duas vezes nem dizer que outro ganhou."""

    def lose(self, operation):
        self.cloud.lost[operation] = 1
        self.google.close()  # numa conexão já usada o cliente refaz o pedido sozinho, sem contar outra tentativa

    def test_a_file_we_wrote_is_ours_and_another_is_not(self):
        self.lose("upload")
        self.assertTrue(self.here.files.put("raw/1", b"mine", if_absent=True))
        self.lose("upload")
        self.assertFalse(self.here.files.put("raw/1", b"other", if_absent=True))
        self.assertFalse(self.here.files.put("raw/1", b"mine", if_absent=True))
        self.assertEqual(self.here.files.get("raw/1"), b"mine")

    def test_the_lock_we_took_is_ours(self):
        self.lose("commit")
        version = self.here.state.put("lock", "flush", {"owner": 1}, expect=ABSENT)
        self.lose("commit")
        second = self.here.state.put("lock", "flush", {"owner": 2}, expect=version)
        self.assertEqual(self.here.state.get("lock", "flush").version, second)
        with self.assertRaises(Conflict):
            self.here.state.put("lock", "flush", {"owner": 3}, expect=ABSENT)

    def test_a_sum_counts_once(self):
        self.here.state.add("count", "total", {"events": 1, "rows": 5})
        self.lose("commit")
        self.assertEqual(self.here.state.add("count", "total", {"events": 1}), {"events": 2, "rows": 5})

    def test_a_delete_is_done(self):
        version = self.here.state.put("lock", "flush", {})
        self.lose("commit")
        self.here.state.delete("lock", "flush", expect=version)
        self.assertIsNone(self.here.state.get("lock", "flush"))

    def test_a_container_is_never_started_twice(self):
        self.lose("run")
        with self.assertRaises(Unavailable):
            self.here.jobs.start("hotels", {"run": 1})
        self.assertEqual(len(self.cloud.jobs["racky-hotel-prices-hotels"]), 1)

    def test_the_wait_grows_and_then_it_gives_up(self):
        self.cloud.lost["batchGet"] = 99
        with self.assertRaisesRegex(Unavailable, "Firestore did not answer: the connection was closed"):
            self.here.state.get("a", "b")
        self.assertEqual(len(self.slept), self.google.tries - 1)
        self.assertGreater(self.slept[-1], self.slept[0])


class Refusals(OnFakeGoogle):
    def test_busy_is_tried_again_and_no_is_not(self):
        self.cloud.refuse["commit"] = [Wrong(409, "ABORTED", "Too much contention on these documents. Please try again."),
                                        Wrong(503, "UNAVAILABLE", "The service is currently unavailable."),
                                        Wrong(429, "RESOURCE_EXHAUSTED", "Quota exceeded.", {"retry-after": "7"})]
        self.here.state.put("a", "b", {"n": 1})
        self.assertEqual((len(self.slept), self.slept[2]), (3, 7.0))
        self.cloud.refuse["commit"] = [Wrong(403, "PERMISSION_DENIED", "Missing or insufficient permissions.")]
        with self.assertRaisesRegex(Refused, "^Firestore refused: Missing or insufficient permissions.$"):
            self.here.state.put("a", "b", {"n": 2})
        self.assertEqual(len(self.slept), 3)

    def test_a_long_wait_goes_to_whoever_asked(self):
        self.cloud.refuse["publish"] = [Wrong(429, "RESOURCE_EXHAUSTED", "Quota exceeded.", {"retry-after": "600"})]
        with self.assertRaises(Unavailable) as caught:
            self.here.queue.send([{"n": 1}])
        self.assertEqual((caught.exception.retry_after, self.slept), (600.0, []))

    def test_an_old_token_is_changed_once_and_a_wrong_one_never_passes(self):
        self.here.state.get("a", "b")
        self.cloud.tokens = ["ya29.newer"]
        self.assertIsNone(self.here.state.get("a", "b"))
        google = Google(Token(lambda: ("somebody else", 3600)), self.cloud.addresses(), sleep=self.slept.append)
        self.addCleanup(google.close)
        with self.assertRaisesRegex(Refused, "invalid authentication credentials"):
            place(google, "x", NAMES).files.get("raw/x")
        self.assertEqual(self.slept, [])

    def test_a_missing_bucket_or_database_is_an_error_not_an_empty_answer(self):
        lost = place(self.google, "x", {**NAMES, "bucket": "gone", "database": "gone"})
        for ask in (lambda: lost.files.get("raw/x"), lambda: lost.files.list("raw/"), lambda: lost.state.get("a", "b"),
                    lambda: lost.state.put("a", "b", {}, expect=ABSENT), lambda: lost.state.add("a", "b", {"n": 1})):
            with self.assertRaisesRegex(Refused, "does not exist"):
                ask()

    def test_an_error_never_repeats_the_value_google_refused(self):
        self.cloud.refuse["addVersion"] = [Wrong(400, "INVALID_ARGUMENT", "Invalid value at 'payload.data' (TYPE_BYTES), \"c2VjcmV0\"")]
        with self.assertRaises(Refused) as caught:
            self.here.secrets.put("shop", {"key": "secret"})
        self.assertEqual(str(caught.exception), "Secret Manager refused: Invalid value at 'payload.data' (TYPE_BYTES)")


class FilesOnGoogle(OnFakeGoogle):
    def test_many_are_deleted_in_batches_and_the_busy_ones_again(self):
        keys = [f"stage/a b/{i:03d}?#%" for i in range(230)]
        for key in keys:
            self.here.files.put(key, b"x")
        self.cloud.refuse["one delete"] = [Wrong(503, "503", "busy"), Wrong(429, "429", "slow down")]
        self.here.files.delete(iter([*keys, "stage/never"]))
        self.assertEqual(self.here.files.list("stage/"), [])
        self.assertEqual([len(ask.body) > 100 for ask in self.asked("delete files")], [True] * 4)
        self.cloud.refuse["one delete"] = [Wrong(403, "403", "no")]
        with self.assertRaisesRegex(PlaceError, "Cloud Storage did not delete raw/x: it answered 403"):
            self.here.files.delete(["raw/x"])

    def test_a_list_longer_than_a_page(self):
        for i in range(25):
            self.here.files.put(f"raw/{i:02d}", b"")
        files = StorageFiles(self.google, NAMES["bucket"])
        self.assertEqual([f.key for f in files.list("raw/", after="raw/03", limit=20)], [f"raw/{i:02d}" for i in range(4, 24)])
        self.cloud.seen.clear()
        self.assertEqual(files.list("raw/", limit=0), [])
        self.assertEqual(self.cloud.seen, [])


class State(OnFakeGoogle):
    def test_two_pipelines_in_the_same_database_never_meet(self):
        ours, theirs = self.here.state, place(self.google, "stock", {**NAMES, "base": "racky-stock"}, now=self.cloud.now).state
        ours.put("meta", "code", {"of": "ours"})
        theirs.put("meta", "code", {"of": "theirs"})
        self.assertEqual([one.get("meta", "code").data["of"] for one in (ours, theirs)], ["ours", "theirs"])
        self.assertEqual([[doc.data["of"] for doc in one.list("meta")] for one in (ours, theirs)], [["ours"], ["theirs"]])
        names = self.cloud.firestore.databases[NAMES["database"]]
        self.assertEqual(sorted(name.partition("/documents/")[2].rpartition("/")[0] for name in names),
                         ["racky/hotel-prices/parts/kmeta/racky-hotel-prices", "racky/stock/parts/kmeta/racky-stock"])

    def test_a_key_never_goes_in_an_address(self):
        state = self.here.state
        state.put("row:people", "ana@example.com", {"a": 1})
        state.get("row:people", "ana@example.com")
        state.list("row:people", after="ana@example.com")
        state.delete("row:people", "ana@example.com")
        self.assertEqual([asked.path for _, asked in self.cloud.seen if "ana" in asked.path], [])

    def test_a_sum_that_expired_starts_again(self):
        state = self.here.state
        state.add("count", "minute", {"calls": 5, "old": 1}, ttl=60)
        self.cloud.pass_time(62)
        self.assertIsNone(state.get("count", "minute"))
        self.assertEqual(state.add("count", "minute", {"calls": 1}, ttl=60), {"calls": 1})
        self.assertEqual(state.add("count", "minute", {"calls": 2}, ttl=60), {"calls": 3})
        self.assertEqual(state.get("count", "minute").data, {"calls": 3})

    def test_a_version_that_expired_is_gone(self):
        version = self.here.state.put("lock", "a", {}, ttl=10)
        self.assertEqual(self.here.state.get("lock", "a").version, version)
        self.cloud.pass_time(12)
        with self.assertRaises(Conflict):
            self.here.state.put("lock", "a", {}, expect=version)
        self.here.state.delete("lock", "a", expect=version)
        self.assertEqual(self.cloud.firestore.databases[NAMES["database"]], {})

    def test_a_list_reads_past_the_expired_that_are_still_there(self):
        for i in range(12):
            self.here.state.put("row", f"k{i:02d}", {"i": i}, ttl=10 if i < 8 else None)
        self.cloud.pass_time(12)
        self.cloud.seen.clear()
        self.assertEqual([doc.data["i"] for doc in self.here.state.list("row", limit=2)], [8, 9])
        self.assertEqual(len(self.asked("runQuery")), 2)
        self.cloud.firestore.expire(NAMES["database"])
        self.assertEqual([doc.data["i"] for doc in self.here.state.list("row", limit=9)], [8, 9, 10, 11])

    def test_text_no_database_likes_comes_back_the_same(self):
        data = {"half": "\ud83d", "odd": "\ufffe\uffff\x00\x7f", "emoji": "\U0001f600", "quote": '\\"'}
        self.here.state.put("a", "b", data)
        self.assertEqual(self.here.state.get("a", "b").data, data)


class Queue(OnFakeGoogle):
    def test_what_waits_is_in_the_state_and_only_the_clock_gives_it_back(self):
        self.here.queue.send([{"n": 1}, {"n": 2}], delay=90)
        self.assertEqual(self.cloud.topics[NAMES["topic"]], [])
        self.cloud.pass_time(60)
        self.assertEqual(self.here.queue.due(), 0)
        self.cloud.pass_time(31)
        self.assertEqual(self.here.queue.due(), 2)
        self.assertEqual([packet(m) for m in self.cloud.topics[NAMES["topic"]]], [{"body": {"n": 1}}, {"body": {"n": 2}}])
        self.assertEqual(self.here.queue.due(), 0)

    def test_dying_between_publish_and_delete_repeats_and_never_loses(self):
        self.here.queue.send([{"n": 1}], delay=1)
        self.cloud.pass_time(2)
        self.cloud.refuse["commit"] = [Wrong(403, "PERMISSION_DENIED", "died here")]
        with self.assertRaises(PlaceError):
            self.here.queue.due()
        self.assertEqual(self.here.queue.due(), 1)
        self.assertEqual(len(self.cloud.topics[NAMES["topic"]]), 2)

    def test_the_count_of_deliveries_survives_the_wait(self):
        self.here.queue.send([{"n": 1}])
        for times in (1, 2, 3):
            message = self.drain_one()
            self.assertEqual((message.body, message.deliveries), ({"n": 1}, times))
            self.here.queue.retry(message, 30 if times % 2 else 0)
            self.cloud.pass_time(31)
        self.assertEqual(self.here.queue.depth().working, 0)

    def test_a_big_message_goes_to_a_file_that_leaves_with_the_ack(self):
        big = {"body": "x" * PubSubQueue.INLINE}
        self.here.queue.send([big])
        (key,) = self.cloud.objects[NAMES["bucket"]]
        self.assertRegex(key, r"^queue/[0-9a-f]{24}\.json$")
        self.assertEqual(packet(self.cloud.topics[NAMES["topic"]][0]), {"file": key})
        self.here.queue.retry(self.drain_one(), 5)
        self.cloud.pass_time(6)
        message = self.drain_one()
        self.assertEqual((message.body, message.deliveries), (big, 2))
        self.here.queue.ack(message)
        self.assertEqual(self.cloud.objects[NAMES["bucket"]], {})

    def test_a_copy_of_a_finished_big_message_is_dropped(self):
        self.here.queue.send([{"body": "x" * PubSubQueue.INLINE}])
        copy = {"message": self.cloud.topics[NAMES["topic"]][0], "deliveryAttempt": 1, "subscription": "projects/p/subscriptions/s"}
        first = self.here.queue.given(copy)
        self.here.queue.ack(first)
        self.assertTrue(first.handle.done)
        self.assertIsNone(self.here.queue.given({**copy, "deliveryAttempt": 2}))

    def test_what_google_gave_up_on_is_kept_and_can_go_back(self):
        self.here.queue.send([{"n": 7}])
        original = self.cloud.topics[NAMES["topic"]][0]
        marks = {"CloudPubSubDeadLetterSourceDeliveryCount": "20", "CloudPubSubDeadLetterSourceSubscription": "s"}
        envelope = {"message": {**original, "attributes": marks}, "subscription": "projects/p/subscriptions/dead"}
        self.here.queue.bury(envelope)
        self.here.queue.bury(envelope)  # o Pub/Sub pode entregar duas vezes: continua sendo uma
        (dead,) = self.here.queue.dead(10)
        self.assertEqual((dead.body, dead.deliveries, self.here.queue.depth().dead), ({"n": 7}, 20, 1))
        self.assertEqual(self.here.queue.redrive(10), 1)
        self.assertEqual((self.here.queue.dead(10), self.here.queue.redrive(10)), ([], 0))
        self.assertEqual(packet(self.cloud.topics[NAMES["topic"]][-1]), {"body": {"n": 7}, "tries": 0})

    def test_depth_counts_what_waits_in_both_places(self):
        self.here.queue.send([{"n": i} for i in range(4)])
        self.here.queue.send([{"n": 5}], delay=600)
        self.here.queue.receive(1, 60)
        depth = self.here.queue.depth()
        self.assertEqual((depth.waiting, depth.working, depth.dead), (4, 1, 0))

    def test_a_send_larger_than_a_request_goes_in_parts(self):
        self.here.queue.send([{"n": i, "text": "y" * 200_000} for i in range(60)])
        self.assertEqual(len(self.cloud.topics[NAMES["topic"]]), 60)
        self.assertGreater(len(self.asked("publish")), 1)

    def drain_one(self):
        (message,) = self.here.queue.receive(1, 60)
        return message


class Secrets(OnFakeGoogle):
    def test_only_the_newest_version_stays(self):
        for token in ("one", "two", "three"):
            self.here.secrets.put("hub.spot-main", {"refresh_token": token})
        (versions,) = self.cloud.secrets.values()
        self.assertEqual([one["state"] for one in versions], ["DESTROYED", "DESTROYED", "ENABLED"])
        self.assertEqual(self.here.secrets.get("hub.spot-main"), {"refresh_token": "three"})
        (name,) = self.cloud.secrets
        self.assertRegex(name, r"^racky-hotel-prices_hub_spot-main_[0-9a-f]{8}$")
        self.assertEqual(self.cloud.secret_settings[name], {
            "replication": {"userManaged": {"replicas": [{"location": "us-central1"}]}},
            "labels": {"racky-managed": "true", "racky-pipeline": "hotel-prices"}})

    def test_the_receiver_reads_once_and_a_new_value_is_seen_after(self):
        kept = place(self.google, "hotel-prices", NAMES, keep=60).secrets
        kept.put("shop", {"webhook_secret": "a"})
        self.cloud.seen.clear()
        self.assertEqual([kept.get("shop") for _ in range(3)], [{"webhook_secret": "a"}] * 3)
        self.assertEqual(len(self.cloud.seen), 1)
        kept.put("shop", {"webhook_secret": "b"})
        self.assertEqual(kept.get("shop"), {"webhook_secret": "b"})


class Jobs(OnFakeGoogle):
    def test_a_container_from_start_to_end(self):
        job = self.here.jobs.start("hotels", {"run": 7, "node": "hotels", "text": "secret-looking"})
        self.assertRegex(job, r"^racky-hotel-prices-hotels/racky-hotel-prices-hotels-\w+$")
        (run,) = self.cloud.jobs["racky-hotel-prices-hotels"].values()
        (setting,) = run["asked"]["overrides"]["containerOverrides"][0]["env"]
        self.assertEqual(setting["name"], "RACKY_JOB")
        self.assertEqual(json.loads(self.here.files.get(setting["value"])), {"run": 7, "node": "hotels", "text": "secret-looking"})
        seen = [self.here.jobs.state(job)]
        run["runningCount"] = 1
        seen.append(self.here.jobs.state(job))
        run.update(runningCount=0, completionTime="2026-12-23T12:00:00Z", succeededCount=1)
        seen.append(self.here.jobs.state(job))
        run.update(succeededCount=0, failedCount=1)
        seen.append(self.here.jobs.state(job))
        self.here.jobs.stop(job)  # já acabou: não é erro
        self.cloud.jobs["racky-hotel-prices-hotels"].clear()
        seen.append(self.here.jobs.state(job))
        self.assertEqual(seen, ["starting", "running", "done", "failed", "gone"])

    def test_stop(self):
        job = self.here.jobs.start("hotels", {})
        self.here.jobs.stop(job)
        self.assertEqual(self.here.jobs.state(job), "failed")

    def test_a_step_without_a_container_says_what_to_do(self):
        with self.assertRaisesRegex(PlaceError, 'The step "maps" has no container in Google Cloud yet'):
            self.here.jobs.start("maps", {})
        self.assertIsNone(place(self.google, "x", {name: value for name, value in NAMES.items() if name != "job:hotels"}).jobs)


if __name__ == "__main__":
    unittest.main()
