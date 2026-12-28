"""O plano: o que o pipeline pede, o que já existe na conta e quanto custa. Só lê.

A lista sai do próprio molde (`template.Part`), e o molde vai inteiro no plano: quem cria usa o que a pessoa aprovou, sem montar de novo.
Uma troca que perderia o que está dentro (`replace`) nunca está num plano: os nomes do que guarda dado não mudam, e se a AWS pedir uma, para tudo.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from racky.model import Connector, Pipeline
from racky.places import package, repair
from racky.places.aws import cost, packages, ports, retention, template
from racky.places.aws.cloudformation import Live, Stacks
from racky.places.aws.session import HOME, Cli, Refusal, Session, together
from racky.places.aws.template import many
from racky.places.base import Account, CommandFailed, Deployment, Item, Plan, SignInNeeded
from racky.ports import PlaceError

_NETWORKS = 5       # quantas redes por região a AWS deixa, até a pessoa pedir mais
_ROOM = 120         # execuções livres para poder reservar 20: a AWS não deixa sobrarem menos de 100


@dataclass(frozen=True, slots=True)
class Seen:
    """O que a conta tem deste pipeline."""

    data: Live | None
    app: Live | None
    secrets: Mapping[str, list[str]]  # os logins guardados no Parameter Store, com os parâmetros de cada um
    free: int                # execuções de função que ainda dá para reservar
    networks: int
    runs: str | None         # o SHA-256 do código que vale agora, da ficha `meta/code`
    closes: str              # o dia em que a AWS fecha uma conta do plano grátis; vazio nas outras
    retention: str           # `retention.look`; vazio sem o conserto


def plan(session: Session, pipeline: Pipeline, account: Account, current: Deployment | None, content: dict[str, bytes]) -> tuple[Plan, Seen]:
    """O plano, e o que ele viu na conta: quem cria olha de novo e confere que ainda é a mesma."""
    region = pipeline.region or ""
    _allowed(account, region, current)
    cli = session.cli(account, region)
    session.owner(account)
    try:
        seen = look(session, cli, account, pipeline)
    except SignInNeeded:  # o login vale: acabou de responder em HOME
        raise PlaceError(f"AWS did not take this sign-in in {region}. Turn that region on in the account, or use another one.") from None
    room = seen.free >= _ROOM or bool(seen.app and "ReservedConcurrentExecutions" in _properties(seen.app, "Receive"))
    here = template.Here(pipeline, account.id, region, packages.engine(content), room)
    stacks = (template.data(here), template.app(here))
    if not all(stack.fits() for stack in stacks):
        raise PlaceError("This pipeline has more nodes than AWS takes in one list. Split it in two pipelines.")
    price, sha256 = cost.price(pipeline, here.memory / 1024, here.events), package.digest(content)
    code = _code(pipeline, content, seen, sha256)
    items = [*_rows(stacks[0], seen.data), *_rows(stacks[1], seen.app), *_secrets(pipeline, seen),
             *(_stack(stack, live) for stack, live in zip(stacks, (seen.data, seen.app), strict=True)),
             *retention.row(seen.retention)]
    only_code = code.change == "update" and all(item.change == "keep" for item in items)
    warnings = tuple(_warnings(here, seen, current, price, items))
    files = {} if only_code else {f"{stack.name}.json": stack.body() for stack in stacks}
    return Plan("aws", pipeline.name, account, region, sha256[:12], (code,) if only_code else (*items, code), price.words, warnings,
                does="code" if only_code else "create", files=files, facts={"runs": seen.runs}, code=sha256,
                steps=tuple(_steps(here, seen))), seen


def look(session: Session, cli: Cli, account: Account, pipeline: Pipeline) -> Seen:
    stacks = Stacks(cli, session.now, session.sleep)
    repairs = repair.cap(pipeline) > 0
    network = repairs or any(node.runs != "function" for node in pipeline.nodes)
    data, app, stored, limits, networks, closes, kept = together([
        lambda: stacks.look(f"racky-{pipeline.name}-data"), lambda: stacks.look(f"racky-{pipeline.name}-app"),
        lambda: cli.sign_ins(pipeline.name), lambda: cli.ask("lambda", "get-account-settings")["AccountLimit"],
        lambda: len(cli.ask("ec2", "describe-vpcs")["Vpcs"]) if network else 0,
        lambda: _closes(session.cli(account, HOME)), lambda: retention.look(cli) if repairs else ""])
    for live in (data, app):
        if live:
            live.check(ports.labels(pipeline.name))
            if live.broken:
                raise PlaceError("AWS stopped in the middle of this pipeline before. Remove the pipeline, then create it again.")
    code = ports.DynamoState(session.access(account, cli.region), data.names["table"], session.now).get("meta", "code") if data else None
    return Seen(data, app, stored, limits["UnreservedConcurrentExecutions"], networks, code.data["sha256"] if code else None, closes, kept)


def _allowed(account: Account, region: str, current: Deployment | None) -> None:
    if region.startswith(("cn-", "us-gov-", "us-iso")):
        raise PlaceError("Racky works with the public regions of AWS only.")
    if current and (current.account.id, current.region) != (account.id, region):
        raise PlaceError(f"This pipeline is already in {current.region}, in the account {current.account.id}. Remove it there first.")


def _closes(cli: Cli) -> str:
    """Só um aviso: um login que não pode perguntar, ou uma ferramenta que ainda não conhece a pergunta, fica sem ele."""
    try:
        said = cli.ask("freetier", "get-account-plan-state")
    except (Refusal, CommandFailed):
        return ""
    if said["accountPlanType"] != "FREE" or not said.get("accountPlanExpirationDate"):
        return ""
    day = dt.datetime.fromisoformat(said["accountPlanExpirationDate"])
    return f"{day:%B} {day.day}, {day.year}"


def _properties(live: Live, id: str) -> Mapping[str, Any]:
    return live.resources.get(id, {}).get("Properties", {})


# As linhas ---------------------------------------------------------------------------------------------------------------------------
def _rows(stack: template.Stack, live: Live | None) -> Iterator[Item]:
    """Cada linha do molde novo comparada com o que está de pé, e as que só existem no de pé: essas saem."""
    old, rows = (live.resources, live.rows) if live else ({}, [])
    new = json.loads(stack.body())["Resources"]
    for part in stack.parts:
        was = {id for row in rows if set(row["makes"]) & set(part.makes) for id in row["makes"]}
        same = all(old.get(id) == new[id] for id in part.makes) and was <= set(new)
        change = "keep" if same else "update" if was else "create"
        yield Item(part.logo, part.service, part.name, part.detail, change, part.public, part.keeps)
    for row in rows:
        if not set(row["makes"]) & set(new):
            yield Item(row["logo"], row["service"], row["name"], "Not used any more", "delete", row["public"], row["keeps"])


def _secrets(pipeline: Pipeline, seen: Seen) -> Iterator[Item]:
    """Uma por conexão, e uma por endereço de aviso, que o motor cria sozinho quando registra o endereço no app."""
    users: dict[str, dict[str, Connector]] = {}
    for node in pipeline.nodes:
        if node.connection:
            users.setdefault(node.connection, {})[node.connector or ""] = pipeline.connectors[node.connector or ""]
    wanted = {name: _goes(apps.values()) for name, apps in users.items()}
    wanted |= {f"webhook-{node.id}": f"The key of the public address of {node.title}, encrypted" for node in pipeline.of("source") if node.webhook}
    for name, detail in wanted.items():
        yield Item("aws_secrets", "Parameter Store", f"/racky/{pipeline.name}/{name}", detail, "keep" if name in seen.secrets else "create")
    for name in sorted(seen.secrets.keys() - wanted):
        yield Item("aws_secrets", "Parameter Store", f"/racky/{pipeline.name}/{name}", "Not used any more", "delete")


def _goes(apps: Iterable[Connector]) -> str:
    """De quem é a credencial e para onde ela vai: todos os endereços, porque é isto que a pessoa aprova."""
    hosts = sorted({_host(host) for app in apps for host in app.hosts})
    where = f"goes only to {template.listed(hosts)}" if hosts else "only checks what arrives and goes nowhere"
    return f"Your {template.listed(app.title for app in apps)} sign-in, {where}"


def _host(host: str) -> str:
    """O nome da loja ou do servidor está na conexão, que não chega ao plano: de `{shop}.myshopify.com` ele só sabe o pedaço fixo."""
    fixed = re.sub(r"\{\w+\}\.?", "", host)
    return host if fixed == host else f"your {fixed} address" if fixed else "the address you typed when you signed in"


def _code(pipeline: Pipeline, content: Mapping[str, bytes], seen: Seen, sha256: str) -> Item:
    steps, apps = sum(node.kind == "step" for node in pipeline.nodes), len({node.connector for node in pipeline.nodes if node.connector})
    detail = f"{many(steps, 'step')} and {many(apps, 'connector')}"
    if content.get(packages.LIST, b"").strip():
        detail += ", with the packages of requirements.txt"
    return Item("aws_lambda", "Code", sha256[:12], detail, "create" if not seen.app else "keep" if sha256 == seen.runs else "update")


def _stack(stack: template.Stack, live: Live | None) -> Item:
    what = "Keeps the data together" if stack.name.endswith("-data") else "Keeps everything that runs together, so it all leaves at once"
    changed = live is not None and not live.runs(stack.body())
    return Item("aws_cloudformation", "CloudFormation", stack.name, what, "update" if changed else "keep" if live else "create")


def _warnings(here: template.Here, seen: Seen, current: Deployment | None, price: cost.Price, items: Iterable[Item]) -> Iterator[str]:
    yield price.counts
    if here.region != HOME:
        yield f"The price uses the AWS list for {HOME}. In {here.region} it can be up to twice as much."
    yield f"After {here.events:,} events in a day this pipeline pauses and asks you. What arrives waits, none lost."
    for item in items:
        if item.change == "delete" and item.public:
            yield f"The public address of {item.name} closes for good. Apps that still send events to it will get errors."
        elif item.change == "delete" and (item.keeps or item.service == "Parameter Store"):
            yield f"{item.service} {item.name} is erased for good."
        elif item.change == "delete" and item.service == "VPC" and item.name.endswith("-judge"):
            yield template.SLOW
    if here.repairs:
        yield repair.promise(here.pipeline)
        yield repair.ALONE
        yield from retention.warnings(seen.retention, here.region)
    for one in here.folders:
        does, which = "read and write" if one.writes else "read", f"files that begin with {one.start}" if one.start else "every file"
        yield f"{one.who} has no key of its own, so this pipeline gets to {does} {which} in your bucket {one.bucket}."
    if seen.closes:
        yield (f"This account is on the AWS free plan. AWS closes it on {seen.closes}, or before if its credits end, and this pipeline "
               "stops. Move the account to the paid plan to keep it.")
    if seen.app and not current:
        yield "This pipeline is already in this account, put there from somewhere else. This changes it."
    elif seen.data and not seen.app:
        yield "The files and the table this pipeline had before are still in the account. It starts again from them."
    if not here.room:
        yield "This account runs few functions at a time, so many events at once wait in the queue. Service Quotas in AWS can raise it."
    new = {*(["Network"] if here.long else []), *(["JudgeNetwork"] if here.repairs else [])} - set(seen.app.resources if seen.app else ())
    if new and seen.networks + len(new) > _NETWORKS:
        yield (f"This account has {seen.networks} networks in {here.region}, and AWS usually stops at {_NETWORKS}. "
               "Service Quotas in AWS can raise it.")


def _steps(here: template.Here, seen: Seen) -> Iterator[dict[str, str]]:
    """Os termos do modelo só a pessoa pode aceitar, e a AWS os dá por aceitos na primeira mensagem dela."""
    yield from retention.steps(seen.retention)
    if here.repairs and not (seen.app and "Think" in seen.app.resources):
        yield {"title": "Open Amazon Bedrock", "url": f"https://console.aws.amazon.com/bedrock/home?region={here.region}",
               "text": f"Before the first fix, open {repair.TITLE} in the model catalog and send it one message. That accepts its terms."}
