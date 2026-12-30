"""Os contratos na AWS contra o servidor de mentira que confere assinatura e formato, e o que só dá errado na AWS de verdade."""

import json
import unittest
import warnings

from racky.places.aws.api import Access, Refused
from racky.places.aws.ports import S3Files, place, whose
from racky.places.aws.sign import Keys, Login
from racky.ports import ABSENT, Conflict, PlaceError, Unavailable
from tests.fakes.aws.server import ID, REGION, SECRET, TOKEN, FakeAws, Wrong
from tests.ports_contract import PortsContract


class OnFakeAws(unittest.TestCase):
    def setUp(self):
        self.aws = FakeAws().__enter__()
        self.addCleanup(self.aws.__exit__)
        self.slept = []
        self.access = Access(Login(lambda: Keys(ID, SECRET, TOKEN)), REGION, self.aws.url, sleep=self.slept.append)
        self.addCleanup(self.access.close)
        self.here = place(self.access, "hotel-prices", self.aws.names(), now=self.aws.now)

    def place(self):
        return self.here

    def asked(self, operation):
        return [fields for name, fields in self.aws.seen if name == operation]


class Contract(OnFakeAws, PortsContract):
    def setUp(self):
        super().setUp()
        # As threads do contrato terminam com a conexão delas aberta, e o Python a fecha.
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))

    def wait(self, seconds):
        self.aws.pass_time(seconds)


class WhenAnAnswerIsLost(OnFakeAws):
    """A AWS fez e a resposta não chegou: repetir não pode contar duas vezes nem dizer que outro ganhou."""

    def test_a_file_we_wrote_is_ours_and_another_is_not(self):
        for _ in range(2):  # a primeira conexão é nova; a segunda já serviu, e o cliente a refaz sem contar outra tentativa
            self.aws.objects.clear()
            self.aws.lost["PutObject"] = 1
            self.assertTrue(self.here.files.put("raw/1", b"mine", if_absent=True))
        self.aws.lost["PutObject"] = 1
        self.assertFalse(self.here.files.put("raw/1", b"mine", if_absent=True))
        self.assertEqual(self.here.files.get("raw/1"), b"mine")

    def test_the_lock_we_took_is_ours(self):
        self.aws.lost["PutItem"] = 1
        version = self.here.state.put("lock", "flush", {"owner": 1}, expect=ABSENT)
        self.aws.lost["PutItem"] = 1
        self.here.state.put("lock", "flush", {"owner": 2}, expect=version)
        self.assertEqual(self.here.state.get("lock", "flush").data, {"owner": 2})

    def test_a_sum_counts_once(self):
        self.here.state.add("count", "total", {"events": 1})
        self.aws.lost["UpdateItem"] = 1
        self.assertEqual(self.here.state.add("count", "total", {"events": 1}), {"events": 2})

    def test_a_delete_is_done(self):
        version = self.here.state.put("lock", "flush", {})
        self.aws.lost["DeleteItem"] = 1
        self.here.state.delete("lock", "flush", expect=version)
        self.assertIsNone(self.here.state.get("lock", "flush"))

    def test_a_job_starts_once(self):
        self.aws.lost["RunTask"] = 1
        job = self.here.jobs.start("hotels", {"run": 1})
        self.assertEqual(list(self.aws.tasks), [job])

    def test_the_wait_grows_and_then_it_gives_up(self):
        self.aws.lost["GetItem"] = 99
        with self.assertRaisesRegex(Unavailable, "AWS did not answer: the connection was closed"):
            self.here.state.get("a", "b")
        self.assertEqual(len(self.slept), self.access.tries - 1)
        self.assertGreater(self.slept[-1], self.slept[0])


