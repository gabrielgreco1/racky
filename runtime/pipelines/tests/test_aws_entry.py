"""O que a AWS chama, com os pedidos no formato exato que ela manda. O motor aqui é um pequeno de mentira; o de verdade está em
`test_aws_engine.py`."""

import base64
import contextlib
import functools
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from racky.engine.kit import GRACE
from racky.http import Request
from racky.places.aws import boot, entry
from racky.places.aws.sign import Keys, sign
from racky.ports import PlaceError, Unavailable
from tests.fakes.aws import shop
from tests.fakes.aws.server import ACCOUNT, ID, REGION, SECRET, TOKEN, FakeAws, Wrong

ALARMS = "racky-shop-orders-money,racky-shop-orders-flood"
URL, BELT = r"PUT /2021-10-31/functions/racky-x-receive/url", r"PUT /2015-03-31/event-source-mappings/[0-9-]+"


class Engine:
    """Faz com as mensagens o que o de verdade promete: cada uma termina em `ack` ou `retry`, ou o motor para no meio."""

    def __init__(self, place, pipeline, code):
        self.place, self.pipeline = place, pipeline
        self.asked, self.worked, self.jobs, self.paused = [], [], [], []
        self.ticks = 0

    def receive(self, request):
        self.asked.append(request)
        return types.SimpleNamespace(status=202, headers={"content-type": "text/plain"}, body=b"\x00ok")

    def work(self, messages, deadline):
        self.deadline = deadline
        for message in messages:
            self.worked.append((message.body, message.deliveries))
            if message.body["do"] == "fail":
                raise RuntimeError("a broken step")
            if message.body["do"] == "die":
                raise SystemExit
            if message.body["do"] == "again":
                self.place.queue.retry(message, message.body["in"])
            elif message.body["do"] != "forget":
                self.place.queue.ack(message)

    def tick(self):
        self.ticks += 1
        return {"started": {1, 2}}  # nada do que o motor devolve precisa caber em JSON

    def job(self, payload):
        if payload["node"] == "broken":
            raise RuntimeError("the site changed")
        self.jobs.append(payload)

    def pause(self, on):
        self.paused.append(on)


class Context:
    """O que a Lambda passa junto: aqui, só o relógio dela."""

    def get_remaining_time_in_millis(self):
        return 100_000


class OnAws(unittest.TestCase):
    """O código como ele fica na função: ambiente, pasta e credencial, com uma AWS de mentira do outro lado."""

    def setUp(self):
        self.aws = self.enterContext(FakeAws())
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pipeline = shop.folder(folder / "pipeline", limits={"events_per_day": 5})
        env = {"AWS_REGION": REGION, "AWS_ACCESS_KEY_ID": ID, "AWS_SECRET_ACCESS_KEY": SECRET, "AWS_SESSION_TOKEN": TOKEN,
               "AWS_ENDPOINT_URL": self.aws.url, "RACKY_PLACE": "aws", "RACKY_PIPELINE": "shop-orders", "RACKY_VERSION": "abc123",
               "RACKY_ALARMS": ALARMS, **{f"RACKY_{name.upper()}": value for name, value in self.aws.names().items()}}
        self.enterContext(mock.patch.dict(os.environ, env))
        self.enterContext(mock.patch.object(entry, "Engine", Engine))
        self.enterContext(mock.patch.object(entry, "ROOT", folder))
        self.enterContext(mock.patch.object(entry.ports, "place", functools.partial(entry.ports.place, now=self.aws.now)))
        self.folder = folder
        kept = (entry._names, entry._access, entry._pipeline, entry._place, entry._engine, entry._day)
        self.addCleanup(lambda: [one.cache_clear() for one in kept])
        self.addCleanup(lambda: entry._access().close())
        for operation in (URL, BELT):
            self.aws.functions[operation] = lambda fields: (202, fields)

    def asked(self, operation):
        return [fields for name, fields in self.aws.seen if name == operation]

    @property
    def engine(self):
        return entry._engine()


