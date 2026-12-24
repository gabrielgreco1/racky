"""O moto com o que falta nele para um pipeline nosso rodar. Quem o abre é `live.py`, num Python separado, nunca no dos testes.

O moto usaria o Docker para rodar uma função, e o CloudFormation dele não cria endereço de função nem alarme. Aqui a função é um processo
aberto do zip que subiu, com o ambiente do molde; o endereço é um servidor que a chama; e o alarme é uma peça que só tem nome.
"""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from moto.awslambda.models import LambdaFunction, lambda_backends
from moto.cloudformation.models import ChangeSet
from moto.cloudformation.parsing import OutputMap
from moto.core.common_models import CloudFormationModel
from moto.core.responses import ActionResult, BaseResponse
from moto.s3.responses import S3Response
from moto.server import main

sys.dont_write_bytecode = True  # a pasta a seguir é deste repositório
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from tests.fakes.aws.shapes import LAMBDA, web_event  # noqa: E402


def run(function: LambdaFunction, event: Any = None) -> tuple[str, bool, str]:
    """A resposta, se ela parou num erro, e o que ela escreveu."""
    env = {**function.environment_vars, "_HANDLER": function.handler, "AWS_REGION": function.region, "AWS_ACCESS_KEY_ID": "role",
           "AWS_SECRET_ACCESS_KEY": "role", "AWS_SESSION_TOKEN": "role", "AWS_ENDPOINT_URL": f"http://127.0.0.1:{os.environ['MOTO_PORT']}"}
    with tempfile.TemporaryDirectory(prefix="racky-function-") as root:
        zipfile.ZipFile(io.BytesIO(function.code_bytes)).extractall(root)
        done = subprocess.run([sys.executable, "-c", LAMBDA], cwd=root, env=env, input=json.dumps(event) + "\n", capture_output=True,
                              text=True, timeout=60)
    sys.stderr.write(done.stderr)
    if done.returncode:
        return json.dumps({"errorType": "Unhandled", "errorMessage": done.stderr.splitlines()[-1]}), True, done.stderr
    return done.stdout.strip(), False, done.stderr


def apply(change: ChangeSet) -> None:
    """O moto esquece as saídas de uma pilha que nasceu de um change set."""
    stack = change.stack
    stack.resource_map.update(change.template_dict, change.parameters)
    stack.output_map = OutputMap(stack.resource_map, change.template_dict, stack.stack_id)


def listed(response: S3Response, result: ActionResult) -> Any:
    """O moto esquece a região na lista de buckets."""
    for bucket in result.result.get("Buckets", ()) if isinstance(result.result, dict) else ():
        bucket["BucketRegion"] = response.region
    return BaseResponse.serialized(response, result)


LambdaFunction._invoke_lambda, ChangeSet.apply, S3Response.serialized = run, apply, listed


class Fixed:
    """O que é igual nas duas peças: nascem do molde e nenhuma troca as muda."""

    @classmethod
    def has_cfn_attr(cls, attr: str) -> bool:
        return True

    @classmethod
    def update_from_cloudformation_json(cls, original_resource: Any, *_: Any, **__: Any) -> Any:
        return original_resource


class Alarm(Fixed, CloudFormationModel):
    __module__ = "moto.cloudwatch"  # é pelo nome do módulo que o moto sabe de que serviço a peça é

    def __init__(self, name: str, account: str, region: str):
        self.physical_resource_id, self._arn = name, f"arn:aws:cloudwatch:{region}:{account}:alarm:{name}"

    def get_cfn_attribute(self, _: str) -> str:
        return self._arn

    @staticmethod
    def cloudformation_name_type() -> str:
        return "AlarmName"

    @staticmethod
    def cloudformation_type() -> str:
        return "AWS::CloudWatch::Alarm"

    @classmethod
    def create_from_cloudformation_json(cls, name: str, _: Any, account: str, region: str, **__: Any) -> Alarm:
        return cls(name, account, region)

    @classmethod
    def delete_from_cloudformation_json(cls, *_: Any) -> None:
        pass


class Address(Fixed, CloudFormationModel):
    """Um servidor em 127.0.0.1 na frente da função."""

    __module__ = "moto.awslambda"

    def __init__(self, function: LambdaFunction):
        self.physical_resource_id, config = function.function_arn, function.create_url_config({"AuthType": "NONE"})

        class Door(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                headers = {name.lower(): value for name, value in self.headers.items()}
                said, failed, _ = run(function, web_event(self.command, self.path, headers, body))
                answer = {"statusCode": 502, "headers": {}, "body": ""} if failed else json.loads(said)
                self.send_response(answer["statusCode"])
                for name, value in answer["headers"].items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(base64.b64decode(answer["body"]))

            do_GET = do_POST

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Door)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        config.url = f"http://127.0.0.1:{self._server.server_port}/"
        self.get_cfn_attribute = lambda _: config.url

    def delete(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()

    @staticmethod
    def cloudformation_name_type() -> str:
        return ""

    @staticmethod
    def cloudformation_type() -> str:
        return "AWS::Lambda::Url"

    @classmethod
    def create_from_cloudformation_json(cls, _: str, given: Any, account: str, region: str, **__: Any) -> Address:
        return cls(lambda_backends[account][region].get_function(given["Properties"]["TargetFunctionArn"]))


if __name__ == "__main__":
    main()