class Refusals(OnFakeAws):
    def test_busy_is_tried_again_and_no_is_not(self):
        self.aws.refuse["PutItem"] = [Wrong(400, "ProvisionedThroughputExceededException"), Wrong(400, "ThrottlingException")]
        self.here.state.put("a", "b", {"n": 1})
        self.assertEqual(len(self.slept), 2)
        self.aws.refuse["PutItem"] = [Wrong(400, "AccessDeniedException", "User is not authorized to perform: dynamodb:PutItem")]
        with self.assertRaisesRegex(Refused, "AWS refused PutItem: User is not authorized to perform: dynamodb:PutItem"):
            self.here.state.put("a", "b", {"n": 2})
        self.assertEqual(len(self.slept), 2)

    def test_a_wrong_signature_never_passes(self):
        access = Access(Login(lambda: Keys(ID, "another secret", TOKEN)), REGION, self.aws.url)
        self.addCleanup(access.close)
        with self.assertRaisesRegex(Refused, "does not match the signature you provided"):
            place(access, "x", self.aws.names()).files.put("raw/x", b"")
        with self.assertRaisesRegex(Refused, "does not match the signature you provided"):
            place(access, "x", self.aws.names()).state.get("a", "b")

    def test_a_missing_bucket_is_an_error_not_an_empty_answer(self):
        files = S3Files(self.access, "gone")
        with self.assertRaises(PlaceError):
            files.get("raw/x")
        with self.assertRaises(PlaceError):
            files.list("raw/")

    def test_the_real_address_of_a_bucket_and_of_a_service(self):
        access = Access(self.access.login, "sa-east-1")
        self.assertEqual(S3Files(access, "racky-a-1")._bucket, "https://racky-a-1.s3.sa-east-1.amazonaws.com")
        self.assertEqual(access.address("sqs"), "https://sqs.sa-east-1.amazonaws.com")


class State(OnFakeAws):
    def test_text_no_database_likes_comes_back_the_same(self):
        data = {"half": "\ud83d", "odd": "\ufffe\uffff\x00\x7f", "emoji": "\U0001f600", "quote": '\\"'}
        self.here.state.put("a", "b", data)
        self.assertEqual(self.here.state.get("a", "b").data, data)

    def test_a_sum_that_expired_starts_again(self):
        self.here.state.add("count", "minute", {"calls": 5, "old": 1}, ttl=60)
        self.aws.pass_time(62)
        self.assertIsNone(self.here.state.get("count", "minute"))
        self.assertEqual(self.here.state.add("count", "minute", {"calls": 1}, ttl=60), {"calls": 1})
        self.assertEqual(self.here.state.add("count", "minute", {"calls": 2}, ttl=60), {"calls": 3})
        self.assertEqual(self.here.state.get("count", "minute").data, {"calls": 3})

    def test_a_version_that_expired_is_gone(self):
        version = self.here.state.put("lock", "a", {}, ttl=10)
        self.aws.pass_time(12)
        with self.assertRaises(Conflict):
            self.here.state.put("lock", "a", {}, expect=version)
        self.here.state.delete("lock", "a", expect=version)
        self.assertEqual(self.aws.items, {})

    def test_a_list_reads_every_page_and_skips_the_expired(self):
        for i in range(12):
            self.here.state.put("row", f"k{i:02d}", {"i": i}, ttl=10 if i % 2 else None)
        self.aws.pass_time(12)
        self.assertEqual([doc.data["i"] for doc in self.here.state.list("row")], [0, 2, 4, 6, 8, 10])
        self.assertEqual([doc.data["i"] for doc in self.here.state.list("row", after="k02", until="k08")], [4, 6, 8])
        self.assertEqual([doc.data["i"] for doc in self.here.state.list("row", limit=2)], [0, 2])
        self.assertEqual(self.here.state.list("row", after="k08", until="k02"), [])


