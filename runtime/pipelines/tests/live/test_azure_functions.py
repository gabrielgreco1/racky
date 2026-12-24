"""Os testes do motor outra vez, com o programa da Microsoft que abre e chama as funções no lugar do de mentira.

São dois pacotes oficiais: `azure-functions`, que vai no que publicamos, e `azure-functions-runtime`, que o Azure roda do lado dele e é
quem recusa uma função mal declarada. O servidor que conversa com eles não está aqui: as mensagens dele são montadas à mão, com os mesmos
campos.

    uv pip install --target /tmp/functions --python python3.14 --only-binary :all: azure-functions==2.4.0 azure-functions-runtime==1.3.0
    PYTHONPATH=/tmp/functions python3.14 -m unittest tests.live.test_azure_functions
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import types
import unittest
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any
from unittest import mock

from racky.places.azure import entry, planner
from tests import test_azure_engine as engine
from tests.fakes.azure import functions, shop

HERE = all(importlib.util.find_spec(name) for name in ("azure", "azure_functions_runtime"))


class Message(types.SimpleNamespace):
    """Uma mensagem do protocolo das Functions. Quando só um campo pode estar preenchido, é o primeiro."""

    def WhichOneof(self, _: str) -> str | None: return next(iter(vars(self)), None)


class BindingInfo(Message):
    undefined, out, inout = 0, 1, 2


class StatusResult(Message):
    Failure, Success = 0, 1


PROTOS = types.SimpleNamespace(BindingInfo=BindingInfo, StatusResult=StatusResult, **dict.fromkeys((
    "FunctionMetadataResponse", "InvocationResponse", "RpcException", "RpcFunctionMetadata", "RpcHttp", "TypedData", "WorkerInitResponse",
    "WorkerMetadata"), Message))


class Worker:
    """Um processo do Azure com o app publicado em `folder`. Tem as mesmas portas que `entry.Doors`."""

    def __init__(self, folder: Path, runner: asyncio.Runner):
        import azure_functions_runtime as runtime
        self._runtime, self._runner = runtime, runner
        sys.modules.pop("function_app", None)
        with mock.patch.object(sys, "path", [str(folder), *sys.path]):
            self._ask(runtime.worker_init_request, worker_init_request=Message(capabilities={}, function_app_directory=str(folder)))
        self.found = {one.name: one for one in self._ask(runtime.functions_metadata_request).function_metadata_results}

    def bindings(self, name: str) -> list[dict[str, Any]]:
        return [json.loads(one) for one in self.found[name].raw_bindings]

    def receive(self, request: functions.HttpRequest) -> tuple[int, Mapping[str, str], bytes]:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request.url).query))
        given = Message(method=request.method, url=request.url, headers=request.headers, query=query, params={},
                        body=Message(bytes=request.body))
        said = self._call("receive", Message(http=given)).return_value.http
        return int(said.status_code), said.headers, said.body.bytes

    def work(self, message: functions.QueueMessage) -> None:
        about = {"Id": Message(string=message.id), "DequeueCount": Message(json=str(message.dequeue_count))}
        self._call("work", Message(string=message.body.decode()), about)

    def clock(self) -> None:
        self._call("clock", Message(json='{"Schedule": {"AdjustForDST": true}, "ScheduleStatus": null, "IsPastDue": false}'))

    def _call(self, name: str, data: Message, about: Mapping[str, Message] = MappingProxyType({})) -> Message:
        trigger = next(one["name"] for one in self.bindings(name) if one["type"].endswith("Trigger"))
        return self._ask(self._runtime.invocation_request, invocation_request=Message(
            invocation_id="1", function_id=self.found[name].function_id, trigger_metadata=about,
            input_data=[Message(data=data, name=trigger)],
            trace_context=Message(trace_parent="", trace_state="", attributes={}),
            retry_context=Message(retry_count=0, max_retry_count=0, exception=None)))

    def _ask(self, handler: Any, **request: Message) -> Message:
        said = self._runner.run(handler(Message(request=Message(**request), properties={"host": "127.0.0.1", "protos": PROTOS})))
        if said.result.status != StatusResult.Success:
            raise AssertionError(said.result.exception.stack_trace)
        return said


class Host(functions.Host):
    """Abre cada publicação como o Azure: pelo `function_app.py` dela, que monta as próprias portas."""

    def start(self, at: Path, env: Mapping[str, str]) -> Any:
        opened: list[entry.Doors] = []

        def doors(pipeline: Any, make: Any = entry.Doors) -> entry.Doors:
            opened.append(make(pipeline, env, self.cloud.now))
            return opened[-1]
        with mock.patch.object(entry, "ROOT", at), mock.patch.object(entry, "Doors", doors), mock.patch.dict(os.environ, env):
            worker = Worker(at, self.runner)
        worker._engines = opened[0]._engines
        return worker


class Real(engine.Running):
    def setUp(self):
        super().setUp()
        self.host = Host(self.cloud, self.root / "host")
        self.host.runner = self.enterContext(asyncio.Runner())


@unittest.skipUnless(HERE, "needs the two official packages: see the top of this file")
class Live(Real, engine.Live):
    def test_what_azure_reads_in_the_app(self):
        self.start()
        self.assertEqual({name: self.host.doors.bindings(name) for name in self.host.doors.found}, {
            "receive": [{"direction": "IN", "type": "httpTrigger", "name": "req", "authLevel": "ANONYMOUS", "route": "in/{source}/{key}",
                         "methods": ["GET", "HEAD", "POST", "PUT"]}, {"direction": "OUT", "type": "http", "name": "$return"}],
            "work": [{"direction": "IN", "type": "queueTrigger", "name": "message", "queueName": "work",
                      "connection": "AzureWebJobsStorage"}],
            "clock": [{"direction": "IN", "type": "timerTrigger", "name": "timer", "schedule": "0 * * * * *", "useMonitor": False}]})

    def test_it_is_the_version_we_publish(self):
        import azure.functions
        self.assertIn(f"azure-functions=={azure.functions.__version__}".encode(), planner.LANGUAGE.splitlines())


@unittest.skipUnless(HERE, "needs the two official packages: see the top of this file")
class Scheduled(Real, engine.Scheduled):
    def test_no_public_function_when_no_app_sends_events(self):
        self.start(**shop.SCHEDULED)
        self.assertEqual(sorted(self.host.doors.found), ["clock", "work"])


if __name__ == "__main__":
    unittest.main()
