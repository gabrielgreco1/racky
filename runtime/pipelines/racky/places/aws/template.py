"""Os dois moldes do CloudFormation de um pipeline, e em palavras o que cada um cria.

racky-<nome>-data  o bucket e a tabela: o que fica quando a pessoa apaga o pipeline e guarda os dados.
racky-<nome>-app   o resto: filas, funções, relógio, papéis, alarmes e, só quando algum nó pede, o Fargate.

Cada `Part` é uma linha do plano com os recursos que ela cria. A lista que a pessoa aprova e o molde que a AWS executa saem do mesmo lugar,
então não existe recurso sem linha. Só com um teto de conserto por dia entram o pensador e o juiz (`_repair`). O molde é JSON porque o
Python não traz leitor de YAML; o CloudFormation aceita os dois.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from racky.model import EVENTS_PER_DAY, Node, Pipeline
from racky.places import repair
from racky.places.aws import cost
from racky.places.aws.claude import MODEL
from racky.ports import PlaceError

PYTHON = "python3.12"  # a da imagem do Playwright: os pacotes de requirements.txt são os mesmos na função e nos contêineres
PLAYWRIGHT = "1.66.0"
IMAGES = {"job": "public.ecr.aws/docker/library/python:3.12-slim", "browser": f"mcr.microsoft.com/playwright/python:v{PLAYWRIGHT}-noble"}
LOG_DAYS = 14
QUEUE_DAYS = 14    # o máximo da SQS
DELIVERIES = 20    # o motor já desiste sozinho depois de 8; só passa daqui o que mata a função antes de ela anotar
RESERVED = 20      # execuções guardadas para receber: um acúmulo de trabalho não fecha a porta para o app
WORKERS = 10       # lotes ao mesmo tempo, para o pipeline não tomar a conta inteira
FEW_WORKERS = 4    # em conta nova, que só tem 10 execuções no total
KEEP_DAYS = {"queue/": 15, "stage/": 30, "flush/": 30, "logs/": 30, "raw/": 90, "runs/": 90}
CLOSED = "The closed network where a fix is tried. Only the files of the fix are in reach"
SLOW = "The closed network of the fixes can take up to 20 minutes to go."  # a Lambda demora para soltar as placas de rede
_BODY, _RIGHTS, _VARIABLES = 51_200, 10_240, 4_096  # o máximo da AWS: do molde, das permissões de um papel e do ambiente de uma função
_CODE = "racky/${Version}.zip"  # fora de `code/`, onde o motor só guarda os últimos: a AWS volta a este quando uma troca falha
_TICK, _ARM = '{"racky":"tick"}', '{"racky":"arm"}'
_KEPT = {"DeletionPolicy": "Delete", "UpdateReplacePolicy": "Retain"}  # apagar é um pedido da pessoa; trocar por outro nunca leva o dado


@dataclass(frozen=True, slots=True)
class Part:
    logo: str
    service: str
    name: str
    detail: str
    makes: Mapping[str, Any]
    public: bool = False
    keeps: bool = False


@dataclass(frozen=True, slots=True)
class Stack:
    name: str
    about: str
    parts: Sequence[Part]
    parameters: Mapping[str, str] = field(default_factory=dict)  # nome e o que é; o valor entra na hora de criar
    outputs: Mapping[str, Any] = field(default_factory=dict)

    @property
    def resources(self) -> dict[str, Any]:
        return {id: made for part in self.parts for id, made in part.makes.items()}

    def body(self) -> str:
        """As linhas do plano vão junto, em `Metadata`: é delas que sai a lista do que será apagado, sem precisar da pasta do pipeline."""
        said = ("logo", "service", "name", "detail", "public", "keeps")
        rows = [{**{name: getattr(part, name) for name in said}, "makes": sorted(part.makes)} for part in self.parts]
        whole = {"AWSTemplateFormatVersion": "2010-09-09", "Description": self.about, "Metadata": {"Racky": rows},
                 "Parameters": {name: {"Type": "String", "Description": about} for name, about in self.parameters.items()},
                 "Resources": self.resources, "Outputs": {name.capitalize(): {"Value": value} for name, value in self.outputs.items()}}
        return json.dumps({name: value for name, value in whole.items() if value}, indent=1)

    def fits(self) -> bool:
        """Cabe nos limites da AWS? Passar deles só apareceria como erro no meio da criação."""
        made = [resource["Properties"] for resource in self.resources.values()]
        rights = [_size(properties["Policies"]) for properties in made if "Policies" in properties]
        variables = [_size(properties["Environment"]["Variables"]) for properties in made if "Environment" in properties]
        return len(compact(self.body())) <= _BODY and max(rights, default=0) <= _RIGHTS and max(variables, default=0) <= _VARIABLES


def compact(body: str) -> str:
    return json.dumps(json.loads(body), separators=(",", ":"))


def _size(value: Any) -> int:
    """Letras depois que a AWS troca cada referência pelo endereço de verdade, que não passa de 130, e a região e a conta, de 14."""
    text = re.sub(r"\$\{AWS::\w+\}", "x" * 14, compact(json.dumps(value)))
    text = re.sub(r'\{"Fn::Sub":("[^"]*")\}', r"\1", text)
    return len(re.sub(r'\{"(Ref|Fn::GetAtt)":[^{}]*\}', "x" * 130, text))


@dataclass(frozen=True, slots=True)
class Folder:
    """Um pedaço de um bucket da própria pessoa. Um nó do S3 sem conexão entra nele com o papel do pipeline, sem chave nenhuma."""

    who: str
    bucket: str
    start: str  # como começa o nome dos arquivos; vazio é o bucket inteiro
    writes: bool

    @classmethod
    def of(cls, node: Node) -> Folder:
        bucket, writes = str(node.config.get("bucket") or "").strip().lower(), node.kind == "destination"
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):  # um "*" abriria todos os buckets da conta
            raise PlaceError(f'{node.title} needs the name of a bucket, like acme-archive. "{bucket}" is not one.')
        path = str(node.config.get("path" if writes else "folder") or "").strip().lstrip("/")
        return cls(node.title, bucket, re.match("[ -z]*", path)[0], writes)  # até o primeiro {date} ou letra que o IAM não aceita


@dataclass(frozen=True)
class Here:
    """O pipeline e a conta em que ele vai morar."""

    pipeline: Pipeline
    account: str
    region: str
    engine: str        # resumo do motor que vai junto: quando ele muda, as funções mudam; o resto do código se troca com tudo no ar
    room: bool = True  # sobra na conta o bastante para reservar `RESERVED` execuções

    def name(self, what: str) -> str:
        """`what` nunca tem hífen: assim o nome de um pipeline não vira o de outro ("x-dead" e a fila morta de "x")."""
        return f"racky-{self.pipeline.name}-{what}"

    @functools.cached_property
    def bucket(self) -> str:
        """Nome de bucket é único no mundo: o resumo evita bater com o de outra conta."""
        return self.name(_digest(f"{self.account}/{self.region}/{self.pipeline.name}", 12))

    def role(self, what: str) -> str:
        """Papel vale para a conta inteira, então a região entra no nome. O limite é de 64 letras."""
        name = self.name(f"{what}-{self.region}")
        return name if len(name) <= 64 else f"{name[:55]}-{_digest(name, 8)}"

    @functools.cached_property
    def hooks(self) -> list[Node]:
        return [node for node in self.pipeline.of("source") if node.webhook]

    @functools.cached_property
    def short(self) -> list[Node]:
        return [node for node in self.pipeline.nodes if node.runs == "function"]

    @functools.cached_property
    def long(self) -> dict[str, list[Node]]:
        """Os nós que não cabem na função, por tipo de contêiner."""
        kinds = {kind: [node for node in self.pipeline.nodes if node.runs == kind] for kind in IMAGES}
        return {kind: nodes for kind, nodes in kinds.items() if nodes}

    @functools.cached_property
    def folders(self) -> list[Folder]:
        return [Folder.of(node) for node in self.pipeline.nodes if node.connector == "s3" and not node.connection]

    @functools.cached_property
    def timeout(self) -> int:
        """Da função que trabalha. O modelo não deixa um nó curto passar de 10 minutos."""
        return max((node.timeout for node in self.short), default=60) + 60

    @functools.cached_property
    def memory(self) -> int:
        """Da função que trabalha, em MB. Com pacotes de fora ela precisa de mais."""
        packages = self.pipeline.folder and self.pipeline.folder / "requirements.txt"
        return 1024 if packages and packages.is_file() and packages.read_bytes().strip() else 512

    @functools.cached_property
    def repairs(self) -> bool:
        return repair.cap(self.pipeline) > 0

    @property
    def events(self) -> int:
        """O teto por dia. Quem conta e pausa é o motor."""
        return self.pipeline.limits.get("events_per_day", EVENTS_PER_DAY)

    @property
    def workers(self) -> int:
        return WORKERS if self.room else FEW_WORKERS


def data(here: Here) -> Stack:
    return Stack(here.name("data"), f"Racky pipeline {here.pipeline.name}: the data it keeps.", [_files(here), _state(here)],
                 outputs=_stores(here))


def app(here: Here) -> Stack:
    receive, jobs = _receive(here) if here.hooks else [], _jobs(here) if here.long else []
    fixes = _repair(here) if here.repairs else []
    parts = [*_queues(here), *receive, *_work(here), *_clock(here), *jobs, *fixes, *_brake(here), _logs(here)]
    about = f"Racky pipeline {here.pipeline.name}: everything that runs."
    return Stack(here.name("app"), about, parts, {"Version": "The code that runs."}, _outputs(here))


# O que guarda dado -------------------------------------------------------------------------------------------------------------------
def _files(here: Here) -> Part:
    keep = KEEP_DAYS | (repair.KEEP_DAYS if here.repairs else {})
    rules: list[Any] = [{"Id": prefix.strip("/"), "Status": "Enabled", "Prefix": prefix, "ExpirationInDays": days}
                        for prefix, days in keep.items()]
    rules.append({"Id": "uploads", "Status": "Enabled", "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}})
    closed = ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls", "RestrictPublicBuckets")
    bucket = _made("S3::Bucket", {
        "BucketName": here.bucket,
        "BucketEncryption": {"ServerSideEncryptionConfiguration": [{"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]},
        "PublicAccessBlockConfiguration": dict.fromkeys(closed, True),
        "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
        "LifecycleConfiguration": {"Rules": rules}}, **_KEPT)
    rule = {"Effect": "Deny", "Principal": "*", "Action": "s3:*", "Resource": [_get("Files", "Arn"), {"Fn::Sub": "${Files.Arn}/*"}],
            "Condition": {"Bool": {"aws:SecureTransport": "false"}}}
    policy = _made("S3::BucketPolicy", {"Bucket": _ref("Files"), "PolicyDocument": _policy([rule])})
    detail = f"What came in and each run, for {KEEP_DAYS['raw/']} days, and the code"
    return Part("aws_s3", "S3", here.bucket, detail, {"Files": bucket, "FilesPolicy": policy}, keeps=True)


def _state(here: Here) -> Part:
    table = _made("DynamoDB::Table", {
        "TableName": here.name("state"), "BillingMode": "PAY_PER_REQUEST",
        "AttributeDefinitions": [{"AttributeName": "part", "AttributeType": "S"}, {"AttributeName": "key", "AttributeType": "S"}],
        "KeySchema": [{"AttributeName": "part", "KeyType": "HASH"}, {"AttributeName": "key", "KeyType": "RANGE"}],
        "TimeToLiveSpecification": {"AttributeName": "expires", "Enabled": True}}, **_KEPT)
    return Part("aws_dynamodb", "DynamoDB", here.name("state"), "What already ran and where each app stopped", {"State": table}, keeps=True)


# O que roda --------------------------------------------------------------------------------------------------------------------------
def _queues(here: Here) -> list[Part]:
    common = {"MessageRetentionPeriod": QUEUE_DAYS * 86400, "SqsManagedSseEnabled": True, "MaximumMessageSize": 1_048_576}
    queue = _made("SQS::Queue", {
        "QueueName": here.name("queue"), **common, "ReceiveMessageWaitTimeSeconds": 20,
        "VisibilityTimeout": 6 * here.timeout,  # o que a AWS recomenda para a Lambda não entregar duas vezes o que ainda está rodando
        "RedrivePolicy": {"deadLetterTargetArn": _get("Dead", "Arn"), "maxReceiveCount": DELIVERIES}})
    dead = _made("SQS::Queue", {"QueueName": here.name("dead"), **common})
    return [Part("aws_sqs", "SQS", here.name("queue"), "Work waits here until it is done, none lost", {"Queue": queue}),
            Part("aws_sqs", "SQS", here.name("dead"), f"Keeps for {QUEUE_DAYS} days what failed {DELIVERIES} times", {"Dead": dead})]


def _receive(here: Here) -> list[Part]:
    reserved = {"ReservedConcurrentExecutions": RESERVED} if here.room else {}
    anyone = {"FunctionName": _get("Receive", "Arn"), "Principal": "*"}
    makes = {"Receive": _function(here, "receive", timeout=10, memory=512, env=_places(), **reserved)}
    address = {
        "ReceiveUrl": _made("Lambda::Url", {"TargetFunctionArn": _get("Receive", "Arn"), "AuthType": "NONE", "InvokeMode": "BUFFERED"}),
        # Um endereço público precisa das duas permissões desde outubro de 2025; só com a primeira ele responde 403.
        "ReceiveUrlOpen": _permission({**anyone, "Action": "lambda:InvokeFunctionUrl", "FunctionUrlAuthType": "NONE"}),
        "ReceiveUrlRuns": _permission({**anyone, "Action": "lambda:InvokeFunction", "InvokedViaFunctionUrl": True}),
    }
    apps = _names(here.pipeline.connectors[node.connector or ""].title for node in here.hooks)
    connections = dict.fromkeys(node.connection for node in here.hooks if node.connection)
    papers = ["webhook-*", *(paper for name in connections for paper in (name, f"{name}.*"))]
    rights = [
        *_send_rights(here),
        _allow("dynamodb:PutItem", _table_arn(here), {"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["batch"]}}),  # quantos recusou
        _allow("ssm:GetParameters", [_secret_arn(here, name) for name in papers]),
    ]
    return [Part("aws_lambda", "Lambda", here.name("receive"), f"Takes events from {apps}", makes),
            Part("aws_lambda", "Public address", here.name("receive"), f"Open to the internet, for the events of {apps}", address, public=True),
            _role(here, "receive", "lambda", rights, "Puts events in the queue and reads what proves who sent them")]


def _work(here: Here) -> list[Part]:
    mapping = _made("Lambda::EventSourceMapping", {
        "EventSourceArn": _get("Queue", "Arn"), "FunctionName": _get("Work", "Arn"), "BatchSize": 10, "Enabled": True,
        "FunctionResponseTypes": ["ReportBatchItemFailures"],
        "ScalingConfig": {"MaximumConcurrency": here.workers}})
    env = {**_places(), **_jobs_places(here), **_repair_places(here)}
    work = _function(here, "work", timeout=here.timeout, memory=here.memory, env=env)
    does = f"Runs {many(len(here.short), 'short step')}" if here.short else "Starts the jobs"
    detail = f"{does}, up to {here.events:,} events a day"
    return [Part("aws_lambda", "Lambda", here.name("work"), detail, {"Work": work, "WorkQueue": mapping}),
            _role(here, "work", "lambda", _work_rights(here), _touches(here))]


def _clock(here: Here) -> list[Part]:
    """Todo minuto, nos dois modos: quem sabe se já é hora é o motor, com o fuso do pipeline. E uma vez por dia o alarme recomeça."""
    def when(name: str, rate: str, function: str, ask: str) -> dict[str, Any]:
        return _made("Scheduler::Schedule", {
            "Name": f"{here.name('clock')}-{name}", "GroupName": _ref("Clock"), "FlexibleTimeWindow": {"Mode": "OFF"},
            "ScheduleExpression": rate, "Target": {"Arn": _get(function, "Arn"), "RoleArn": _get("ClockRole", "Arn"), "Input": ask}})

    makes = {"Clock": _made("Scheduler::ScheduleGroup", {"Name": here.name("clock")}),
             "ClockTick": when("tick", "rate(1 minute)", "Work", _TICK), "ClockArm": when("arm", "rate(1 day)", "Brake", _ARM)}
    ours = _arn("scheduler", f"schedule-group/{here.name('clock')}")
    trust = {"StringEquals": {"aws:SourceAccount": _ref("AWS::AccountId"), "aws:SourceArn": ours}}
    calls = _allow("lambda:InvokeFunction", [_get("Work", "Arn"), _get("Brake", "Arn")])
    return [Part("aws_eventbridge", "EventBridge", here.name("clock"), _wakes(here.pipeline), makes),
            _role(here, "clock", "scheduler", [calls], "Calls the functions of this pipeline and nothing else", trust)]


def _wakes(pipeline: Pipeline) -> str:
    timings = dict.fromkeys(timing for timing in (pipeline.schedule, *(node.timing for node in pipeline.of("source"))) if timing)
    if pipeline.mode == "live" or not timings:
        return "Every minute"
    words = "; ".join(f"{timing.words()} ({timing.zone})" if timing.at else timing.words() for timing in timings)
    return f"{words}, checked every minute"


# O que não cabe na função ------------------------------------------------------------------------------------------------------------
def _jobs(here: Here) -> list[Part]:
    quiet = [{"Name": "containerInsights", "Value": "disabled"}]  # ligado, cobra por métrica
    cluster = _made("ECS::Cluster", {"ClusterName": here.name("jobs"), "ClusterSettings": quiet})
    parts = [_network(here)]
    for kind, nodes in here.long.items():
        what, longest = _names(node.title for node in nodes), max(node.timeout for node in nodes)
        detail = f"Runs {what}{' in a browser' if kind == 'browser' else ''}, up to {_minutes(longest)}, then turns off"
        makes = {f"{kind.title()}Task": _task(here, kind)} | ({"Cluster": cluster} if len(parts) == 1 else {})
        parts.append(Part("aws_fargate", "Fargate", here.name(kind), detail, makes))
    trust = {"StringEquals": {"aws:SourceAccount": _ref("AWS::AccountId")}, "ArnLike": {"aws:SourceArn": _arn("ecs", "*")}}
    parts += [_role(here, "job", "ecs-tasks", _engine_rights(here), _touches(here), trust),
              _role(here, "start", "ecs-tasks", [], "Lets a job write its log", trust, logs="job")]
    return parts


def _network(here: Here) -> Part:
    named = {"Tags": [{"Key": "Name", "Value": here.name("jobs")}]}  # sem nome, a tela da AWS mostra só um código
    vpc = {"VpcId": _ref("Network"), **named}
    out = {"GroupDescription": "Racky jobs. Nothing comes in.", "SecurityGroupEgress": [{"IpProtocol": "-1", "CidrIp": "0.0.0.0/0"}]}
    route = {"RouteTableId": _ref("Routes"), "DestinationCidrBlock": "0.0.0.0/0", "GatewayId": _ref("Gateway")}
    makes = {
        "Network": _made("EC2::VPC", {"CidrBlock": "10.77.0.0/24", "EnableDnsSupport": True, "EnableDnsHostnames": True, **named}),
        "Gateway": _made("EC2::InternetGateway", named),
        "GatewayPlug": _made("EC2::VPCGatewayAttachment", {"VpcId": _ref("Network"), "InternetGatewayId": _ref("Gateway")}),
        "Routes": _made("EC2::RouteTable", vpc),
        "RouteOut": _made("EC2::Route", route, DependsOn=["GatewayPlug"]),
        "JobsGroup": _made("EC2::SecurityGroup", {**out, **vpc}),
    }
    for number, letter in enumerate("AB"):  # duas zonas: quando falta máquina numa, a tarefa começa na outra
        zone = {"CidrBlock": f"10.77.0.{number * 64}/26", "AvailabilityZone": {"Fn::Select": [number, {"Fn::GetAZs": ""}]}}
        makes[f"Subnet{letter}"] = _made("EC2::Subnet", {**zone, **vpc})
        makes[f"Subnet{letter}Routes"] = _made("EC2::SubnetRouteTableAssociation", {
            "SubnetId": _ref(f"Subnet{letter}"), "RouteTableId": _ref("Routes")})
    return Part("aws_vpc", "VPC", here.name("jobs"), "The network of the jobs. They reach out, nothing comes in", makes)


def _task(here: Here, kind: str) -> dict[str, Any]:
    env = {**_env(here, _places()), "AWS_REGION": _ref("AWS::Region"),
           "HOME": "/tmp",  # `nobody` não tem casa, e o pip precisa de uma
           **({"RACKY_PLAYWRIGHT": PLAYWRIGHT} if kind == "browser" else {})}
    container = {
        "Name": "job", "Image": IMAGES[kind], "Essential": True, "Command": ["python3", "-c", boot()],
        "User": "pwuser" if kind == "browser" else "nobody",
        "Environment": [{"Name": name, "Value": value} for name, value in env.items()],
        "LinuxParameters": {"InitProcessEnabled": True},  # sem isto o Python seria o processo 1, que ignora o pedido de parar
        "LogConfiguration": {"LogDriver": "awslogs", "Options": {
            "awslogs-group": _ref("JobLogs"), "awslogs-region": _ref("AWS::Region"), "awslogs-stream-prefix": kind}}}
    return _made("ECS::TaskDefinition", {
        "Family": here.name(kind), "NetworkMode": "awsvpc", "RequiresCompatibilities": ["FARGATE"],
        "Cpu": str(cost.CPU * 1024), "Memory": str(cost.MEMORY * 1024),
        "RuntimePlatform": {"CpuArchitecture": "ARM64", "OperatingSystemFamily": "LINUX"},
        "ExecutionRoleArn": _get("StartRole", "Arn"), "TaskRoleArn": _get("JobRole", "Arn"), "ContainerDefinitions": [container]})


# O conserto com o Mac fechado ----------------------------------------------------------------------------------------------------------
def _repair(here: Here) -> list[Part]:
    """O pensador, com a internet para chamar o Claude, e o juiz, numa rede sem saída. Nenhum dos dois vê login, tabela ou fila, e quem
    começa os dois é só a função que trabalha."""
    ours = "Reads and writes only the files of a fix"
    network = {"VpcConfig": {"SubnetIds": [_ref("JudgeSubnetA"), _ref("JudgeSubnetB")], "SecurityGroupIds": [_ref("JudgeGroup")]}}
    return [
        _once(here, "think", 512, "Asks Claude for the fix when something breaks, then turns off"),
        _role(here, "think", "lambda", [*_folder_of(here, repair.THINK), *_model_rights()], f"Calls Claude. {repair.ADDS}"),
        _once(here, "judge", 1024, "Tries the fix on data you already have, with no internet and no sign-in, then turns off", **network),
        _role(here, "judge", "lambda", [*_folder_of(here, repair.JUDGE), *_plug_rights(here)], ours),
        _closed(here)]


def _once(here: Here, what: str, memory: int, detail: str, **more: Any) -> Part:
    """Uma função que ninguém repete: o motor sabe se um conserto pode tentar de novo."""
    title = what.title()
    never = {"FunctionName": _ref(title), "Qualifier": "$LATEST", "MaximumRetryAttempts": 0, "MaximumEventAgeInSeconds": repair.WAITS}
    made = _function(here, what, timeout=repair.SECONDS[f"@{what}"], memory=memory, env={}, **more)
    return Part("aws_lambda", "Lambda", here.name(what), detail, {title: made, f"{title}Once": _made("Lambda::EventInvokeConfig", never)})


def _closed(here: Here) -> Part:
    """Sem saída para a internet: dali só se chega ao S3, por uma porta de graça que só abre os consertos deste pipeline. A rede nasce
    depois do papel do juiz para sair antes dele: é com ele que a Lambda desfaz as placas de rede dela, e sem ele elas ficariam presas."""
    named = {"Tags": [{"Key": "Name", "Value": here.name("judge")}]}
    vpc = {"VpcId": _ref("JudgeNetwork"), **named}
    whole = {"CidrBlock": "10.78.0.0/24", "EnableDnsSupport": True, "EnableDnsHostnames": True, **named}
    door = {"Effect": "Allow", "Principal": "*", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": _files_arn(here, "repair/*")}
    # Os endereços do S3 são públicos, por isso o grupo deixa sair para todos: quem não deixa é a falta de rota.
    out = {"GroupDescription": "Racky fixes. Nothing comes in.",
           "SecurityGroupEgress": [{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "CidrIp": "0.0.0.0/0"}]}
    makes = {
        "JudgeNetwork": _made("EC2::VPC", whole, DependsOn=["JudgeRole"]),
        "JudgeRoutes": _made("EC2::RouteTable", vpc),
        "JudgeGroup": _made("EC2::SecurityGroup", {**out, **vpc}),
        "JudgeDoor": _made("EC2::VPCEndpoint", {
            "VpcEndpointType": "Gateway", "ServiceName": {"Fn::Sub": "com.amazonaws.${AWS::Region}.s3"}, "VpcId": _ref("JudgeNetwork"),
            "RouteTableIds": [_ref("JudgeRoutes")], "PolicyDocument": _policy([door])}),
    }
    for number, letter in enumerate("AB"):
        zone = {"CidrBlock": f"10.78.0.{number * 64}/26", "AvailabilityZone": {"Fn::Select": [number, {"Fn::GetAZs": ""}]}}
        makes[f"JudgeSubnet{letter}"] = _made("EC2::Subnet", {**zone, **vpc})
        makes[f"JudgeSubnet{letter}Routes"] = _made("EC2::SubnetRouteTableAssociation", {
            "SubnetId": _ref(f"JudgeSubnet{letter}"), "RouteTableId": _ref("JudgeRoutes")})
    return Part("aws_vpc", "VPC", here.name("judge"), CLOSED, makes)


def _folder_of(here: Here, role: str) -> list[dict[str, Any]]:
    """As pastas de um papel, sem listar: para um arquivo que não existe a AWS responde então "proibido", e `ports.FixFiles` sabe disso.
    Gravar é só com `if-none-match`, que o S3 recusa quando o arquivo já está lá: sem ele, a permissão de criar também deixa trocar."""
    def of(folders: Iterable[str]) -> list[dict[str, Any]]:
        return [_files_arn(here, f"{folder}*") for folder in folders]
    return [_allow("s3:GetObject", of(repair.READS[role])),
            _allow("s3:PutObject", of(repair.WRITES[role]), {"Null": {"s3:if-none-match": "false"}})]


def _model_rights() -> list[dict[str, Any]]:
    """As três partes que a AWS pede para o endereço `global.` de um modelo: o perfil, o modelo na região e o modelo sem região."""
    profile, model = _arn("bedrock", f"inference-profile/{MODEL}"), f"foundation-model/{MODEL.removeprefix('global.')}"
    inside, everywhere = {"aws:RequestedRegion": _ref("AWS::Region")}, {"aws:RequestedRegion": "unspecified"}
    through = {"bedrock:InferenceProfileArn": profile}

    def call(resource: Any, when: Mapping[str, Any]) -> dict[str, Any]:
        return _allow("bedrock:InvokeModel", resource, {"StringEquals": when})
    return [call(profile, inside), call({"Fn::Sub": f"arn:${{AWS::Partition}}:bedrock:${{AWS::Region}}::{model}"}, inside | through),
            call({"Fn::Sub": f"arn:${{AWS::Partition}}:bedrock:::{model}"}, everywhere | through)]


def _plug_rights(here: Here) -> list[dict[str, Any]]:
    """A Lambda põe a função na rede com o papel dela, e a AWS só aceita estas em todos os recursos. O código que roda não as tem: o segundo
    tira de quem chama de dentro da função."""
    does = [f"ec2:{one}" for one in ("CreateNetworkInterface", "DeleteNetworkInterface", "DescribeNetworkInterfaces", "DescribeSubnets",
                                     "AssignPrivateIpAddresses", "UnassignPrivateIpAddresses")]
    inside = {"ArnEquals": {"lambda:SourceFunctionArn": _arn("lambda", f"function:{here.name('judge')}")}}
    return [_allow(does, "*"), {**_allow(does, "*", inside), "Effect": "Deny"}]


def _repair_places(here: Here) -> dict[str, Any]:
    return {"think": here.name("think"), "judge": here.name("judge")} if here.repairs else {}


# O freio e os registros ----------------------------------------------------------------------------------------------------------------
def _brake(here: Here) -> list[Part]:
    """O alarme fica fora do nosso código, para valer mesmo quando o defeito é nele."""
    dollars, name = cost.most(here.events), here.name("money")
    rights = [_allow("lambda:UpdateEventSourceMapping", _arn("lambda", "event-source-mapping:${WorkQueue}")),
              _allow("cloudwatch:SetAlarmState", _arn("cloudwatch", f"alarm:{name}"))]
    env = {"mapping": _ref("WorkQueue"), "alarm": name, "workers": str(here.workers)}
    alarm = {"Money": _money(here, dollars), "MoneyRings": _permission({
        "FunctionName": _get("Brake", "Arn"), "Action": "lambda:InvokeFunction", "Principal": "lambda.alarms.cloudwatch.amazonaws.com",
        "SourceAccount": _ref("AWS::AccountId"), "SourceArn": _get("Money", "Arn")})}
    return [Part("aws_lambda", "Lambda", here.name("brake"), "Slows the pipeline down when the alarm rings",
                 {"Brake": _function(here, "brake", timeout=60, memory=512, env=env)}),
            _role(here, "brake", "lambda", rights, "Changes how much runs at the same time, and nothing else"),
            Part("aws_cloudwatch", "CloudWatch", name, f"The alarm: rings if a day of work costs over US$ {dollars}", alarm)]


def _money(here: Here, dollars: int) -> dict[str, Any]:
    """Quanto custaram as últimas 24 horas: o tempo da função que trabalha e o que a tabela leu e gravou. É o que um laço sem fim gasta."""
    work, table = {"FunctionName": here.name("work")}, {"TableName": here.name("state")}
    watched = {"time": ("AWS/Lambda", "Duration", work, cost.GB_SECOND / 1000 * here.memory / 1024),  # a AWS mede em milésimos
               "writes": ("AWS/DynamoDB", "ConsumedWriteCapacityUnits", table, cost.WRITE),
               "reads": ("AWS/DynamoDB", "ConsumedReadCapacityUnits", table, cost.READ)}
    total = " + ".join(f"FILL({id}, 0) * {price:.12f}" for id, (*_, price) in watched.items())
    metrics: list[Any] = [{"Id": "spent", "Expression": total, "Label": "US$ in 24 hours", "ReturnData": True}]
    for id, (space, name, of, _) in watched.items():
        metric = {"Namespace": space, "MetricName": name, "Dimensions": _dimensions(of)}
        metrics.append({"Id": id, "ReturnData": False, "MetricStat": {"Stat": "Sum", "Period": 86400, "Metric": metric}})
    return _made("CloudWatch::Alarm", {
        "AlarmName": here.name("money"), "AlarmDescription": f"The work of {here.pipeline.name} cost over US$ {dollars} in 24 hours.",
        "ComparisonOperator": "GreaterThanThreshold", "Threshold": dollars, "EvaluationPeriods": 1, "TreatMissingData": "notBreaching",
        "AlarmActions": [_get("Brake", "Arn")], "Metrics": metrics})


def _dimensions(of: Mapping[str, str]) -> list[dict[str, str]]:
    return [{"Name": name, "Value": value} for name, value in of.items()]


def _logs(here: Here) -> Part:
    """Os papéis não podem criar grupo de registro: depois de apagar o pipeline, nada volta sozinho."""
    names = ["work", "brake", *(["receive"] if here.hooks else []), *(["job"] if here.long else []), *_repair_places(here)]
    makes = {f"{one.title()}Logs": _made("Logs::LogGroup", {"LogGroupName": log(here.pipeline.name, one), "RetentionInDays": LOG_DAYS})
             for one in names}
    return Part("aws_cloudwatch", "CloudWatch", f"/racky/{here.pipeline.name}", f"Errors of the functions, kept for {LOG_DAYS} days", makes)


# Os papéis ---------------------------------------------------------------------------------------------------------------------------
def _role(here: Here, what: str, service: str, rights: Sequence[Any], detail: str, trust: Mapping[str, Any] | None = None,
          logs: str = "") -> Part:
    who = {"Effect": "Allow", "Principal": {"Service": f"{service}.amazonaws.com"}, "Action": "sts:AssumeRole",
           **({"Condition": trust} if trust else {})}
    if service == "lambda" or logs:
        rights = [_allow(["logs:CreateLogStream", "logs:PutLogEvents"], _get(f"{(logs or what).title()}Logs", "Arn")), *rights]
    role = _made("IAM::Role", {"RoleName": here.role(what), "AssumeRolePolicyDocument": _policy([who]),
                               "Policies": [{"PolicyName": what, "PolicyDocument": _policy(rights)}]})
    return Part("aws_iam", "IAM role", here.role(what), detail, {f"{what.title()}Role": role})


def _send_rights(here: Here) -> list[dict[str, Any]]:
    """Pôr na fila. A mensagem grande demais vai num arquivo."""
    return [_allow("sqs:SendMessage", _get("Queue", "Arn")), _allow("s3:PutObject", _files_arn(here, "queue/*"))]


def _engine_rights(here: Here) -> list[dict[str, Any]]:
    """O que o motor usa onde trabalha, só nos recursos deste pipeline. O código que roda não pode trocar a si mesmo nem mexer no registro da
    criação: isso só o login da pessoa faz. Com o conserto ligado, também não escreve o que é do pensador ou do juiz. De credencial, ele só
    apaga as partes de uma que trocou."""
    closed = ["code/*", "racky/*", *(f"{one}*" for one in repair.NOT_ENGINE if here.repairs and one != repair.CODE)]
    return [
        _allow("sqs:SendMessage", _get("Queue", "Arn")),
        _allow(["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query"], _table_arn(here)),
        _allow(["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], _files_arn(here, "*")), _allow("s3:ListBucket", _files_arn(here)),
        {**_allow(["s3:PutObject", "s3:DeleteObject"], [_files_arn(here, one) for one in closed]), "Effect": "Deny"},
        _allow(["ssm:GetParameters", "ssm:PutParameter", "ssm:AddTagsToResource"], _secret_arn(here, "*")),
        _allow("ssm:DeleteParameters", _secret_arn(here, "*.*.*")),
        *(right for one in here.folders for right in _folder_rights(one))]


def _folder_rights(folder: Folder) -> list[dict[str, Any]]:
    """Sem poder listar o bucket, a AWS responde "proibido" no lugar de "não existe" para um arquivo que ainda não foi criado."""
    bucket = f"arn:${{AWS::Partition}}:s3:::{folder.bucket}"
    does = ["s3:GetObject", *(["s3:PutObject"] if folder.writes else [])]
    return [_allow("s3:ListBucket", {"Fn::Sub": bucket}), _allow(does, {"Fn::Sub": f"{bucket}/{folder.start}*"})]


def _work_rights(here: Here) -> list[dict[str, Any]]:
    look = ["sqs:ReceiveMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"]
    rights = [*_engine_rights(here), _allow([*look, "sqs:DeleteMessage"], _get("Queue", "Arn")), _allow(look, _get("Dead", "Arn"))]
    if here.repairs:
        rights.append(_allow("lambda:InvokeFunction", [_get("Think", "Arn"), _get("Judge", "Arn")]))
    if not here.long:
        return rights
    ours = {"ArnEquals": {"ecs:cluster": _get("Cluster", "Arn")}}
    passed = {"StringEquals": {"iam:PassedToService": "ecs-tasks.amazonaws.com"}}
    return [
        *rights,
        _allow(["ecs:DescribeTasks", "ecs:StopTask"], _arn("ecs", f"task/{here.name('jobs')}/*")), _allow("ecs:ListTasks", "*", ours),
        _allow("ecs:RunTask", [_arn("ecs", f"task-definition/{here.name(kind)}:*") for kind in here.long], ours),
        _allow("ecs:TagResource", _arn("ecs", f"task/{here.name('jobs')}/*"), {"StringEquals": {"ecs:CreateAction": "RunTask"}}),
        _allow("iam:PassRole", [_get("JobRole", "Arn"), _get("StartRole", "Arn")], passed)]


def _touches(here: Here) -> str:
    count = len({node.connection for node in here.pipeline.nodes if node.connection})
    theirs = dict.fromkeys(f"your bucket {one.bucket}" for one in here.folders)
    return listed(["1 table", "1 bucket", "2 queues", *([many(count, "sign-in")] if count else []), *theirs])


# Os nomes que o código recebe ----------------------------------------------------------------------------------------------------------
def _places() -> dict[str, Any]:
    return {"queue": _ref("Queue"), "dead": _ref("Dead")}


def _jobs_places(here: Here) -> dict[str, Any]:
    if not here.long:
        return {}
    tasks = {node.id: here.name(kind) for kind, nodes in here.long.items() for node in nodes}
    subnets = {"Fn::Join": [",", [_ref("SubnetA"), _ref("SubnetB")]]}
    return {"cluster": _ref("Cluster"), "subnets": subnets, "group": _ref("JobsGroup"), "tasks": json.dumps(tasks, separators=(",", ":"))}


def _env(here: Here, names: Mapping[str, Any]) -> dict[str, Any]:
    every = {"place": "aws", "pipeline": here.pipeline.name, "version": _ref("Version"), "engine": here.engine, **_stores(here), **names}
    return {f"RACKY_{name.upper()}": value for name, value in every.items()}


def _stores(here: Here) -> dict[str, str]:
    return {"bucket": here.bucket, "table": here.name("state")}


def _outputs(here: Here) -> dict[str, Any]:
    door = {"receive": here.name("receive"), "address": _get("ReceiveUrl", "FunctionUrl")} if here.hooks else {}
    return {**_places(), **_jobs_places(here), **_repair_places(here), **door, "work": here.name("work")}


def log(pipeline: str, what: str) -> str:
    return f"/racky/{pipeline}/{what}"


def boot() -> str:
    """`boot.py` sem o texto de abertura: ele vai no comando da tarefa."""
    return Path(__file__).with_name("boot.py").read_text("utf-8").split('"""', 2)[2].strip()