class Queue(OnFakeAws):
    def test_what_one_batch_loses_goes_again(self):
        self.aws.refuse["one message"] = [None, None]
        self.here.queue.send([{"n": i} for i in range(25)])
        self.assertEqual(sorted(json.loads(m["body"])["n"] for m in self.aws.queues["work"]), list(range(25)))
        self.aws.refuse["one message"] = [None] * 99
        with self.assertRaisesRegex(Unavailable, "AWS did not keep 2 of 2 messages"):
            self.here.queue.send([{"n": 1}, {"n": 2}])

    def test_a_batch_never_passes_one_megabyte(self):
        self.here.queue.send([{"n": i, "text": "x" * 300_000} for i in range(7)])
        self.assertEqual([len(sent["Entries"]) for sent in self.asked("SendMessageBatch")], [3, 3, 1])

    def test_a_message_over_the_limit_goes_through_a_file_that_ack_deletes(self):
        big = {"t": "event", "body": "x" * 950_000}
        self.here.queue.send([big])
        (file,) = self.aws.objects
        self.assertTrue(file.startswith("queue/"))
        self.assertLess(len(self.aws.queues["work"][0]["body"]), 100)
        (message,) = self.here.queue.receive(10, 30)
        self.assertEqual(message.body, big)
        self.here.queue.ack(message)
        self.assertEqual((self.aws.objects, self.aws.queues["work"]), ({}, []))

    def test_a_message_whose_file_is_gone_was_already_done(self):
        self.here.queue.send([{"body": "x" * 950_000}])
        self.aws.objects.clear()
        self.assertEqual(self.here.queue.receive(10, 30), [])
        self.assertEqual(self.aws.queues["work"], [])

    def test_a_wait_longer_than_sqs_allows(self):
        self.here.queue.send([{"t": "flush"}], delay=5000)
        self.assertEqual(self.asked("SendMessageBatch")[0]["Entries"][0]["DelaySeconds"], 900)
        self.aws.pass_time(901)
        self.assertEqual(self.here.queue.receive(10, 30), [])
        self.aws.pass_time(4000)
        self.assertEqual(self.here.queue.receive(10, 30), [])
        self.aws.pass_time(101)
        (message,) = self.here.queue.receive(10, 30)
        self.assertEqual((message.body, message.deliveries), ({"t": "flush"}, 1))

    def test_depth_counts_the_dead_apart(self):
        self.here.queue.send([{"n": 1}, {"n": 2}])
        self.here.queue.send([{"n": 3}], delay=60)
        self.here.queue.receive(1, 30)
        self.aws.queues["dead"] = [{"id": "d", "body": "{}", "from": 0, "times": 3, "receipt": ""}]
        depth = self.here.queue.depth()
        self.assertEqual((depth.waiting, depth.working, depth.dead), (2, 1, 1))

    def test_the_dead_are_only_looked_at_until_someone_sends_them_back(self):
        self.aws.queues["dead"] = [{"id": f"d{i}", "body": json.dumps({"n": i}), "from": 0, "times": 12, "receipt": ""} for i in range(13)]
        for _ in range(2):
            self.assertEqual(sorted(m.body["n"] for m in self.here.queue.dead(100)), list(range(13)))
        self.assertEqual(len(self.here.queue.dead(4)), 4)
        self.assertEqual(self.here.queue.redrive(5), 5)
        self.assertEqual((len(self.aws.queues["dead"]), len(self.aws.queues["work"])), (8, 5))
        self.assertEqual(self.here.queue.redrive(100), 8)
        self.assertEqual(self.here.queue.redrive(100), 0)

    def test_retry_after_the_lease_ended_changes_nothing(self):
        self.here.queue.send([{"n": 1}])
        (message,) = self.here.queue.receive(1, 5)
        self.aws.pass_time(6)
        self.here.queue.retry(message, 60)
        self.assertEqual(len(self.here.queue.receive(1, 5)), 1)