class Receive(OnAws):
    def event(self, **changes):
        return {
            "version": "2.0", "routeKey": "$default", "rawPath": "/in/shop/k%C3%A9y", "rawQueryString": "topic=orders%2Fcreate&empty=",
            "cookies": ["a=1"], "headers": {"x-shop-token": "t", "content-type": "application/json", "x-forwarded-for": "203.0.113.7"},
            "queryStringParameters": {"topic": "orders/create", "empty": ""},
            "requestContext": {
                "accountId": "anonymous", "apiId": "abc", "authentication": None, "authorizer": None,
                "domainName": "abc.lambda-url.us-east-1.on.aws", "domainPrefix": "abc",
                "http": {"method": "POST", "path": "/in/shop/kéy", "protocol": "HTTP/1.1", "sourceIp": "203.0.113.7", "userAgent": "Shop"},
                "requestId": "id", "routeKey": "$default", "stage": "$default", "time": "12/Mar/2020:19:03:58 +0000",
                "timeEpoch": 1583348638390},
            "body": '{"id": 1, "name": "Zoë"}', "pathParameters": None, "isBase64Encoded": False, "stageVariables": None, **changes}

    def test_the_engine_gets_what_the_app_sent(self):
        answer = entry.receive(self.event(), Context())
        asked = self.engine.asked[0]
        self.assertEqual((asked.method, asked.path, asked.query), ("POST", "/in/shop/k%C3%A9y", {"topic": "orders/create", "empty": ""}))
        self.assertEqual((asked.headers["x-shop-token"], asked.body), ("t", '{"id": 1, "name": "Zoë"}'.encode()))
        self.assertEqual(answer, {"statusCode": 202, "headers": {"content-type": "text/plain"}, "isBase64Encoded": True,
                                  "body": base64.b64encode(b"\x00ok").decode()})
        json.dumps(answer)

    def test_bytes_and_no_body_at_all(self):
        entry.receive(self.event(body=base64.b64encode(b"\xff\x00").decode(), isBase64Encoded=True), Context())
        empty = self.event()
        del empty["body"]
        entry.receive(empty, Context())
        self.assertEqual([asked.body for asked in self.engine.asked], [b"\xff\x00", b""])