# Peças do molde ----------------------------------------------------------------------------------------------------------------------
def _made(kind: str, properties: Mapping[str, Any], **more: Any) -> dict[str, Any]:
    return {"Type": f"AWS::{kind}", **more, "Properties": properties}


def _function(here: Here, what: str, *, timeout: int, memory: int, env: Mapping[str, Any], **more: Any) -> dict[str, Any]:
    logs = {"LogGroup": _ref(f"{what.title()}Logs"), "LogFormat": "JSON", "ApplicationLogLevel": "WARN", "SystemLogLevel": "WARN"}
    return _made("Lambda::Function", {
        "FunctionName": here.name(what), "Handler": f"racky.places.aws.entry.{what}", "Runtime": PYTHON, "Architectures": ["arm64"],
        "Code": {"S3Bucket": here.bucket, "S3Key": {"Fn::Sub": _CODE}}, "Role": _get(f"{what.title()}Role", "Arn"),
        "MemorySize": memory, "Timeout": timeout, "LoggingConfig": logs, "Environment": {"Variables": _env(here, env)}, **more})


def _permission(properties: Mapping[str, Any]) -> dict[str, Any]:
    return _made("Lambda::Permission", properties)


def _policy(statements: Sequence[Any]) -> dict[str, Any]:
    return {"Version": "2012-10-17", "Statement": list(statements)}


