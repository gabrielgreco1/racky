"""A ferramenta `aws` de mentira: um programa de verdade no PATH (`bin/aws`) que pergunta a este processo o que responder.

`FakeCli` guarda todos os comandos e faz o papel do CloudFormation sobre uma `FakeAws`: dá nome aos recursos, junta os dois moldes, conta os
acontecimentos na ordem e desfaz o que falha. `stop_at` escolhe o recurso que a AWS vai recusar.
"""

from __future__ import annotations

import json
import os
import re
import socketserver
import subprocess
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from tests.fakes.aws.server import ACCOUNT, ID, REGION, SECRET, TOKEN, FakeAws
from tests.fakes.aws.stacks import Stacks

BIN = Path(__file__).with_name("bin")
CHANGING = re.compile(r"^(create|execute|delete|put|update|run|stop|add|remove|start)-")


class Said(Exception):
    """A resposta de um comando que falhou, como a `aws` escreve."""

    def __init__(self, kind: str, operation: str, text: str):
        super().__init__(f"\nAn error occurred ({kind}) when calling the {operation} operation: {text}\n")


class FakeCli:
    def __init__(self, aws: FakeAws):
        self.aws = aws
        self.ran: list[list[str]] = []                 # todo comando, com o programa na frente
        self.stacks: dict[str, dict[str, Any]] = {}    # pelo id; o nome volta a servir depois de apagada
        self.changes: dict[str, dict[str, Any]] = {}
        self.stop_at: dict[str, str] = {}              # recurso: o motivo
        self.extra: list[dict[str, Any]] = []          # mudanças que a AWS diria a mais no próximo pedido
        self.answers: dict[str, Any] = {}              # "rds describe-db-instances": resposta, ou texto de erro
        self.profiles: dict[str, dict[str, str]] = {"acme": {"region": REGION}}
        self.free, self.networks, self.count = 1000, 1, 0
        self.closes = ""                               # o dia em que a AWS fecha a conta, no plano grátis
        self.retention = "inherit"                     # o que a conta deixa a Bedrock guardar, nesta região
        self.wheels: dict[str, str] = {}               # os arquivos que o `uv` instala
        self.wanted = ("shop-acme", "sheet-acme")      # os logins que o pipeline usa

    # O programa -------------------------------------------------------------------------------------------------------------------
    def __enter__(self) -> "FakeCli":
        outer = self

        class Talk(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                program, *arguments = [self.word() for _ in range(int(self.word()) + 1)]
                with outer.aws.lock:
                    code, said, error = outer.run(program, arguments)
                self.wfile.write(f"{code}\0{error}\0{said}".encode())

            def word(self) -> str:
                return b"".join(iter(lambda: self.rfile.read(1), b"\0")).decode()

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Talk)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.env = {"PATH": f"{BIN}:{os.environ['PATH']}", "RACKY_FAKE_PORT": str(self._server.server_address[1])}
        self.aws.functions |= {
            r"POST /2015-03-31/functions/racky-[\w-]+-work/invocations": lambda fields: (200, self.check())}
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()

    def run(self, program: str, arguments: list[str]) -> tuple[int, str, str]:
        self.ran.append([program, *arguments])
        try:
            answer = self.uv(arguments) if program == "uv" else self.answer(arguments)
        except Said as error:
            return 254, "", str(error)
        return 0, answer if isinstance(answer, str) else "" if answer is None else json.dumps(answer), ""

    def instead(self, words: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        """No lugar de `subprocess.run`, para os testes que não precisam abrir um programa de verdade a cada comando."""
        with self.aws.lock:
            code, said, error = self.run(words[0], words[1:])
        return subprocess.CompletedProcess(words, code, said, error)

    def changed(self) -> list[str]:
        """Os comandos que mudam a conta, só os nomes."""
        return [f"{one[1]} {one[2]}" for one in self.ran if one[0] == "aws" and CHANGING.match(one[2])]

    def answer(self, arguments: list[str]) -> Any:
        words, options = [], {}
        name = ""
        for one in arguments:
            if one.startswith("--"):
                name, options[one[2:]] = one[2:], []
            elif name:
                options[name].append(one)
            else:
                words.append(one)
        if words == ["configure", "list-profiles"]:
            return "".join(f"{one}\n" for one in self.profiles)
        profile = self.profiles[options["profile"][0]]
        if words[0] == "configure":
            return self.configure(words[1:], profile)
        if "problem" in profile:
            raise Said("ExpiredToken", "GetCallerIdentity", "The security token included in the request is expired")
        said = self.answers.get(" ".join(words))
        if isinstance(said, str):
            raise Said("AccessDenied", words[1].title().replace("-", ""), said)
        if said is not None:
            return said
        return getattr(self, f"{words[0]}_{words[1]}".replace("-", "_"))(options)

    def configure(self, words: list[str], profile: dict[str, str]) -> Any:
        if words[0] == "get":
            return profile.get(words[1], "") + "\n"
        assert words == ["export-credentials"], words
        return {"Version": 1, "AccessKeyId": ID, "SecretAccessKey": SECRET, "SessionToken": TOKEN,
                "Expiration": "2036-01-01T00:00:00+00:00"}

    def uv(self, arguments: list[str]) -> str:
        site = Path(arguments[arguments.index("--target") + 1])
        for name, text in self.wheels.items():
            (site / name).parent.mkdir(parents=True, exist_ok=True)
            (site / name).write_text(text)
        return ""

    # As perguntas -----------------------------------------------------------------------------------------------------------------
    def sts_get_caller_identity(self, options: dict[str, list[str]]) -> dict[str, Any]:
        profile = self.profiles[options["profile"][0]]
        return {"Account": profile.get("account", ACCOUNT), "UserId": "AIDA", "Arn": profile.get(
            "arn", f"arn:aws:sts::{ACCOUNT}:assumed-role/AWSReservedSSO_Admin_0a1b/ana@acme.com")}

    def lambda_get_account_settings(self, options: dict[str, list[str]]) -> dict[str, Any]:
        reserved = sum(made["Properties"].get("ReservedConcurrentExecutions", 0) for stack in self.standing()
                       for made in json.loads(stack["body"])["Resources"].values())
        return {"AccountLimit": {"ConcurrentExecutions": self.free, "UnreservedConcurrentExecutions": self.free - reserved}}

    def freetier_get_account_plan_state(self, options: dict[str, list[str]]) -> dict[str, Any]:
        assert options["region"] == ["us-east-1"]
        plan = {"accountPlanType": "FREE", "accountPlanRemainingCredits": {"amount": 104.0, "unit": "USD"},
                "accountPlanExpirationDate": self.closes} if self.closes else {"accountPlanType": "PAID"}
        return {"accountId": ACCOUNT, "accountPlanStatus": "ACTIVE", **plan}

    def bedrock_get_account_data_retention(self, options: dict[str, list[str]]) -> dict[str, Any]:
        assert options["region"] == [REGION]
        return {"mode": self.retention, "updatedAt": "2026-12-01T00:00:00+00:00"}

    def bedrock_put_account_data_retention(self, options: dict[str, list[str]]) -> dict[str, Any]:
        self.retention, = options["mode"]
        assert self.retention in ("default", "none", "aws_review", "provider_data_share", "inherit")
        return self.bedrock_get_account_data_retention(options)

    def ec2_describe_vpcs(self, options: dict[str, list[str]]) -> dict[str, Any]:
        return {"Vpcs": [{"VpcId": f"vpc-{number}"} for number in range(self.networks)]}

    def ssm_describe_parameters(self, options: dict[str, list[str]]) -> dict[str, Any]:
        name, tag = options["parameter-filters"]
        folder, pipeline = name.removeprefix("Key=Name,Option=BeginsWith,Values="), tag.removeprefix("Key=tag:racky-pipeline,Values=")
        found = [{"Name": key, "Type": "SecureString"} for key, held in sorted(self.aws.parameters.items())
                 if key.startswith(folder) and held["tags"].get("racky-pipeline") == pipeline]
        return {"Parameters": found}

    def ssm_delete_parameters(self, options: dict[str, list[str]]) -> dict[str, Any]:
        assert 1 <= len(options["names"]) <= 10
        gone = [name for name in options["names"] if self.aws.parameters.pop(name, None)]
        return {"DeletedParameters": gone, "InvalidParameters": sorted(set(options["names"]) - set(gone))}

    def s3api_list_buckets(self, options: dict[str, list[str]]) -> dict[str, Any]:
        held = [self.aws.called["bucket"]] if any(stack["name"].endswith("-data") for stack in self.standing()) else []
        found = [name for name in (*held, *self.aws.theirs) if name.startswith("".join(options.get("prefix", [])))]
        return {"Buckets": [{"Name": name, "BucketRegion": REGION} for name in found]}

    def check(self) -> dict[str, Any]:
        """O que a função que trabalha responderia: a versão que vale, da ficha `meta/code`, e os logins que faltam."""
        app = next(stack for stack in self.standing() if stack["name"].endswith("-app"))
        folder, code = f"/racky/{app['name'][6:-4]}/", self.aws.items.get(("meta", "code"))
        return {"version": json.loads(code["data"]["S"])["version"] if code else app["version"],
                "missing": [name for name in self.wanted if folder + name not in self.aws.parameters]}

    # CloudFormation ---------------------------------------------------------------------------------------------------------------
    def standing(self) -> list[dict[str, Any]]:
        return [stack for stack in self.stacks.values() if stack["status"] not in ("DELETE_COMPLETE", "REVIEW_IN_PROGRESS")]

    def stack(self, name: str) -> dict[str, Any]:
        """Pelo nome só a que não foi apagada; pelo id, todas."""
        for stack in self.stacks.values():
            if name == stack["id"] or name == stack["name"] and stack["status"] != "DELETE_COMPLETE":
                return stack
        raise Said("ValidationError", "DescribeStacks", f"Stack with id {name} does not exist")

    def cloudformation_describe_stacks(self, options: dict[str, list[str]]) -> dict[str, Any]:
        if "stack-name" not in options:
            shown = [stack["id"] for stack in self.stacks.values() if stack["status"] != "DELETE_COMPLETE"]
            return {"Stacks": [self.cloudformation_describe_stacks({"stack-name": [id]})["Stacks"][0] for id in shown]}
        stack = self.stack(options["stack-name"][0])
        said = {"StackId": stack["id"], "StackName": stack["name"], "StackStatus": stack["status"], "Tags": stack["tags"]}
        if stack["version"]:
            said["Parameters"] = [{"ParameterKey": "Version", "ParameterValue": stack["version"]}]
        if stack["outputs"]:
            said["Outputs"] = [{"OutputKey": key, "OutputValue": value} for key, value in stack["outputs"].items()]
        return {"Stacks": [said]}

    def cloudformation_describe_stack_resources(self, options: dict[str, list[str]]) -> dict[str, Any]:
        stack = self.stack(options["stack-name"][0])
        last = {event["LogicalResourceId"]: event for event in stack["events"] if event["ResourceType"] != "AWS::CloudFormation::Stack"}
        return {"StackResources": [{name: event[name] for name in ("LogicalResourceId", "ResourceType", "ResourceStatus")} for event in last.values()]}

    def cloudformation_get_template(self, options: dict[str, list[str]]) -> dict[str, Any]:
        assert options["template-stage"] == ["Original"]
        return {"TemplateBody": json.loads(self.stack(options["stack-name"][0])["body"]), "StagesAvailable": ["Original", "Processed"]}

    def cloudformation_create_change_set(self, options: dict[str, list[str]]) -> dict[str, Any]:
        name, body = options["stack-name"][0], Path(urllib.parse.urlsplit(options["template-body"][0]).path).read_text()
        assert options["capabilities"] == ["CAPABILITY_NAMED_IAM"] and len(body) <= 51_200
        version = "".join(options.get("parameters", [])).removeprefix("ParameterKey=Version,ParameterValue=")
        tags = [dict(zip(("Key", "Value"), re.fullmatch(r"Key=(.+),Value=(.+)", tag).groups(), strict=True)) for tag in options["tags"]]
        update = options["change-set-type"] == ["UPDATE"]
        if update:
            stack = self.stack(name)
        elif waiting := next((one for one in self.stacks.values() if one["name"] == name and one["status"] != "DELETE_COMPLETE"), None):
            assert waiting["status"] == "REVIEW_IN_PROGRESS", "AlreadyExistsException"
            stack = waiting
        else:
            assert options["on-stack-failure"] == ["DELETE"]
            self.count += 1
            id = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{name}/{self.count:08x}-aaaa"
            stack = self.stacks[id] = {"id": id, "name": name, "status": "REVIEW_IN_PROGRESS", "body": '{"Resources": {}}', "version": "",
                                       "outputs": {}, "tags": tags, "events": []}
            self.happen(stack, name, "AWS::CloudFormation::Stack", "REVIEW_IN_PROGRESS")
        change = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:changeSet/{options['change-set-name'][0]}/0b"
        changes = self.differences(json.loads(stack["body"])["Resources"], json.loads(body)["Resources"], version != stack["version"])
        said = {"ChangeSetId": change, "StackId": stack["id"], "Status": "CREATE_COMPLETE", "Changes": [*changes, *self.extra]}
        if not said["Changes"]:
            said |= {"Status": "FAILED", "StatusReason": "The submitted information didn't contain changes. "
                                                         "Submit different information to create a change set."}
        self.changes[change] = {"said": said, "body": body, "version": version, "looks": 0}
        self.extra = []
        return {"Id": change, "StackId": stack["id"]}

    def differences(self, old: dict[str, Any], new: dict[str, Any], version: bool) -> list[dict[str, Any]]:
        found = []
        for id in sorted({*old, *new}):
            moved = version and id in new and ("${Version}" in json.dumps(new[id]) or '{"Ref": "Version"}' in json.dumps(new[id]))
            if old.get(id) == new.get(id) and not moved:
                continue
            action = "Add" if id not in old else "Remove" if id not in new else "Modify"
            detail = {"Target": {"Attribute": "Properties"}, "Evaluation": "Static", "ChangeSource": "DirectModification"}
            again = "True" if new.get(id, {}).get("Type") == "AWS::ECS::TaskDefinition" else "False"  # toda mudança nela faz outra
            known = {"PhysicalResourceId": f"racky-{id.lower()}", "Replacement": again, "Details": [detail]} if action == "Modify" else {}
            kind = (new.get(id) or old[id])["Type"]
            found.append({"Type": "Resource", "ResourceChange": {
                "Action": action, "LogicalResourceId": id, "ResourceType": kind, "Scope": ["Properties"], **known}})
        return found

    def cloudformation_describe_change_set(self, options: dict[str, list[str]]) -> dict[str, Any]:
        change = self.changes[options["change-set-name"][0]]
        change["looks"] += 1
        return change["said"] if change["looks"] > 1 else {**change["said"], "Status": "CREATE_IN_PROGRESS", "Changes": []}

    def cloudformation_delete_change_set(self, options: dict[str, list[str]]) -> None:
        del self.changes[options["change-set-name"][0]]

    def cloudformation_execute_change_set(self, options: dict[str, list[str]]) -> None:
        change = self.changes.pop(options["change-set-name"][0])
        stack = self.stacks[change["said"]["StackId"]]
        doing = "CREATE" if stack["status"] == "REVIEW_IN_PROGRESS" else "UPDATE"
        self.happen(stack, stack["name"], "AWS::CloudFormation::Stack", f"{doing}_IN_PROGRESS")
        for one in change["said"]["Changes"]:
            resource = one["ResourceChange"]
            id, kind = resource["LogicalResourceId"], resource["ResourceType"]
            does = {"Add": "CREATE", "Modify": "UPDATE", "Remove": "DELETE"}[resource["Action"]]
            self.happen(stack, id, kind, f"{does}_IN_PROGRESS")
            if id in self.stop_at:
                self.happen(stack, id, kind, f"{does}_FAILED", self.stop_at[id])
                self.happen(stack, "Other", kind, f"{does}_FAILED", "Resource creation cancelled")
                self.undo(stack, doing)
                return
            self.happen(stack, id, kind, f"{does}_COMPLETE")
        stack |= {"body": change["body"], "version": change["version"], "status": f"{doing}_COMPLETE"}
        self.settle(stack)
        self.happen(stack, stack["name"], "AWS::CloudFormation::Stack", f"{doing}_COMPLETE")

    def undo(self, stack: dict[str, Any], doing: str) -> None:
        why = "The following resource(s) failed: [X]."
        end = "DELETE" if doing == "CREATE" else "UPDATE_ROLLBACK"
        for part in ("IN_PROGRESS", "COMPLETE"):
            self.happen(stack, stack["name"], "AWS::CloudFormation::Stack", f"{end}_{part}", why)
        stack["status"] = f"{end}_COMPLETE"

    def made(self) -> Stacks:
        """O que está na conta agora, com tudo resolvido."""
        standing = sorted(self.standing(), key=lambda stack: "State" not in json.loads(stack["body"])["Resources"])
        return Stacks(*(stack["body"] for stack in standing), Version=standing[-1]["version"] or "none")

    def settle(self, stack: dict[str, Any]) -> None:
        """Os nomes que a AWS daria, e a AWS de mentira passa a atender por eles."""
        made = self.made()
        own = json.loads(stack["body"]).get("Outputs", {})
        address = {"Address": f"{self.aws.url}/door/"} if "Address" in own else {}
        queues = {name: value.replace(f"https://sqs.{REGION}.amazonaws.com", self.aws.url) for name, value in made.outputs.items()}
        stack["outputs"] = {name: {**queues, **address}[name] for name in own}
        names = {name.lower(): value for name, value in {**queues, **address}.items()}
        queues_now = self.aws.queues
        self.aws.call_it({**self.aws.called, **names})
        self.aws.queues |= {name: held for name, held in queues_now.items() if name in self.aws.queues}

    def cloudformation_delete_stack(self, options: dict[str, list[str]]) -> None:
        stack = self.stack(options["stack-name"][0])
        waiting, stack["status"] = stack["status"] == "REVIEW_IN_PROGRESS", "DELETE_COMPLETE"
        if waiting:
            return
        self.happen(stack, stack["name"], "AWS::CloudFormation::Stack", "DELETE_IN_PROGRESS")
        busy = any(task["lastStatus"] != "STOPPED" for task in self.aws.tasks.values())
        for id, made in json.loads(stack["body"])["Resources"].items():
            why = self.stop_at.pop(id, "")
            if made["Type"] == "AWS::S3::Bucket" and self.aws.objects:
                why = "The bucket you tried to delete is not empty"
            if made["Type"] == "AWS::ECS::Cluster" and busy:
                why = "The Cluster cannot be deleted while Tasks are active."
            self.happen(stack, id, made["Type"], "DELETE_FAILED" if why else "DELETE_COMPLETE", why)
            if why:
                stack["status"] = "DELETE_FAILED"
        self.happen(stack, stack["name"], "AWS::CloudFormation::Stack", stack["status"])
        if stack["name"].endswith("-data") and stack["status"] == "DELETE_COMPLETE":
            self.aws.items.clear()

    def cloudformation_describe_stack_events(self, options: dict[str, list[str]]) -> dict[str, Any]:
        """O mais novo primeiro. Quem olha logo depois de mandar ainda não vê o fim."""
        stack = self.stack(options["stack-name"][0])
        stack["shown"] = min(len(stack["events"]), stack.get("shown", 0) + 25)
        return {"StackEvents": list(reversed(stack["events"][:stack["shown"]]))}

    def happen(self, stack: dict[str, Any], id: str, kind: str, status: str, why: str = "") -> None:
        self.count += 1
        whole = kind == "AWS::CloudFormation::Stack"
        stack["events"].append({
            "EventId": f"{id}-{status}-{self.count}", "StackId": stack["id"], "StackName": stack["name"], "LogicalResourceId": id,
            "PhysicalResourceId": stack["id"] if whole else f"racky-{id.lower()}", "ResourceType": kind, "ResourceStatus": status,
            "Timestamp": "2026-12-24T03:00:00.123000+00:00", **({"ResourceStatusReason": why} if why else {})})
