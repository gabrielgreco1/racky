"""A conta rodando o que foi publicado: cada função e cada contêiner com o pacote, o ambiente, o papel e o horário que o molde deu.

Na AWS cada função é um processo. Aqui cada uma é um módulo `entry` só dela: o que uma guarda na memória a outra não vê. Com `real=True` é
um processo de verdade, aberto do zip que está no S3, sem nada deste repositório por perto; nesse modo o tempo não pula.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import importlib.util
import io
import json
import logging
import os
import sys
import time
import types
import urllib.parse
import zipfile
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from subprocess import PIPE, Popen, run  # guardados aqui: os testes trocam o `subprocess.run` pela `aws` de mentira
from typing import Any
from unittest import mock

from racky.engine import start, worker
from racky.engine.core import Engine
from racky.http import Client
from racky.places.aws import entry, ports
from tests.fakes.aws.cli import FakeCli
from tests.fakes.aws.server import ACCOUNT, ID, REGION, SECRET, TOKEN, FakeAws, Wrong
from tests.fakes.aws.shapes import LAMBDA, web_event
from tests.fakes.aws.stacks import Rights, Stacks


class Died(BaseException):
    """O programa acabou no meio, por exemplo num `os._exit`. Como na Lambda, nada do motor segura isto."""


class Host:
    """O que a AWS faz sozinha: entrega a fila, toca o relógio, liga contêiner, atende o endereço público e obedece ao freio."""

    def __init__(self, cli: FakeCli, folder: Path, real: bool = False):
        self.cli, self.aws, self.folder, self.real = cli, cli.aws, folder, real
        self.workers = 0  # quantos lotes ao mesmo tempo o freio pediu; 0 é o que o molde diz
        self.codes: list[int] = []   # como terminou cada contêiner
        self.denied: list[str] = []  # o que um papel tentou e não podia: o motor poderia tentar de novo e esconder a falha
        self._open: dict[tuple[str, str], Inside | Process] = {}
        self._minute = int(self.aws.now() // 60)
        self.aws.door = self._door
        self.aws.later = r"/2015-03-31/functions/racky-[\w-]+-(think|judge)/invocations"
        self.aws.functions = {
            r"POST /2015-03-31/functions/racky-[\w-]+-work/invocations": functools.partial(self._asked, "work"),
            r"PUT /2015-03-31/event-source-mappings/[\w-]+": self._change_workers}

    def close(self) -> None:
        for function in self._open.values():
            function.close()

    # O tempo ----------------------------------------------------------------------------------------------------------------------
    def minutes(self, many: int) -> None:
        for _ in range(many):
            self.aws.pass_time(60)
            now, first = int(self.aws.now() // 60), self._minute + 1
            self._minute = now
            for minute in range(first, now + 1):
                self.ring(minute * 60)
            self.settle()

    def ring(self, at: float) -> None:
        """Os horários do molde que tocam neste minuto."""
        made = self.cli.made()
        for id, one in made.resources.items():
            given = made.properties(id) if one["Type"] == "AWS::Scheduler::Schedule" else None
            if given and int(at // 60) % {"rate(1 minute)": 1, "rate(1 day)": 1440}[given["ScheduleExpression"]] == 0:
                self.call(given["Target"]["Arn"].rpartition("-")[2], json.loads(given["Target"]["Input"]))

    def settle(self) -> None:
        """Até não haver mais nada para agora."""
        while self.work() or self.containers():
            pass

    # A fila e os contêineres -------------------------------------------------------------------------------------------------------
    def work(self) -> int:
        """Uma entrega: a AWS esconde o lote, chama a função e apaga o que ela não devolveu como falha."""
        made, names = self.cli.made(), self.aws.names()
        mapping, queue = made.properties("WorkQueue"), made.properties("Queue")
        self._bury(queue["RedrivePolicy"]["maxReceiveCount"])
        held = {"QueueUrl": names["queue"], "MaxNumberOfMessages": mapping["BatchSize"], "VisibilityTimeout": queue["VisibilityTimeout"]}
        got = self.aws.sqs_ReceiveMessage(held).get("Messages", [])
        if got:
            try:
                answer = self.call("work", {"Records": [_record(one) for one in got]})
            except Died:  # a AWS não apaga nada, e o lote volta quando vence o tempo dele
                return len(got)
            failed = {one["itemIdentifier"] for one in answer["batchItemFailures"]}
            for one in got:
                if one["MessageId"] not in failed:
                    self.aws.sqs_DeleteMessage({"QueueUrl": names["queue"], "ReceiptHandle": one["ReceiptHandle"]})
        return len(got)

    def _bury(self, most: int) -> None:
        """O que já foi entregue vezes demais vai para a fila morta."""
        alive, dead = (self.aws.queues[self.aws.names()[name].rpartition("/")[2]] for name in ("queue", "dead"))
        gone = [message for message in alive if message["times"] >= most and message["from"] <= self.aws.now()]
        alive[:] = [message for message in alive if message not in gone]
        dead += gone

    def containers(self) -> int:
        """Roda até o fim cada tarefa que está ligando."""
        waiting = [task for task in self.aws.tasks.values() if task["lastStatus"] == "PROVISIONING"]
        for task in waiting:
            task["lastStatus"] = "RUNNING"
            code = self._container(self.cli.made(), task)
            task.update(lastStatus="STOPPED", containers=[{"name": "job", "exitCode": code}])
            self.codes.append(code)
        return len(waiting)

    def fixes(self) -> int:
        """O que pediram ao pensador e ao juiz sem esperar: a AWS chama cada função uma vez, e um erro dela não volta para ninguém."""
        waiting, self.aws.calls = self.aws.calls, []
        for name, event in waiting:
            with contextlib.suppress(Exception):
                self.call(name.rpartition("-")[2], event)
        return len(waiting)

    def _container(self, made: Stacks, task: Mapping[str, Any]) -> int:
        family = task["taskDefinition"]
        definition = next(made.properties(id) for id, one in made.resources.items() if one["Properties"].get("Family") == family)
        container, = definition["ContainerDefinitions"]
        env = {one["Name"]: one["Value"].replace(f"https://sqs.{REGION}.amazonaws.com", self.aws.url) for one in container["Environment"]}
        env |= {one["name"]: one["value"] for one in task["overrides"]["containerOverrides"][0]["environment"]}
        with self.as_role(made, "job"):
            if self.real:
                return self._program(container["Command"], env)
            function = Inside(self.aws, {**env, **_keys(self.aws)}, self.package(f"racky/{env['RACKY_VERSION']}.zip"))
            try:
                return function.program("node")
            finally:
                function.close()

    def _program(self, command: list[str], env: Mapping[str, str]) -> int:
        """O comando do molde, letra por letra. Só a pasta dele muda: aqui `/tmp` é deste Mac."""
        python, option, text = command
        assert (python, option, text.count('HOME = "/tmp/racky"')) == ("python3", "-c", 1), command[:2]
        text = text.replace('HOME = "/tmp/racky"', f"HOME = {str(self.folder / f'task-{len(self.codes)}')!r}")
        near = {"RACKY_FAKE_AWS": self.aws.url.rpartition(":")[2], "PYTHONPATH": str(Path(__file__).with_name("container")),
                "PYTHONDONTWRITEBYTECODE": "1",  # aquela pasta é deste repositório
                "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "/role", "AWS_ENDPOINT_URL": self.aws.url}
        done = run([sys.executable, option, text], env={**env, **near}, capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise AssertionError(done.stdout + done.stderr)
        return done.returncode

    # As funções ----------------------------------------------------------------------------------------------------------------------
    def call(self, what: str, event: Mapping[str, Any]) -> Any:
        """Uma chamada, com o papel, o ambiente e o pacote da função `what`."""
        made = self.cli.made()
        given = made.properties(what.title())
        key = what, given["Code"]["S3Key"]
        if key not in self._open:
            env = {**made.environment(what.title(), self.aws), **_keys(self.aws), "AWS_REGION": REGION, "_HANDLER": given["Handler"]}
            root = self.package(given["Code"]["S3Key"])
            self._open[key] = Process({**env, "TMPDIR": str(self.folder)}, root) if self.real else Inside(self.aws, env, root)
        with self.as_role(made, what):
            try:
                return self._open[key](json.loads(json.dumps(event)), given["Timeout"])
            except Died:  # a próxima chamada abre outra função, sem nada na memória
                self._open.pop(key).close()
                raise

    @contextlib.contextmanager
    def as_role(self, made: Stacks, what: str) -> Iterator[None]:
        rights, before = Rights(made, f"{what.title()}Role"), self.aws.rights

        def watched(*asked: Any) -> None:
            try:
                rights(*asked)
            except Wrong as error:
                self.denied.append(str(error))
                raise
        watched.lists = rights.lists
        self.aws.rights = watched
        try:
            yield
        finally:
            self.aws.rights = before

    def package(self, key: str) -> Path:
        root = self.folder / key.rpartition("/")[2].removesuffix(".zip")
        if not root.exists():
            zipfile.ZipFile(io.BytesIO(self.aws.objects[key][0])).extractall(root)
        return root

    def alarm(self, what: str) -> None:
        """O CloudWatch chama direto a função que o alarme do molde diz."""
        given = self.cli.made().properties(what)
        action, = given["AlarmActions"]
        state = {"value": "ALARM", "reason": "Threshold Crossed", "timestamp": "2026-12-24T12:36:15.490+0000"}
        self.call(action.rpartition("-")[2], {
            "source": "aws.cloudwatch", "accountId": ACCOUNT, "region": REGION, "time": state["timestamp"],
            "alarmArn": f"arn:aws:cloudwatch:{REGION}:{ACCOUNT}:alarm:{given['AlarmName']}",
            "alarmData": {"alarmName": given["AlarmName"], "state": state, "previousState": {**state, "value": "OK"}}})

    def _asked(self, what: str, event: Mapping[str, Any]) -> tuple:
        """Quem pediu foi o Racky, com o login da pessoa. Um erro da função volta com status 200 e um cabeçalho."""
        try:
            return 200, self.call(what, event)
        except Exception as error:
            return 200, {"errorType": type(error).__name__, "errorMessage": str(error)}, {"x-amz-function-error": "Unhandled"}

    def _door(self, method: str, target: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, str], bytes]:
        answer = self.call("receive", web_event(method, target, headers, body))
        return answer["statusCode"], answer["headers"], base64.b64decode(answer["body"])

    def _change_workers(self, fields: Mapping[str, Any]) -> tuple[int, Any]:
        assert set(fields) == {"ScalingConfig"}, fields  # `Enabled` pararia a fila
        self.workers = fields["ScalingConfig"]["MaximumConcurrency"]
        assert 2 <= self.workers <= 1000, fields
        return 202, fields


@contextlib.contextmanager
def nothing_leaves(aws: FakeAws, elsewhere: Mapping[str, str] = types.MappingProxyType({})) -> Iterator[None]:
    """O que ia para a AWS vem para a daqui, com o nome que foi assinado. `elsewhere` diz quem responde por outros endereços de fora, e
    qualquer um que falte ali é erro do teste."""
    real = Client._connection

    def connection(client: Client, parts: urllib.parse.SplitResult, timeout: float) -> tuple[Any, bool]:
        there = aws.url if (parts.hostname or "").endswith(".amazonaws.com") else elsewhere.get(parts.hostname or "")
        if there:
            parts = urllib.parse.urlsplit(there)
        assert parts.hostname == "127.0.0.1", f"unexpected call to {parts.hostname}"
        return real(client, parts, timeout)
    with mock.patch.object(Client, "_connection", connection):
        yield


class Inside:
    """Uma função neste mesmo processo, no relógio da AWS de mentira."""

    def __init__(self, aws: FakeAws, env: Mapping[str, str], root: Path):
        self._aws, self._env = aws, env
        found = importlib.util.spec_from_file_location("racky.places.aws.entry", entry.__file__)
        self._module = importlib.util.module_from_spec(found)
        with mock.patch.dict(os.environ, env, clear=True):
            found.loader.exec_module(self._module)
        now = aws.now
        vars(self._module).update(
            ROOT=root, ports=types.SimpleNamespace(place=functools.partial(ports.place, now=now), FixFiles=ports.FixFiles),
            time=types.SimpleNamespace(time=now, strftime=time.strftime, gmtime=time.gmtime))

    def __call__(self, event: Any, timeout: int) -> Any:
        context = types.SimpleNamespace(get_remaining_time_in_millis=lambda: timeout * 1000)
        with self._here():
            answer = getattr(self._module, self._env["_HANDLER"].rpartition(".")[2])(event, context)
        return json.loads(json.dumps(answer))

    def program(self, do: str) -> int:
        """`python -m racky.places.aws.entry <do>`, com o registro mudo: quem o confere é `test_aws_entry.py`."""
        with self._here(), mock.patch.object(logging.getLogger(), "handlers", [logging.NullHandler()]):
            return self._module.main(do)

    def close(self) -> None:
        with self._here():
            for part in ("_engine", "_access"):
                if getattr(self._module, part).cache_info().currsize:
                    getattr(self._module, part)().close()

    @contextlib.contextmanager
    def _here(self) -> Iterator[None]:
        clock = types.SimpleNamespace(time=self._aws.now, sleep=self._aws.pass_time, monotonic=time.monotonic)
        with mock.patch.dict(os.environ, self._env, clear=True), mock.patch.object(worker, "time", clock), \
                mock.patch.object(start, "Engine", functools.partial(Engine, now=self._aws.now)), mock.patch.object(os, "_exit", _die), \
                mock.patch.object(worker, "explain", functools.partial(_explain, worker.explain)):
            yield


class Process:
    """Uma função como a Lambda a abre: outro processo, na pasta do pacote, só com o ambiente que o molde deu e um disco que acaba com o teste."""

    def __init__(self, env: Mapping[str, str], root: Path):
        self._run = Popen([sys.executable, "-c", LAMBDA], cwd=root, env=dict(env), stdin=PIPE, stdout=PIPE, text=True)

    def __call__(self, event: Any, timeout: int) -> Any:
        self._run.stdin.write(json.dumps(event) + "\n")
        self._run.stdin.flush()
        answer = self._run.stdout.readline()
        if not answer:
            raise Died(self._run.wait())
        return json.loads(answer)

    def close(self) -> None:
        self._run.communicate(timeout=20)


def _die(code: int) -> None:
    raise Died(code)


def _explain(real: Callable[..., Any], error: BaseException, *rest: Any) -> Any:
    """O motor anota o erro de um passo, menos este: quem morreu não anota nada."""
    if isinstance(error, Died):
        raise error
    return real(error, *rest)


def _keys(aws: FakeAws) -> dict[str, str]:
    return {"AWS_ACCESS_KEY_ID": ID, "AWS_SECRET_ACCESS_KEY": SECRET, "AWS_SESSION_TOKEN": TOKEN, "AWS_ENDPOINT_URL": aws.url}


def _record(one: Mapping[str, Any]) -> dict[str, Any]:
    """Uma mensagem no formato que a Lambda entrega."""
    return {"messageId": one["MessageId"], "receiptHandle": one["ReceiptHandle"], "body": one["Body"],
            "messageAttributes": {}, "md5OfBody": "e4e6",
            "attributes": {**one["Attributes"], "SentTimestamp": "1545082649183", "SenderId": "AIDAIENQZJOLO23YVJ4VO",
                           "ApproximateFirstReceiveTimestamp": "1545082649185"},
            "eventSource": "aws:sqs", "eventSourceARN": f"arn:aws:sqs:{REGION}:{ACCOUNT}:work", "awsRegion": REGION}