def _allow(actions: str | list[str], resource: Any, condition: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"Effect": "Allow", "Action": actions, "Resource": resource, **({"Condition": condition} if condition else {})}


def _ref(id: str) -> dict[str, Any]:
    return {"Ref": id}


def _get(id: str, what: str) -> dict[str, Any]:
    return {"Fn::GetAtt": [id, what]}


def _arn(service: str, what: str) -> dict[str, Any]:
    return {"Fn::Sub": f"arn:${{AWS::Partition}}:{service}:${{AWS::Region}}:${{AWS::AccountId}}:{what}"}


def _files_arn(here: Here, key: str = "") -> dict[str, Any]:
    return {"Fn::Sub": f"arn:${{AWS::Partition}}:s3:::{here.bucket}{f'/{key}' if key else ''}"}


def _table_arn(here: Here) -> dict[str, Any]:
    return _arn("dynamodb", f"table/{here.name('state')}")


def _secret_arn(here: Here, connection: str) -> dict[str, Any]:
    return _arn("ssm", f"parameter/racky/{here.pipeline.name}/{connection}")


def _digest(text: str, size: int) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:size]


# Palavras ----------------------------------------------------------------------------------------------------------------------------
def _names(names: Iterable[str]) -> str:
    """Com mais de quatro: "Shopify, HubSpot, Slack and 3 more"."""
    found = list(dict.fromkeys(names))
    return listed(found if len(found) <= 4 else [*found[:3], f"{len(found) - 3} more"])


def listed(names: Iterable[str]) -> str:
    """"Shopify, HubSpot and Slack", sem repetir."""
    *most, last = dict.fromkeys(names)
    return f"{', '.join(most)} and {last}" if most else last


def many(count: int, thing: str) -> str:
    return f"{count} {thing}{'' if count == 1 else 's'}"


def _minutes(seconds: int) -> str:
    return many(math.ceil(seconds / 60), "minute") if seconds < 7200 else many(round(seconds / 3600), "hour")