class Work(OnAws):
    def give(self, *bodies, times=1):
        """Entrega como a Lambda: um lote com o que a fila escondeu para ela. Devolve quem o código disse que falhou, pelo que ele pediu."""
        self.engine.place.queue.send(bodies)
        return self.deliver(times)

    def deliver(self, times=1):
        queue = self.aws.names()["queue"]
        for message in self.aws.queues["work"]:
            message["times"] = max(message["times"], times - 1)
        got = self.aws.sqs_ReceiveMessage({"QueueUrl": queue, "MaxNumberOfMessages": 10, "VisibilityTimeout": 1080}).get("Messages", [])
        self.aws.seen.clear()
        records = [{
            "messageId": one["MessageId"], "receiptHandle": one["ReceiptHandle"], "body": one["Body"],
            "messageAttributes": {}, "md5OfBody": "e4e6",
            "attributes": {"ApproximateReceiveCount": one["Attributes"]["ApproximateReceiveCount"], "SentTimestamp": "1545082649183",
                           "SenderId": "AIDAIENQZJOLO23YVJ4VO", "ApproximateFirstReceiveTimestamp": "1545082649185"},
            "eventSource": "aws:sqs", "eventSourceARN": f"arn:aws:sqs:{REGION}:{ACCOUNT}:work", "awsRegion": REGION} for one in got]
        self.answer = entry.work({"Records": records}, Context())
        json.dumps(self.answer)
        failed = {one["itemIdentifier"] for one in self.answer["batchItemFailures"]}
        for one in got:  # a Lambda apaga da fila o que não voltou como falha
            if one["MessageId"] not in failed:
                self.aws.sqs_DeleteMessage({"QueueUrl": queue, "ReceiptHandle": one["ReceiptHandle"]})
        return [json.loads(one["body"]) for one in records if one["messageId"] in failed]

    def waits(self):
        """Em quantos segundos cada mensagem que ficou volta a aparecer."""
        return [round(message["from"] - self.aws.now()) for message in self.aws.queues["work"]]

    def test_what_is_done_leaves_the_queue_and_the_rest_comes_back_when_the_engine_said(self):
        left = self.give({"do": "ok"}, {"do": "again", "in": 240}, {"do": "ok"})
        self.assertEqual(left, [{"do": "again", "in": 240}])
        self.assertEqual(self.waits(), [240])
        self.assertAlmostEqual(self.engine.deadline, self.aws.now() + 90, delta=2)
        self.assertEqual(self.asked("DeleteMessage"), [])  # quem apaga é a própria Lambda

    def test_a_message_nobody_answered_waits_more_each_time(self):
        self.give({"do": "forget"})
        self.assertEqual(self.waits(), [30])
        self.aws.pass_time(31)
        self.deliver(times=4)
        self.assertEqual(self.waits(), [240])

    def test_an_error_in_the_middle_keeps_what_was_done(self):
        with self.assertLogs(level="ERROR") as said:
            left = self.give({"do": "ok"}, {"do": "fail"}, {"do": "ok", "n": 3})
        self.assertEqual(left, [{"do": "fail"}, {"do": "ok", "n": 3}])
        self.assertIn("a broken step", said.output[0])

    def test_what_a_dead_function_held_comes_back_right_after_its_time(self):
        """E não no fim do prazo da fila, que é seis vezes maior. Antes disso as fichas do motor ainda são de quem morreu."""
        with self.assertRaises(SystemExit):
            self.give({"do": "ok"}, {"do": "die"})
        self.assertEqual(self.waits(), [130, 130])
        self.assertGreater(entry.AFTER, GRACE - entry.SPARE)

    def test_a_long_wait_is_not_shown_to_the_engine_before_its_time(self):
        self.engine.place.queue.send([{"do": "ok"}], delay=3600)
        self.aws.pass_time(901)  # a SQS só atrasa 15 minutos; o resto da espera é nosso
        self.assertEqual(len(self.deliver()), 1)
        self.assertEqual(self.engine.worked, [])
        self.assertAlmostEqual(self.waits()[0], 3600 - 901, delta=2)

    def test_over_the_limit_of_the_day_everything_waits_for_midnight(self):
        with mock.patch.object(entry.Day, "wait", side_effect=[5000, 5000]):
            left = self.give({"do": "ok"}, {"do": "ok"})
            entry.work({"racky": "tick"}, Context())
        self.assertEqual((len(left), self.waits(), self.engine.worked, self.engine.ticks), (2, [5000, 5000], [], 0))

    def test_the_limit_counts_messages_and_the_next_day_starts_from_zero(self):
        now = [86400 * 100 + 80_000]
        day = entry.Day(self.engine.place.state, 5, lambda: now[0])
        self.assertEqual((day.wait(5), day.wait()), (0, 0))
        with self.assertLogs(level="ERROR") as said:
            self.assertEqual((day.wait(2), day.wait(1), day.wait()), (6400, 6400, 6400))
        self.assertEqual(len(said.output), 1)  # avisa quem passou do teto, não todos os que vêm depois
        self.assertIn("reached its limit of 5 events", said.output[0])
        now[0] += 6400
        self.assertEqual(day.wait(3), 0)

    def test_the_clock(self):
        self.assertIsNone(entry.work({"racky": "tick"}, Context()))
        self.assertEqual(self.engine.ticks, 1)

    def test_the_check_reads_everything_the_engine_uses(self):
        self.engine.place.secrets.put("shop-acme", shop.CONNECTIONS["shop-acme"])
        self.aws.seen.clear()
        self.assertEqual(entry.work({"racky": "check"}, Context()), {"version": "abc123", "missing": ["sheet-acme"]})
        self.assertLessEqual({"GetItem", "ListObjects", "GetQueueAttributes", "GetParameter"}, {name for name, _ in self.aws.seen})
        self.aws.refuse["GetItem"] = [Wrong(400, "AccessDeniedException", "not authorized to perform dynamodb:GetItem")]
        with self.assertRaisesRegex(PlaceError, "not authorized"):
            entry.work({"racky": "check"}, Context())