class Secrets(OnFakeAws):
    def test_the_value_never_shows_in_an_error(self):
        echo = Wrong(400, "ValidationException", "Value 'top-secret' at 'value'")
        for value, refusal in (({"k": "top-secret" * 7000}, None), ({"k": "top-secret"}, echo), ({"k": "top-secret" * 1000}, echo)):
            self.aws.refuse["PutParameter"] = [refusal] if refusal else []
            with self.subTest(len(value["k"])), self.assertRaises(PlaceError) as caught:
                self.here.secrets.put("shopify", value)
            self.assertNotIn("top-secret", str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)

    def test_a_refused_value_is_cut_from_every_message(self):
        self.aws.refuse["PutItem"] = [Wrong(400, "ValidationException", "1 validation error: Value 'it's top-secret' at 'item' failed")]
        with self.assertRaisesRegex(Refused, "1 validation error: value at 'item' failed"):
            self.here.state.put("a", "b", {})

    def test_it_is_born_with_the_label_that_lets_racky_erase_it(self):
        for number in range(3):
            self.here.secrets.put("shopify", {"key": number})
        held = self.aws.parameters["/racky/hotel-prices/shopify"]
        self.assertEqual((held["Type"], held["Value"], held["times"]), ("SecureString", '{"key":2}', 3))
        self.assertEqual(held["tags"], {"racky-managed": "true", "racky-pipeline": "hotel-prices"})

    def test_only_who_receives_keeps_what_it_read(self):
        self.here.secrets.put("shopify", {"key": 1})
        keeps = place(self.access, "hotel-prices", self.aws.names(), keep=60).secrets
        for _ in range(3):
            keeps.get("shopify")["key"] = "changed by the caller"
            self.here.secrets.get("shopify")
        self.assertEqual(len(self.asked("GetParameters")), 5)  # uma antes de gravar, uma de quem guarda e as três do outro
        self.assertEqual(keeps.get("shopify"), {"key": 1})
        self.assertEqual(self.asked("GetParameters")[0]["Names"], ["/racky/hotel-prices/shopify"])

    def held(self):
        return sorted(name.rpartition("/")[2] for name in self.aws.parameters)

    def test_a_large_one_goes_in_parts_and_the_old_parts_leave(self):
        """Um parâmetro grátis guarda 4 KB, e uma credencial até 64 KB."""
        secrets = self.here.secrets
        for size in (60_000, 9_000, 10):
            value = {"access_token": "é\U0001f600" * (size // 18), "n": size}
            secrets.put("shopify", value)
            self.assertEqual(secrets.get("shopify"), value)
            names = self.held()
            self.assertEqual(names[0], "shopify")
            self.assertEqual([name for name in names[1:] if whose(name) != "shopify"], [])
            self.assertEqual(sorted(int(name.rpartition(".")[2]) for name in names[1:]), list(range(1, len(names))))
        self.assertEqual(self.held(), ["shopify"])
        self.assertLessEqual(max(len(fields["Value"]) for fields in self.asked("PutParameter")), 4096)

    def test_a_new_one_that_stops_in_the_middle_leaves_the_old_one_whole(self):
        old, new = {"token": "a" * 9_000}, {"token": "b" * 9_000}
        self.here.secrets.put("shopify", old)
        self.aws.refuse["PutParameter"] = [Wrong(400, "AccessDeniedException", "")]
        with self.assertRaises(PlaceError):
            self.here.secrets.put("shopify", new)
        self.assertEqual(self.here.secrets.get("shopify"), old)
        self.here.secrets.put("shopify", new)
        self.assertEqual(self.here.secrets.get("shopify"), new)

    def test_who_reads_while_it_changes_gets_the_new_one(self):
        secrets, whole = self.here.secrets, self.access.call
        secrets.put("shopify", {"token": "a" * 9_000})

        def changing(service, operation, **fields):
            if len(fields.get("Names", ())) > 1:  # já leu a lista das partes, e elas dão lugar a outras
                self.access.call = whole
                secrets.put("shopify", {"token": "b" * 9_000})
            return whole(service, operation, **fields)
        self.access.call = changing
        self.assertEqual(secrets.get("shopify"), {"token": "b" * 9_000})


class Jobs(OnFakeAws):
    def order(self):
        given = {one["name"]: one["value"] for one in self.asked("RunTask")[0]["overrides"]["containerOverrides"][0]["environment"]}
        self.assertEqual(given["RACKY_NODE"], "hotels")
        return given["RACKY_JOB"]

    def test_a_job_from_start_to_end(self):
        jobs = self.here.jobs
        job = jobs.start("hotels", {"run": 7, "node": "hotels"})
        self.assertEqual(self.asked("RunTask")[0]["taskDefinition"], "racky-x-browser")
        self.assertEqual(self.order(), '{"run":7,"node":"hotels"}')
        self.assertEqual(jobs.state(job), "starting")
        self.aws.tasks[job]["lastStatus"] = "RUNNING"
        self.assertEqual(jobs.state(job), "running")
        self.aws.tasks[job].update(lastStatus="STOPPED", containers=[{"name": "aws-guardduty-agent-1", "exitCode": 137},
                                                                     {"name": "job", "exitCode": 0}])
        self.assertEqual(jobs.state(job), "done")
        self.aws.tasks[job]["containers"] = [{"name": "job"}]  # a imagem não baixou: nem houve código de saída
        self.assertEqual(jobs.state(job), "failed")
        del self.aws.tasks[job]
        self.assertEqual(jobs.state(job), "gone")
        jobs.stop(job)

    def test_a_big_order_goes_through_a_file(self):
        self.here.jobs.start("hotels", {"inputs": "x" * 20_000})
        (key,) = self.aws.objects
        self.assertEqual(json.loads(self.order()), {"racky": {"file": key}})
        self.assertEqual(json.loads(self.aws.objects[key][0]), {"inputs": "x" * 20_000})

    def test_a_run_that_never_stops_repeating_does_not_fill_the_account(self):
        jobs = self.here.jobs
        first, second = jobs.start("hotels", {}), jobs.start("hotels", {})
        self.assertEqual(jobs.running(), [first, second])
        with self.assertRaisesRegex(Unavailable, "2 jobs of this pipeline are still running"):
            jobs.start("hotels", {})
        jobs.stop(first)
        jobs.start("hotels", {})

    def test_no_room_in_the_region_is_tried_later(self):
        self.aws.ecs_RunTask = lambda fields: {"tasks": [], "failures": [{"reason": "Capacity is unavailable at this time"}]}
        with self.assertRaisesRegex(Unavailable, "AWS did not start the job for hotels: Capacity is unavailable"):
            self.here.jobs.start("hotels", {})


if __name__ == "__main__":
    unittest.main()
