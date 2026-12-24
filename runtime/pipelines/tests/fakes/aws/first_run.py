"""A primeira vez numa conta de verdade, começada por uma pessoa. A ordem e o que olhar estão em `tests/live/first_run_aws.md`.

É o código do app sem o app: `AwsDeployer` com a `aws` da pessoa, e o motor de verdade. Só muda a conta depois que ela lê a lista inteira e
escreve "yes". `tests/test_aws_first_run.py` faz o mesmo caminho na AWS de mentira.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import secrets
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from racky import model
from racky.engine.core import Engine
from racky.engine.worker import InProcess
from racky.http import Client
from racky.places.aws.build import Unfinished
from racky.places.aws.deploy import AwsDeployer
from racky.places.base import Account, Approval, Deployment, Plan
from racky.ports import PlaceError

SHAPES = ("live", "long", "daily")
STEPS = {
    "breaks": '''import os


def clean(row):
    if row.get("note") == "break":
        os._exit(1)  # the program dies in the middle, like when memory runs out
    return row
''',
    "works": '''def clean(row):
    return {**row, "note": (row.get("note") or "").upper()}
''',
    "packages": '''from pydantic import TypeAdapter


def clean(row):
    return {**row, "note": TypeAdapter(str).validate_python(row.get("note") or "").title()}
'''}
PACKAGES = "pydantic==2.12.0\n"  # tem código nativo: só a função de verdade prova que ele abre lá
PAGE = {"racky": 1, "app": "page", "title": "A page", "logo": "app", "kind": "site", "hosts": ["example.com"], "asks": {"every": "1h"},
        "gives": {"pages": {"key": ["address"], "fields": {
            "address": {"from": "address", "type": "text", "needed": True}, "title": {"from": "title", "type": "text"}}}}}
OPENS = '''from playwright.sync_api import sync_playwright


def fetch(ctx):
    with sync_playwright() as play:
        browser = play.chromium.launch(args=["--disable-dev-shm-usage"])  # Fargate gives 64 MB of shared memory
        page = browser.new_page()
        page.goto("https://example.com/")
        yield {"pages": [{"address": page.url, "title": page.title()}]}
        browser.close()
'''


# O pipeline ----------------------------------------------------------------------------------------------------------------------------
def pipeline(shape: str, bucket: str, region: str, at: str, zone: str) -> dict[str, Any]:
    """Nada aqui precisa de conta em outro lugar: uma fonte recebe o que `send` manda, e a outra é o câmbio do dia, que é público."""
    def file(id: str, after: list[str], end: str = "csv") -> dict[str, Any]:
        return {"id": id, "kind": "destination", "title": id.replace("-", " ").capitalize(), "after": after, "connector": "s3", "how": "append",
                "config": {"bucket": bucket, "region": region, "path": f"{id}/{{date}}.{end}"}}

    def rates(id: str, **more: Any) -> dict[str, Any]:
        return {"id": id, "kind": "source", "connector": "exchange_rates", "config": {"base": "USD", "currencies": "BRL, EUR"}, **more}

    where = {"racky": 1, "place": "aws", "region": region}
    if shape == "daily":
        right = {"id": "right", "kind": "check", "after": ["rates"], "rules": [{"rule": "above", "field": "rate", "value": 0}]}
        return {**where, "name": "first-run-daily", "mode": "runs", "schedule": {"at": at, "zone": zone},
                "nodes": [rates("rates"), right, file("rates-file", ["right"])]}
    fields = {"order_id": {"from": "id", "type": "id", "needed": True}, "total": {"from": "total", "type": "money", "decimal": "."},
              "note": {"from": "note", "type": "text"}}
    nodes = [{"id": "orders", "kind": "source", "title": "Orders", "connector": "webhook", "connection": "first-run-webhook",
              "start": {"webhook": True}, "config": {"key": "order_id", "fields": fields}},
             {"id": "clean", "kind": "step", "after": ["orders"], "code": "steps/clean.py"}, file("orders-file", ["clean"]),
             rates("rates", start={"every": "5m"}), file("rates-file", ["rates"])]
    if shape == "long":
        long = {"start": {"every": "30m"}, "timeout": 1200}
        nodes += [rates("far-rates", title="Far rates", runs="job", **long),
                  {"id": "page", "kind": "source", "title": "Example page", "connector": "page", "runs": "browser", **long},
                  file("long-file", ["far-rates", "page"], "jsonl")]
    return {**where, "name": "first-run", "mode": "live", "nodes": nodes}


def new(given: argparse.Namespace, _: AwsDeployer) -> None:
    """O conector do S3 vai copiado, sem o login: assim quem grava é o papel do pipeline, que só uma conta de verdade prova."""
    told, code = ((model.LIBRARY / "s3" / name).read_text("utf-8") for name in ("connector.json", "connector.py"))
    files = {"pipeline.json": json.dumps(pipeline(given.shape, given.bucket, given.region, given.at, given.zone), indent=1),
             "connectors/s3/connector.json": json.dumps({name: value for name, value in json.loads(told).items() if name != "auth"}),
             "connectors/s3/connector.py": code, "steps/clean.py": STEPS[given.step],
             "requirements.txt": PACKAGES if given.step == "packages" else "",
             "connectors/page/connector.json": json.dumps(PAGE), "connectors/page/connector.py": OPENS}
    for name, text in files.items():
        path = given.folder / "pipeline" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    if not (given.folder / "secret").exists():
        _keep(given.folder / "secret", secrets.token_urlsafe(32))
    print(f"Written: {given.folder / 'pipeline'}. Nothing was created in AWS.")


# A conta -------------------------------------------------------------------------------------------------------------------------------
def accounts(_: argparse.Namespace, deployer: AwsDeployer) -> None:
    for one in deployer.accounts():
        print(f"{one.choice}: {one.problem or 'account ' + one.id + ', as ' + one.person}")


def found(given: argparse.Namespace, deployer: AwsDeployer) -> None:
    for thing in deployer.found(_account(deployer, given.profile)):
        print(f"{thing.title}: {thing.text}")


def plan(given: argparse.Namespace, deployer: AwsDeployer) -> Plan:
    made = _made(given.folder)
    asked = deployer.plan(model.load(given.folder / "pipeline"), _account(deployer, given.profile), made and made[0])
    _show(asked)
    return asked


def create(given: argparse.Namespace, deployer: AwsDeployer) -> None:
    asked = plan(given, deployer)
    loaded = model.load(given.folder / "pipeline")
    if not (yes := _yes(asked)):
        return
    secret = (given.folder / "secret").read_text()
    sign_in = {"kind": "key", "provider": "webhook", "webhook_secret": secret, "fields": {}, "signed_in_at": 0}
    began = time.monotonic()
    try:
        done = deployer.create(loaded, asked, yes, {"first-run-webhook": sign_in}, lambda text: print(f"  {text}", flush=True))
    except Unfinished as error:
        _write(given.folder, error.deployment, "")
        raise
    _write(given.folder, done, "")  # se o endereço falhar, o que foi criado já está anotado
    if done.address:
        with contextlib.closing(Engine(deployer.connect(done), loaded, InProcess())) as engine:
            _write(given.folder, done, engine.register("orders", done.address))
    print(f"Done in {time.monotonic() - began:.0f} seconds.")


def remove(given: argparse.Namespace, deployer: AwsDeployer) -> None:
    done, _ = _needed(given.folder)
    asked = deployer.removal(done.pipeline, done, given.data)
    _show(asked)
    if yes := _yes(asked):
        deployer.remove(asked, done, yes, lambda text: print(f"  {text}", flush=True))
        (given.folder / "made.json").unlink()
        print("Removed.")


def _account(deployer: AwsDeployer, profile: str) -> Account:
    account = next((one for one in deployer.accounts() if one.choice == profile), None)
    if account is None or account.problem:
        raise PlaceError(f"The profile {profile} cannot be used: {account.problem if account else 'the AWS tool does not know it'}.")
    return account


def _show(asked: Plan) -> None:
    for item in asked.items:
        print(f"{item.change:8}{item.service:17}{item.name}: {item.detail}{' (public)' if item.public else ''}")
    for text in (f"Account {asked.account.id}, {asked.region}. {asked.cost}", *asked.warnings):
        print(text)


def _yes(asked: Plan) -> Approval | None:
    """O sim vale só para a lista que está na tela."""
    if input(f'Type "yes" to {asked.does} exactly this: ').strip() == "yes":
        return Approval(asked.hash, "first run", time.time())
    print("Nothing changed.")
    return None


# O que está rodando --------------------------------------------------------------------------------------------------------------------
def send(given: argparse.Namespace, _: AwsDeployer) -> None:
    """Um pedido como o de uma loja. A resposta 200 só vem depois que ele está na fila. `--large` põe 1 MB num campo que não é coluna."""
    _, address = _needed(given.folder)
    headers = {"x-webhook-secret": "wrong" if given.wrong else (given.folder / "secret").read_text(), "webhook-id": f"order-{given.number}"}
    order = {"id": given.number, "total": f"{given.number}.50", "note": given.note, "photo": "x" * 1_000_000 if given.large else ""}
    with contextlib.closing(Client(tries=1, timeout=30.0)) as client:
        print(client.post(address, json=order, headers=headers, ok=range(600)).status)


def look(given: argparse.Namespace, deployer: AwsDeployer) -> None:
    done, _ = _needed(given.folder)
    place = deployer.connect(done)
    depth = place.queue.depth()
    print(f"Queue: {depth.waiting} waiting, {depth.working} working, {depth.dead} given up")
    if paused := place.state.get("meta", "paused"):
        print(f"Paused: {paused.data['why']}")
    for doc in place.state.list("node"):
        print(f"{doc.key}: {doc.data.get('rows', 0)} rows")
    for doc in place.state.list("run"):
        nodes = ", ".join(f"{id} {node['state']}" for id, node in doc.data["nodes"].items())
        print(f"Run {doc.data['id']}: {doc.data['state']}, {nodes}")
    for doc in place.state.list("incident"):
        print(f"Incident, {doc.data.get('state')}: {doc.data['title']}. {doc.data['text']}")
    for crash in deployer.crashes(done, time.time() - 3600 * given.hours):
        at = time.strftime("%H:%M:%S", time.localtime(crash["at"]))
        print(f"Crash at {at} in {crash['where']}: {crash['kind']} {crash['text'][:300]}")


def release(given: argparse.Namespace, deployer: AwsDeployer) -> None:
    """Depois do conserto: o que o motor separou volta para a fila."""
    place = deployer.connect(_needed(given.folder)[0])
    with contextlib.closing(Engine(place, model.load(given.folder / "pipeline"), InProcess())) as engine:
        for doc in place.state.list("incident"):
            print(f"{doc.data['title']}: {engine.release(doc.key)} sent back")


def pause(given: argparse.Namespace, deployer: AwsDeployer) -> None:
    deployer.pause(_needed(given.folder)[0], True)
    print("Paused.")


def resume(given: argparse.Namespace, deployer: AwsDeployer) -> None:
    deployer.pause(_needed(given.folder)[0], False)
    print("Running.")


# O que fica neste Mac ------------------------------------------------------------------------------------------------------------------
def _keep(path: Path, text: str) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        file.write(text)


def _write(folder: Path, done: Deployment, address: str) -> None:
    _keep(folder / "made.json", json.dumps({"deployment": dataclasses.asdict(done), "address": address}, indent=1))


def _made(folder: Path) -> tuple[Deployment, str] | None:
    path = folder / "made.json"
    if not path.exists():
        return None
    kept = json.loads(path.read_text("utf-8"))
    return Deployment(**{**kept["deployment"], "account": Account(**kept["deployment"]["account"])}), kept["address"]


def _needed(folder: Path) -> tuple[Deployment, str]:
    made = _made(folder)
    if made is None:
        raise PlaceError(f"There is no made.json in {folder}: nothing was created from this folder.")
    return made


def parser() -> argparse.ArgumentParser:
    commands = argparse.ArgumentParser(prog="first-run", description="The first run of a pipeline in a real AWS account.")
    every = commands.add_subparsers(required=True, metavar="command")
    for do in (accounts, found, new, plan, create, send, look, release, pause, resume, remove):
        one = every.add_parser(do.__name__)
        one.set_defaults(do=do)
        if do not in (accounts, found):
            one.add_argument("folder", type=Path)
        if do in (found, plan, create):
            one.add_argument("--profile", required=True)
        if do is new:
            one.add_argument("--bucket", required=True)
            one.add_argument("--region", default="us-east-1")
            one.add_argument("--shape", choices=SHAPES, default="live")
            one.add_argument("--step", choices=STEPS, default="breaks")
            one.add_argument("--at", default="06:00")
            one.add_argument("--zone", default="America/Sao_Paulo")
        elif do is send:
            one.add_argument("number", type=int)
            one.add_argument("--note", default="")
            one.add_argument("--large", action="store_true")
            one.add_argument("--wrong", action="store_true")
        elif do is look:
            one.add_argument("--hours", type=float, default=1)
        elif do is remove:
            one.add_argument("--data", action="store_true")
    return commands


def main(arguments: Sequence[str] | None = None, deployer: AwsDeployer | None = None) -> int:
    given = parser().parse_args(arguments)
    try:
        given.do(given, deployer or AwsDeployer())
    except PlaceError as error:
        print(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