class Brake(OnAws):
    def alarm(self, name):
        state = {"value": "ALARM", "reason": "Threshold Crossed", "timestamp": "2023-08-04T12:36:15.490+0000"}
        data = {"alarmName": name, "state": state, "previousState": {**state, "value": "OK"}, "configuration": {"metrics": []}}
        return {"source": "aws.cloudwatch", "alarmArn": f"arn:aws:cloudwatch:{REGION}:{ACCOUNT}:alarm:{name}", "accountId": ACCOUNT,
                "time": "2023-08-04T12:36:15.490+0000", "region": REGION, "alarmData": data}

    def switches(self):
        return [fields for name, fields in self.aws.seen if name.startswith("PUT /")]

    def test_a_flood_closes_the_door_and_nothing_else(self):
        with self.assertLogs(level="ERROR") as said:
            entry.brake(self.alarm("racky-shop-orders-flood"), Context())
        self.assertEqual(self.switches(), [{"AuthType": "AWS_IAM"}])
        self.assertIsNone(entry._place().state.get("meta", "paused"))
        self.assertIn("too many calls came in. Threshold Crossed", said.output[0])

    def test_money_stops_the_work_even_with_a_broken_engine(self):
        job = entry._place().jobs.start("hotels", {"run": 1})
        with mock.patch.object(entry, "Engine", side_effect=RuntimeError("cannot start")), self.assertLogs(level="ERROR"):
            entry.brake(self.alarm("racky-shop-orders-money"), Context())
        self.assertEqual(self.switches(), [{"Enabled": False}])
        self.assertEqual(self.aws.tasks[job]["lastStatus"], "STOPPED")
        self.assertEqual(entry._place().state.get("meta", "paused").data["why"], "cost")

    def test_one_part_that_fails_does_not_leave_the_others_on(self):
        self.aws.functions[BELT] = lambda fields: (409, {"Message": "in use"}, {"x-amzn-errortype": "ResourceInUseException"})
        with self.assertLogs(level="ERROR"), self.assertRaisesRegex(PlaceError, "UpdateEventSourceMapping: in use"):
            entry.brake(self.alarm("racky-shop-orders-money"), Context())  # a AWS chama de novo quem lança
        self.assertIsNotNone(entry._place().state.get("meta", "paused"))

    def test_a_person_pauses_and_resumes(self):
        entry.brake({"racky": "pause", "on": True}, Context())
        self.assertEqual((self.engine.paused, self.switches()), ([True], []))  # a fila segue ligada: é o motor que guarda o que chega
        entry.brake({"racky": "pause", "on": False}, Context())
        self.assertEqual(self.engine.paused, [True, False])
        self.assertEqual(self.switches(), [{"Enabled": True}, {"AuthType": "NONE"}])

    def test_the_alarms_start_again_once_a_day_but_not_right_after_a_resume(self):
        entry.brake({"racky": "arm"}, Context())
        self.assertEqual([one["AlarmName"] for one in self.asked("SetAlarmState")], ALARMS.split(","))
        self.assertEqual({one["StateValue"] for one in self.asked("SetAlarmState")}, {"OK"})
        self.aws.seen.clear()
        entry.brake({"racky": "pause", "on": False}, Context())
        entry.brake({"racky": "arm"}, Context())
        self.assertEqual(self.asked("SetAlarmState"), [])


class Job(OnAws):
    @contextlib.contextmanager
    def container(self, **env):
        """Um contêiner novo, com o registro ainda por montar. Entrega as linhas que ele escreve."""
        root, lines = logging.getLogger(), []
        with mock.patch.dict(os.environ, env), mock.patch.object(root, "handlers", []), contextlib.redirect_stdout(io.StringIO()) as out:
            yield lines
        lines += [json.loads(line) for line in out.getvalue().splitlines()]

    def run_node(self, node, payload):
        with self.container(RACKY_NODE=node, RACKY_JOB=json.dumps(payload)) as lines:
            code = entry.main("node")
        return code, lines

    def test_the_node_gets_its_input(self):
        self.assertEqual(self.run_node("hotels", {"node": "hotels", "run": 7}), (0, []))
        self.engine.place.files.put("queue/job-1.json", b'{"node": "hotels", "big": true}')
        self.assertEqual(self.run_node("hotels", {"racky": {"file": "queue/job-1.json"}}), (0, []))
        self.assertEqual(self.engine.jobs, [{"node": "hotels", "run": 7}, {"node": "hotels", "big": True}])

    def test_an_error_is_one_line_the_mac_can_read(self):
        code, (line,) = self.run_node("broken", {"node": "broken"})
        self.assertEqual((code, line["level"], line["errorType"], line["errorMessage"]), (1, "ERROR", "RuntimeError", "the site changed"))
        self.assertIn("broken stopped on an error", line["message"])
        self.assertIn("Traceback (most recent call last):", line["stackTrace"])
        _, (line,) = self.run_node("hotels", {"racky": {"file": "queue/gone.json"}})
        self.assertEqual(line["errorType"], Unavailable.__name__)

    def supervise(self, code, seconds=20.0):
        """O contêiner inteiro, com um filho que faz `code` no lugar do trabalho."""
        inner = self.folder / "racky/places/aws"
        inner.mkdir(parents=True)
        (inner / "entry.py").write_text(f"import os, signal, sys, time\nassert sys.argv[1:] == ['node']\n{code}\n")
        for package in (inner, inner.parent, inner.parent.parent):
            (package / "__init__.py").touch()
        node = types.SimpleNamespace(node=lambda id: types.SimpleNamespace(timeout=seconds))
        with self.container(RACKY_NODE="hotels") as lines, mock.patch.object(entry, "SPARE", 0), \
                mock.patch.object(entry, "_pipeline", lambda: node):
            code = entry.main("job")
        return code, [line.get("errorType") for line in lines]

    def test_a_job_that_ends_says_how(self):
        self.assertEqual(self.supervise("sys.exit(0)"), (0, []))

    def test_a_job_that_hangs_is_stopped(self):
        self.assertEqual(self.supervise("time.sleep(60)", 0.5), (124, ["Timeout"]))

    def test_a_job_without_memory_has_a_name(self):
        self.assertEqual(self.supervise("os.kill(os.getpid(), signal.SIGKILL)"), (9, ["OutOfMemory"]))

    def test_a_job_that_crashes_has_a_name(self):
        self.assertEqual(self.supervise("os.kill(os.getpid(), signal.SIGABRT)"), (6, ["Crash"]))


