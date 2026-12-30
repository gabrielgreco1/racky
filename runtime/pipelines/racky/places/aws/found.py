"""O que a pessoa já tem na AWS: as contas que a ferramenta conhece neste Mac, os bancos, buckets e filas de uma delas, e os pipelines que o Racky
já pôs lá. Só lê."""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from racky.places.aws import ports, record
from racky.places.aws.cloudformation import Stacks
from racky.places.aws.session import HOME, Cli, Refusal, Session, together
from racky.places.base import Account, CommandFailed, Deployment, SignInNeeded, Thing
from racky.ports import PlaceError

_OURS = "racky-"
_CLOSED = ", closed to the internet"


def accounts(session: Session) -> list[Account]:
    try:
        profiles = session.aws.run("configure", "list-profiles").split("\n")
    except CommandFailed as error:
        raise PlaceError("The AWS tool on this Mac is too old. Update it with: brew upgrade awscli") from error
    names = [name.strip() for name in profiles if name.strip()]
    if not names:
        raise SignInNeeded("Sign in to AWS.", [session.aws.program, "login"])
    return together([functools.partial(_account, session, name) for name in names])


def _account(session: Session, profile: str) -> Account:
    region = session.aws.run("configure", "get", "region", "--profile", profile, ok=range(256)).strip()
    cli = Cli(session.aws, profile, HOME)
    try:
        who = cli.ask("sts", "get-caller-identity", timeout=30)
    except SignInNeeded:
        return Account("aws", "", profile, region=region, choice=profile, problem="Sign in again")
    except PlaceError as error:
        return Account("aws", "", profile, region=region, choice=profile, problem=str(error))
    person = who["Arn"].rpartition("/")[2] if "/" in who["Arn"] else "root"
    return Account("aws", who["Account"], _name(cli, profile, who["Account"]), person, region, profile)


def _name(cli: Cli, profile: str, account: str) -> str:
    """O nome do perfil. "default" não diz nada: aí vale o apelido da conta, quando a pessoa deu um e pode ler."""
    if profile != "default":
        return profile
    try:
        aliases = cli.ask("iam", "list-account-aliases", timeout=30)["AccountAliases"]
    except PlaceError:
        aliases = []
    return aliases[0] if aliases else account


def found(session: Session, account: Account) -> list[Thing]:
    """O que o login não deixa ver fica de fora. Se não deixa ver nada, o erro é dito."""
    cli = session.cli(account, account.region or HOME)
    asks = (_databases, _clusters, _buckets, _warehouses, _serverless, _queues)
    answers = together([functools.partial(_allowed, ask, cli) for ask in asks])
    refused = [answer for answer in answers if isinstance(answer, Refusal)]
    if len(refused) == len(asks):
        raise refused[0]
    return [thing for answer in answers if isinstance(answer, list) for thing in answer]


def running(session: Session, account: Account) -> list[Deployment]:
    """Os pipelines que já estão nesta conta. A região de cada um sai do bucket dele: perguntar às pilhas de todas as regiões levaria um minuto."""
    session.owner(account)
    held = session.cli(account, HOME).ask("s3api", "list-buckets", "--prefix", _OURS)["Buckets"]
    regions = sorted({one["BucketRegion"] for one in held})
    return [one for some in together([functools.partial(_there, session, account, region) for region in regions]) for one in some]


def _there(session: Session, account: Account, region: str) -> list[Deployment]:
    cli, found = session.cli(account, region), []
    stacks = Stacks(cli, session.now, session.sleep)
    labels = [{one["Key"]: one["Value"] for one in stack.get("Tags") or ()} for stack in cli.ask("cloudformation", "describe-stacks")["Stacks"]]
    for name in sorted({one["racky-pipeline"] for one in labels if ports.labels(one.get("racky-pipeline", "")).items() <= one.items()}):
        held, app = stacks.look(f"racky-{name}-data"), stacks.look(f"racky-{name}-app")
        copy = ports.S3Files(session.access(account, region), held.names["bucket"]).get(record.COPY) if held and held.names else None
        if copy:
            found.append(record.read(copy, account))
            continue
        log = record.Record(Deployment("aws", name, account, region, app.version if app else "", 0.0, state="creating"), lambda _: None)
        log.only(record.standing(name, (held, app), cli.sign_ins(name)))
        log.know(held, app)
        log.note()
        found.append(log.deployment)
    return found


def _allowed(ask: Callable[[Cli], Iterator[Thing]], cli: Cli) -> list[Thing] | Refusal:
    try:
        return [thing for thing in ask(cli) if not thing.title.startswith(_OURS)]
    except Refusal as error:
        return error


def _databases(cli: Cli) -> Iterator[Thing]:
    for one in cli.ask("rds", "describe-db-instances")["DBInstances"]:
        if one["Engine"] == "postgres" and "Endpoint" in one and "DBClusterIdentifier" not in one:
            text = "Postgres on RDS" + ("" if one.get("PubliclyAccessible") else _CLOSED)
            yield Thing("aws_rds", one["DBInstanceIdentifier"], text, "postgres", _host(one["Endpoint"], one.get("DBName") or "postgres"))


def _clusters(cli: Cli) -> Iterator[Thing]:
    for one in cli.ask("rds", "describe-db-clusters")["DBClusters"]:
        if one["Engine"] == "aurora-postgresql" and one.get("Endpoint"):
            where = {"Address": one["Endpoint"], "Port": one["Port"]}
            yield Thing("aws_rds", one["DBClusterIdentifier"], "Aurora Postgres on RDS", "postgres",
                        _host(where, one.get("DatabaseName") or "postgres"))


def _buckets(cli: Cli) -> Iterator[Thing]:
    for one in cli.ask("s3api", "list-buckets")["Buckets"]:
        yield Thing("aws_s3", one["Name"], "S3 bucket", "s3", {"bucket": one["Name"]})


def _warehouses(cli: Cli) -> Iterator[Thing]:
    for one in cli.ask("redshift", "describe-clusters")["Clusters"]:
        if one.get("Endpoint"):  # ainda sendo criado não tem
            text = "Redshift" + ("" if one.get("PubliclyAccessible") else _CLOSED)
            yield Thing("aws_redshift", one["ClusterIdentifier"], text, "redshift", _host(one["Endpoint"], one["DBName"]))


def _serverless(cli: Cli) -> Iterator[Thing]:
    for one in cli.ask("redshift-serverless", "list-workgroups")["workgroups"]:
        if one.get("endpoint"):
            text = "Redshift Serverless" + ("" if one.get("publiclyAccessible") else _CLOSED)
            where = {"Address": one["endpoint"]["address"], "Port": one["endpoint"]["port"]}
            yield Thing("aws_redshift", one["workgroupName"], text, "redshift", _host(where, "dev"))


def _queues(cli: Cli) -> Iterator[Thing]:
    for url in (cli.ask("sqs", "list-queues") or {}).get("QueueUrls") or ():  # sem fila nenhuma a `aws` não escreve nada
        yield Thing("aws_sqs", url.rpartition("/")[2], "SQS queue", "sqs", {"url": url})


def _host(endpoint: Mapping[str, Any], database: str) -> dict[str, Any]:
    return {"host": endpoint["Address"], "port": endpoint["Port"], "database": database}
