"""A primeira vez num projeto de verdade, começada por uma pessoa. A ordem e o que olhar estão em `tests/live/first_run_gcp.md`.

É o código do app sem o app: `GcpDeployer` com o `gcloud` da pessoa, e o motor de verdade. Só muda o projeto depois que ela lê a lista inteira e
escreve "yes". `tests/test_gcp_first_run.py` faz o mesmo caminho no Google de mentira.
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
from unittest import mock

from racky import model
from racky.connect import auth
from racky.engine.core import Engine
from racky.engine.worker import InProcess
from racky.http import Client
from racky.places import package
from racky.places.base import Account, Approval, Deployment, Plan
from racky.places.gcp.deploy import GcpDeployer
from racky.places.gcp.names import webhook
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
''',
}
PACKAGES = "pydantic==2.12.0\n"  # tem código nativo: só o contêiner de verdade prova que ele abre lá
# O destino grava no bucket do próprio pipeline, com a identidade dele: nenhuma chave, e nenhuma conta em outro lugar.
FILES = {"racky": 1, "app": "own_files", "title": "Own files", "logo": "gcp_storage", "kind": "files",
         "settings": [{"name": "pipeline", "title": "Pipeline"}, {"name": "folder", "title": "Folder"}],
         "hosts": ["metadata.google.internal", "storage.googleapis.com"], "writes": {"how": ["append"], "every": "1m"}}
WRITES = '''import hashlib
import json

ME = "http://metadata.google.internal/computeMetadata/v1"
FILES = "https://storage.googleapis.com/upload/storage/v1/b"


def write(ctx, rows):
    google = {"metadata-flavor": "Google"}
    number = ctx.http.get(f"{ME}/project/numeric-project-id", headers=google).text
    token = ctx.http.get(f"{ME}/instance/service-accounts/default/token", headers=google).json()["access_token"]
    batch = hashlib.sha256(json.dumps(rows, default=str).encode()).hexdigest()[:16]  # the same batch, sent again, is the same file
    lines = [json.dumps({name: value for name, value in row.items() if name[0] != "_"}, default=str) for row in rows]
    ctx.http.post(f"{FILES}/{number}-racky-{ctx.config['pipeline']}/o", data="\\n".join(lines) + "\\n", repeat=True,
                  params={"uploadType": "media", "name": f"rows/{ctx.config['folder']}/{batch}.jsonl"},
                  headers={"authorization": f"Bearer {token}", "content-type": "application/x-ndjson"})
    return {"rows": len(rows)}
'''
PAGE = {"racky": 1, "app": "page", "title": "A page", "logo": "app", "kind": "site", "hosts": ["example.com"], "asks": {"every": "1h"},
        "gives": {"pages": {"key": ["address"], "fields": {
            "address": {"from": "address", "type": "text", "needed": True}, "title": {"from": "title", "type": "text"}}}}}
OPENS = '''from playwright.sync_api import sync_playwright


def fetch(ctx):
    with sync_playwright() as play:
        browser = play.chromium.launch()
        page = browser.new_page()
        page.goto("https://example.com/")
        yield {"pages": [{"address": page.url, "title": page.title()}]}
        browser.close()
'''


# O pipeline ----------------------------------------------------------------------------------------------------------------------------
def pipeline(shape: str, region: str, at: str, zone: str, limit: int) -> dict[str, Any]:
    """Nada aqui precisa de conta em outro lugar: uma fonte recebe o que `send` manda, e a outra é o câmbio do dia, que é público."""
    name = "first-run-daily" if shape == "daily" else "first-run"

    def file(id: str, after: list[str]) -> dict[str, Any]:
        return {"id": id, "kind": "destination", "title": f"File of {id}", "after": after, "connector": "own_files", "how": "append",
                "config": {"pipeline": name, "folder": id}}

    def rates(id: str, **more: Any) -> dict[str, Any]:
        return {"id": id, "kind": "source", "connector": "exchange_rates", "config": {"base": "USD", "currencies": "BRL, EUR"}, **more}

    where = {"racky": 1, "name": name, "place": "gcp", "region": region, "limits": {"events_per_day": limit}}
    if shape == "daily":
        right = {"id": "right", "kind": "check", "after": ["rates"], "rules": [{"rule": "above", "field": "rate", "value": 0}]}
        return {**where, "mode": "runs", "schedule": {"at": at, "zone": zone}, "nodes": [rates("rates"), right, file("rates-file", ["right"])]}
    fields = {"order_id": {"from": "id", "type": "id", "needed": True}, "total": {"from": "total", "type": "money", "decimal": "."},
              "note": {"from": "note", "type": "text"}}
    nodes = [{"id": "orders", "kind": "source", "title": "Orders", "connector": "webhook", "connection": "first-run-webhook",
              "start": {"webhook": True}, "config": {"key": "order_id", "fields": fields}},
             {"id": "clean", "kind": "step", "after": ["orders"], "code": "steps/clean.py"}, file("orders-file", ["clean"]),
             rates("rates", start={"every": "5m"}), file("rates-file", ["rates"])]
    if shape == "long":
        long = {"start": {"every": "30m"}, "timeout": 1200}
        nodes += [rates("far-rates", title="Rates in a container", runs="job", **long),
                  {"id": "page", "kind": "source", "title": "A page in a browser", "connector": "page", "runs": "browser", **long},
                  file("long-file", ["far-rates", "page"])]
    return {**where, "mode": "live", "nodes": nodes}


def new(given: argparse.Namespace, _: GcpDeployer) -> None:
    files = {"pipeline.json": json.dumps(pipeline(given.shape, given.region, given.at, given.zone, given.limit), indent=1),
             "steps/clean.py": STEPS[given.step], "requirements.txt": PACKAGES if given.step == "packages" else "",
             "connectors/own_files/connector.json": json.dumps(FILES), "connectors/own_files/connector.py": WRITES,
             "connectors/page/connector.json": json.dumps(PAGE), "connectors/page/connector.py": OPENS}
    for name, text in files.items():
        path = given.folder / "pipeline" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    if not (given.folder / "secret").exists():
        _keep(given.folder / "secret", secrets.token_urlsafe(32))
    print(f"Written: {given.folder / 'pipeline'}. Nothing was created in Google Cloud.")


# O projeto -----------------------------------------------------------------------------------------------------------------------------
def accounts(_: argparse.Namespace, deployer: GcpDeployer) -> None:
    for one in deployer.accounts():
        print(f"{one.id}: {one.problem or f'{one.name}, as {one.person}'}")


def found(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    for thing in deployer.found(_account(deployer, given.project)):
        print(f"{thing.title}: {thing.text}")


def plan(given: argparse.Namespace, deployer: GcpDeployer) -> Plan:
    asked = deployer.plan(model.load(given.folder / "pipeline"), _account(deployer, given.project), _made(given.folder))
    _show(asked, given.commands)
    return asked


def create(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    with mock.patch.object(package, "files", _broken) if given.broken else contextlib.nullcontext():
        _create(given, deployer)


def _create(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    asked = plan(given, deployer)
    loaded = model.load(given.folder / "pipeline")
    if not (yes := _yes(asked)):
        return
    secret, orders = (given.folder / "secret").read_text(), loaded.connectors.get("webhook")
    sign_in = {"kind": "key", "provider": "webhook", "webhook_secret": secret, "fields": {}, "signed_in_at": 0}
    connections = {"first-run-webhook": auth.allow(sign_in, loaded.name, orders)} if orders else {}
    began = time.monotonic()
    deployer.create(loaded, asked, yes, connections, _say(began), lambda done: _write(given.folder, done))
    print(f"Done in {time.monotonic() - began:.0f} seconds.")


def _broken(pipeline: model.Pipeline, place: str, real: Any = package.files) -> dict[str, bytes]:
    """O motor com um defeito na primeira linha: o contêiner não sobe, e quem tem de contar o motivo é o Racky."""
    return {**real(pipeline, place), "racky/engine/__init__.py": b"raise RuntimeError('broken on purpose')\n"}


def remove(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    done = _needed(given.folder)
    asked = deployer.removal(done.pipeline, done, given.data)
    _show(asked, given.commands)
    if not (yes := _yes(asked)):
        return
    left = deployer.remove(asked, done, yes, _say(time.monotonic()), lambda done: _write(given.folder, done))
    for item in left:
        print(f"{'Still there' if item.change == 'delete' else 'Kept'}: {item.service} {item.name}. {item.detail}")
    if not any(item.change == "delete" and item.logo.startswith("gcp_") for item in left):
        print("Removed.")
        if given.data:
            (given.folder / "made.json").unlink()


def _account(deployer: GcpDeployer, project: str) -> Account:
    account = next((one for one in deployer.accounts() if one.id == project), None)
    if account is None:
        raise PlaceError(f"Your sign-in does not see the project {project}.")
    return account


def _show(asked: Plan, commands: bool) -> None:
    for item in asked.items:
        print(f"{item.change:8}{item.service:21}{item.name}: {item.detail}{' (public)' if item.public else ''}")
    for text in (f"Project {asked.account.id}, {asked.region}. {asked.cost}", *asked.warnings):
        print(text)
    for name, text in asked.files.items() if commands else ():
        print(f"\n{name}\n{text}")


def _yes(asked: Plan) -> Approval | None:
    """O sim vale só para a lista que está na tela."""
    if input(f'Type "yes" to {asked.does} exactly this: ').strip() == "yes":
        return Approval(asked.hash, "first run", time.time())
    print("Nothing changed.")
    return None


def _say(began: float) -> Any:
    """Com a hora ao lado: quanto cada parte leva num projeto de verdade é uma das coisas que esta primeira vez conta."""
    return lambda text: print(f"  {time.monotonic() - began:4.0f}s  {text}", flush=True)


# O que está rodando --------------------------------------------------------------------------------------------------------------------
def send(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    """Um pedido como o de uma loja. A resposta 200 só vem depois que ele está na fila. `--large` põe 1 MB num campo que não é coluna."""
    hook = deployer.connect(_needed(given.folder)).secrets.get(webhook("orders")) or {}
    if "address" not in hook:
        raise PlaceError("The address is not ready yet. Try again in a minute.")
    headers = {"x-webhook-secret": "wrong" if given.wrong else (given.folder / "secret").read_text(), "webhook-id": f"order-{given.number}"}
    order = {"id": given.number, "total": f"{given.number}.50", "note": given.note, "photo": "x" * 1_000_000 if given.large else ""}
    with contextlib.closing(Client(tries=1, timeout=30.0)) as client:
        answer = client.post(hook["address"], json=order, headers=headers, ok=range(600))
        print(f"{answer.status} in {answer.seconds:.1f} seconds")


def look(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    done = _needed(given.folder)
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
        print(f"Crash at {time.strftime('%H:%M:%S', time.localtime(crash['at']))} in {crash['where']}: {crash['kind']} {crash['text'][:300]}")


def rows(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    """As linhas que o pipeline gravou no bucket dele."""
    files = deployer.connect(_needed(given.folder)).files
    for file in files.list(f"rows/{given.destination}/"):
        print((files.get(file.key) or b"").decode(), end="")


def release(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    """Depois do conserto: o que o motor separou volta para a fila."""
    place = deployer.connect(_needed(given.folder))
    with contextlib.closing(Engine(place, model.load(given.folder / "pipeline"), InProcess())) as engine:
        for doc in place.state.list("incident"):
            print(f"{doc.data['title']}: {engine.release(doc.key)} sent back")


def pause(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    deployer.pause(_needed(given.folder), True)
    print("Paused.")


def resume(given: argparse.Namespace, deployer: GcpDeployer) -> None:
    deployer.pause(_needed(given.folder), False)
    print("Running.")


# O que fica neste Mac ------------------------------------------------------------------------------------------------------------------
def _keep(path: Path, text: str) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        file.write(text)


def _write(folder: Path, done: Deployment) -> None:
    _keep(folder / "made.json", json.dumps(dataclasses.asdict(done), indent=1))


def _made(folder: Path) -> Deployment | None:
    path = folder / "made.json"
    if not path.exists():
        return None
    kept = json.loads(path.read_text("utf-8"))
    return Deployment(**{**kept, "account": Account(**kept["account"]), "things": tuple(kept["things"])})


def _needed(folder: Path) -> Deployment:
    made = _made(folder)
    if made is None:
        raise PlaceError(f"There is no made.json in {folder}: nothing was created from this folder.")
    return made


def parser() -> argparse.ArgumentParser:
    commands = argparse.ArgumentParser(prog="first-run", description="The first run of a pipeline in a real Google Cloud project.")
    every = commands.add_subparsers(required=True, metavar="command")
    for do in (accounts, found, new, plan, create, send, look, rows, release, pause, resume, remove):
        one = every.add_parser(do.__name__)
        one.set_defaults(do=do)
        if do not in (accounts, found):
            one.add_argument("folder", type=Path)
        if do in (found, plan, create):
            one.add_argument("--project", required=True)
        if do in (plan, create, remove):
            one.add_argument("--commands", action="store_true")
        if do is create:
            one.add_argument("--broken", action="store_true")
        if do is new:
            one.add_argument("--region", default="us-central1")
            one.add_argument("--shape", choices=SHAPES, default="live")
            one.add_argument("--step", choices=STEPS, default="breaks")
            one.add_argument("--limit", type=int, default=1000)
            one.add_argument("--at", default="06:00")
            one.add_argument("--zone", default="America/Sao_Paulo")
        elif do is send:
            one.add_argument("number", type=int)
            one.add_argument("--note", default="")
            one.add_argument("--large", action="store_true")
            one.add_argument("--wrong", action="store_true")
        elif do is look:
            one.add_argument("--hours", type=float, default=1)
        elif do is rows:
            one.add_argument("destination")
        elif do is remove:
            one.add_argument("--data", action="store_true")
    return commands


def main(arguments: Sequence[str] | None = None, deployer: GcpDeployer | None = None) -> int:
    given = parser().parse_args(arguments)
    try:
        given.do(given, deployer or GcpDeployer())
    except PlaceError as error:
        print(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
