"""O que a AWS faz com um molde: dá nome a cada recurso, troca as referências pelos valores e aplica as permissões dos papéis.

É o que separa "passa no teste" de "a conta recusou": com `Rights` a AWS de mentira só responde o que o papel do molde deixa.
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from tests.fakes.aws.server import ACCOUNT, REGION, FakeAws, Wrong

_HERE = f"{REGION}:{ACCOUNT}"
_KINDS = {  # tipo: (onde está o nome, o endereço)
    "S3::Bucket": ("BucketName", "arn:aws:s3:::{}"),
    "DynamoDB::Table": ("TableName", f"arn:aws:dynamodb:{_HERE}:table/{{}}"),
    "SQS::Queue": ("QueueName", f"arn:aws:sqs:{_HERE}:{{}}"),
    "Lambda::Function": ("FunctionName", f"arn:aws:lambda:{_HERE}:function:{{}}"),
    "Logs::LogGroup": ("LogGroupName", f"arn:aws:logs:{_HERE}:log-group:{{}}:*"),
    "IAM::Role": ("RoleName", f"arn:aws:iam::{ACCOUNT}:role/{{}}"),
    "ECS::Cluster": ("ClusterName", f"arn:aws:ecs:{_HERE}:cluster/{{}}"),
    "ECS::TaskDefinition": ("Family", f"arn:aws:ecs:{_HERE}:task-definition/{{}}:1"),
    "Scheduler::ScheduleGroup": ("Name", f"arn:aws:scheduler:{_HERE}:schedule-group/{{}}"),
    "Scheduler::Schedule": ("Name", f"arn:aws:scheduler:{_HERE}:schedule/{{}}"),
    "CloudWatch::Alarm": ("AlarmName", f"arn:aws:cloudwatch:{_HERE}:alarm:{{}}"),
}


class Stacks:
    """Os moldes juntos, com tudo resolvido. `values` são os parâmetros."""

    def __init__(self, *bodies: str, **values: str):
        stacks = [json.loads(body) for body in bodies]
        self.values = {"AWS::Partition": "aws", "AWS::Region": REGION, "AWS::AccountId": ACCOUNT, **values}
        self.resources: dict[str, Any] = {id: made for stack in stacks for id, made in stack["Resources"].items()}
        self.outputs = {name: self.value(one["Value"]) for stack in stacks for name, one in stack.get("Outputs", {}).items()}

    def value(self, given: Any) -> Any:
        if isinstance(given, list):
            return [self.value(one) for one in given]
        if not isinstance(given, dict):
            return given
        name, inner = next(iter(given.items()), ("", None))
        if len(given) == 1 and name == "Ref":
            return self.ref(inner)
        if len(given) == 1 and name == "Fn::GetAtt":
            return self.attribute(*inner)
        if len(given) == 1 and name == "Fn::Sub":
            return re.sub(r"\$\{([\w:]+)(?:\.(\w+))?\}", lambda m: self.attribute(m[1], m[2]) if m[2] else self.ref(m[1]), inner)
        if len(given) == 1 and name == "Fn::Join":
            return inner[0].join(self.value(inner[1]))
        return {name: self.value(one) for name, one in given.items()}

    def ref(self, id: str) -> str:
        if id in self.values:
            return self.values[id]
        kind, name, arn = self._made(id)
        if kind == "SQS::Queue":
            return f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{name}"
        if kind == "Lambda::EventSourceMapping":
            return "11111111-2222-3333-4444-555555555555"
        return arn if kind == "ECS::TaskDefinition" else name

    def attribute(self, id: str, what: str) -> str:
        kind, _, arn = self._made(id)
        if (kind, what) == ("Lambda::Url", "FunctionUrl"):
            return f"https://abc.lambda-url.{REGION}.on.aws/"
        assert what == "Arn" and arn, f"{id}.{what}"
        return arn

    def _made(self, id: str) -> tuple[str, str, str]:
        made = self.resources[id]  # KeyError: o molde aponta para o que não existe
        kind = made["Type"].removeprefix("AWS::")
        where, arn = _KINDS.get(kind, ("", ""))
        name = self.value(made["Properties"][where]) if where else f"{id.lower()}-0a1b2c"
        return kind, name, arn.format(name)

    def properties(self, id: str) -> dict[str, Any]:
        return self.value(self.resources[id]["Properties"])

    def names(self, aws: FakeAws) -> dict[str, str]:
        """`Deployment.names`, com as filas na AWS de mentira."""
        names = {name.lower(): value for name, value in self.outputs.items()}
        for queue in ("queue", "dead"):
            names[queue] = names[queue].replace(f"https://sqs.{REGION}.amazonaws.com", aws.url)
        return names

    def environment(self, function: str, aws: FakeAws) -> dict[str, str]:
        """As variáveis que a função recebe."""
        given = self.properties(function)["Environment"]["Variables"]
        return {name: value.replace(f"https://sqs.{REGION}.amazonaws.com", aws.url) for name, value in given.items()}


class Rights:
    """As permissões de um papel. Use em `FakeAws.rights`."""

    def __init__(self, stacks: Stacks, role: str):
        self.stacks, self.role = stacks, role
        self.statements = [one for policy in stacks.properties(role)["Policies"] for one in policy["PolicyDocument"]["Statement"]]

    def __call__(self, service: str, operation: str, fields: Mapping[str, Any]) -> None:
        for action, resource, context in self.needs(service, operation, fields):
            if not self.allows(action, resource, context):
                raise Wrong(403 if service in ("s3", "lambda", "monitoring", "bedrock") else 400,
                            "AccessDenied" if service == "s3" else "AccessDeniedException",
                            f"{self.role} is not authorized to perform: {action} on resource: {resource}")

    def lists(self, bucket: str) -> bool:
        return self.allows("s3:ListBucket", f"arn:aws:s3:::{bucket}", {})

    def allows(self, action: str, resource: str, context: Mapping[str, Any]) -> bool:
        def fits(rule: Mapping[str, Any]) -> bool:
            asked = any(fnmatch.fnmatchcase(action, one) for one in _listed(rule["Action"]))
            there = any(fnmatch.fnmatchcase(resource, one) for one in _listed(rule["Resource"]))
            return asked and there and _holds(rule.get("Condition", {}), context)
        return {rule["Effect"] for rule in self.statements if fits(rule)} == {"Allow"}

    def needs(self, service: str, operation: str, fields: Mapping[str, Any]) -> Iterable[tuple[str, str, Mapping[str, Any]]]:
        """O que a AWS confere em cada pedido: ação, recurso e contexto."""
        if service == "s3":
            bucket = f"arn:aws:s3:::{fields['bucket']}"
            action = {"ListObjects": "ListBucket", "DeleteObjects": "DeleteObject", "HeadObject": "GetObject"}.get(operation, operation)
            context = {"s3:if-none-match": fields["if-none-match"]} if "if-none-match" in fields else {}
            return [(f"s3:{action}", bucket if action == "ListBucket" else f"{bucket}/{key}", context) for key in fields["keys"]]
        if service == "dynamodb":
            values = fields.get("ExpressionAttributeValues", {})
            part = (fields.get("Key") or fields.get("Item") or {"part": values.get(":part")})["part"]["S"]
            return [(f"dynamodb:{operation}", f"arn:aws:dynamodb:{_HERE}:table/{fields['TableName']}", {"dynamodb:LeadingKeys": [part]})]
        if service == "sqs":
            name = fields["QueueUrl"].rpartition("/")[2]
            return [(f"sqs:{operation.removesuffix('Batch')}", f"arn:aws:sqs:{_HERE}:{name}", {})]
        if service == "ssm":
            actions = [operation, *(["AddTagsToResource"] if "Tags" in fields else [])]  # criar já com rótulo pede as duas
            names = fields.get("Names") or [fields["Name"]]
            return [(f"ssm:{action}", f"arn:aws:ssm:{_HERE}:parameter{name}", {}) for name in names for action in actions]
        if service == "ecs":
            return self._ecs(operation, fields)
        if service == "monitoring":
            return [(f"cloudwatch:{operation}", f"arn:aws:cloudwatch:{_HERE}:alarm:{fields['AlarmName']}", {})]
        if service == "bedrock":
            profile = f"arn:aws:bedrock:{_HERE}:inference-profile/{operation.split('/')[2]}"
            model, through = f"foundation-model/{operation.split('/')[2].removeprefix('global.')}", {"bedrock:InferenceProfileArn": profile}
            return [("bedrock:InvokeModel", profile, {"aws:RequestedRegion": REGION}),
                    ("bedrock:InvokeModel", f"arn:aws:bedrock:{REGION}::{model}", {"aws:RequestedRegion": REGION, **through}),
                    ("bedrock:InvokeModel", f"arn:aws:bedrock:::{model}", {"aws:RequestedRegion": "unspecified", **through})]
        if called := re.fullmatch(r"POST /[\d-]+/functions/([\w-]+)/invocations", operation):
            return [("lambda:InvokeFunction", f"arn:aws:lambda:{_HERE}:function:{called[1]}", {})]
        name = re.fullmatch(r"PUT /[\d-]+/event-source-mappings/([\w-]+)", operation)[1]
        return [("lambda:UpdateEventSourceMapping", f"arn:aws:lambda:{_HERE}:event-source-mapping:{name}", {})]

    def _ecs(self, operation: str, fields: Mapping[str, Any]) -> list[tuple[str, str, Mapping[str, Any]]]:
        cluster = {"ecs:cluster": f"arn:aws:ecs:{_HERE}:cluster/{fields['cluster']}"}
        task = f"arn:aws:ecs:{_HERE}:task/{fields['cluster']}/"
        if operation == "ListTasks":
            return [("ecs:ListTasks", "*", cluster)]
        if operation != "RunTask":
            return [(f"ecs:{operation}", task + one.rpartition("/")[2], cluster) for one in fields.get("tasks") or [fields["task"]]]
        family = next(id for id, made in self.stacks.resources.items() if made["Properties"].get("Family") == fields["taskDefinition"])
        given = self.stacks.properties(family)
        passed = [("iam:PassRole", given[role], {"iam:PassedToService": "ecs-tasks.amazonaws.com"})
                  for role in ("TaskRoleArn", "ExecutionRoleArn")]
        labels = ("ecs:TagResource", f"{task}new", {"ecs:CreateAction": "RunTask"})
        return [("ecs:RunTask", self.stacks.ref(family), cluster), labels, *passed]


def _listed(value: Any) -> list[str]:
    return value if isinstance(value, list) else [value]


def _holds(conditions: Mapping[str, Mapping[str, Any]], context: Mapping[str, Any]) -> bool:
    for test, wanted in conditions.items():
        for name, allowed in wanted.items():
            if test == "Null":  # "true": o pedido não pode ter isto. "false": tem de ter
                if (name not in context) != (allowed == "true"):
                    return False
                continue
            if test not in ("StringEquals", "ArnEquals", "ForAllValues:StringEquals"):
                raise AssertionError(f"condition {test} is not known here")
            if name not in context or not all(one in _listed(allowed) for one in _listed(context[name])):
                return False
    return True