class Boot(OnAws):
    """O primeiro programa do contêiner, que ainda não tem nenhum arquivo nosso."""

    def test_the_signature_is_the_same_as_ours(self):
        host, path, now = "data.s3.us-east-1.amazonaws.com", "/code/abc-aws.zip", 1_700_000_000
        ours = Request("GET", f"https://{host}{path}", {}, b"")
        sign(ours, Keys(ID, SECRET, TOKEN), "s3", REGION, now)
        theirs = boot.signed(host, path, REGION, {"AccessKeyId": ID, "SecretAccessKey": SECRET, "Token": TOKEN}, now)
        self.assertEqual({name.lower(): value for name, value in ours.headers.items()}, theirs)

    def start(self, **env):
        """Troca só o caminho até o S3 e o papel, que aqui moram neste Mac, e o trabalho em si."""
        whole = boot.urllib.request.urlopen

        def open_here(request, timeout):
            if isinstance(request, str):
                return io.BytesIO(json.dumps({"AccessKeyId": ID, "SecretAccessKey": SECRET, "Token": TOKEN}).encode())
            here = boot.urllib.request.Request(self.aws.url + request.selector, headers=dict(request.header_items()))
            return whole(here, timeout=timeout)
        self.addCleanup(os.chdir, os.getcwd())
        self.enterContext(mock.patch.object(sys, "path", list(sys.path)))
        with mock.patch.dict(os.environ, AWS_CONTAINER_CREDENTIALS_RELATIVE_URI="/role", **env), \
                mock.patch.object(boot, "HOME", str(self.folder / "home")), mock.patch.object(boot.urllib.request, "urlopen", open_here), \
                mock.patch.object(boot.time, "sleep"), mock.patch.object(boot.subprocess, "run") as ran, \
                mock.patch.object(entry, "main", return_value=3) as worked:
            self.assertEqual(boot.main(), 3)
        worked.assert_called_once_with("job")
        self.assertEqual((sys.path[0], os.path.realpath(os.getcwd())), (str(self.folder / "home"), os.path.realpath(self.folder / "home")))
        return [call.args[0] for call in ran.mock_calls]

    def test_it_brings_the_code_and_becomes_the_job(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("pipeline/pipeline.json", "{}")
        self.aws.objects["code/abc123-aws.zip"] = (out.getvalue(), 0, {})
        self.aws.refuse["GetObject"] = [Wrong(503, "SlowDown")]  # a primeira vez falha
        self.assertEqual(self.start(), [])
        self.assertEqual((self.folder / "home/pipeline/pipeline.json").read_text(), "{}")
        installed, = self.start(RACKY_PLAYWRIGHT="1.66.0")
        self.assertEqual(installed[1:4] + installed[-1:], ["-m", "pip", "install", "playwright==1.66.0"])

    def test_what_goes_in_the_command_of_the_task_runs_alone(self):
        from racky.places.aws import template
        done = subprocess.run([sys.executable, "-I", "-c", template.boot()], capture_output=True, text=True, timeout=30, env={})
        self.assertEqual(done.returncode, 1)
        line = json.loads(done.stdout)
        self.assertEqual((line["level"], line["errorType"]), ("ERROR", "KeyError"))


if __name__ == "__main__":
    unittest.main()
