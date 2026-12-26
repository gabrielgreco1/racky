"""A primeira vez numa conta de verdade, começada por uma pessoa. A ordem e o que olhar estão em `tests/live/first_run_azure.md`.

É o código do app sem o app: `AzureDeployer` com o `az` da pessoa, e o motor de verdade. A conta só muda depois que ela lê a lista inteira e
escreve "yes". `tests/test_azure_first_run.py` faz o mesmo caminho no Azure de mentira.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import secrets
import sys
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from racky import model
from racky.connect import auth
from racky.engine.core import Engine
from racky.engine.worker import InProcess
from racky.http import Client
from racky.places.azure.deploy import AzureDeployer
from racky.places.base import Account, Approval, CommandFailed, Deployment, Item, Plan
from racky.ports import PlaceError

NAMES = {"live": "first-run", "browser": "first-run", "daily": "first-run-daily"}  # o nome do pipeline de cada forma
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
PACKAGES = "pydantic==2.12.0\n"  # tem código nativo: só o Azure de verdade prova que ele abre lá
TABLE = {"racky": 1, "app": "kept", "title": "Kept rows", "logo": "app", "kind": "database", "writes": {"how": ["merge"]}}
KEEPS = '''def write(ctx, rows):
    ctx.log(f"{len(rows)} rows")  # the pipeline keeps every row in its own table, and "look" reads them there
'''
PAGE = {"racky": 1, "app": "page", "title": "A page", "logo": "app", "kind": "site", "hosts": ["example.com"], "asks": {"every": "1h"},
        "gives": {"pages": {"key": ["address"], "fields": {
            "address": {"from": "address", "type": "text", "needed": True}, "title": {"from": "title", "type": "text"}}}}}
OPENS = '''from playwright.sync_api import sync_playwright


def fetch(ctx):
    with sync_playwright() as play:
        browser = play.chromium.launch(args=["--disable-dev-shm-usage"])  # a container has little shared memory
        page = browser.new_page()
        page.goto("https://example.com/")
        yield {"pages": [{"address": page.url, "title": page.title()}]}
        browser.close()
'''


# O pipeline ----------------------------------------------------------------------------------------------------------------------------
def pipeline(shape: str, region: str, limit: int, at: str, zone: str) -> dict[str, Any]:
    """Nada aqui precisa de conta em outro lugar: uma fonte recebe o que `send` manda, e a outra é o câmbio do dia, que é público."""
    def table(id: str, after: str, *key: str) -> dict[str, Any]:
        return {"id": id, "kind": "destination", "after": [after], "connector": "kept", "key": list(key)}

    def rates(**more: Any) -> dict[str, Any]:
        return {"id": "rates", "kind": "source", "connector": "exchange_rates", "config": {"base": "USD", "currencies": "BRL, EUR"}, **more}

    about = {"racky": 1, "name": NAMES[shape], "place": "azure", "region": region, "limits": {"events_per_day": limit}}
    day = "date", "base", "currency"
    if shape == "daily":
        right = {"id": "right", "kind": "check", "after": ["rates"], "rules": [{"rule": "above", "field": "rate", "value": 0}]}
        return {**about, "mode": "runs", "schedule": {"at": at, "zone": zone},
                "nodes": [rates(runs="job", timeout=600), right, table("rates-table", "right", *day)]}
    fields = {"order_id": {"from": "id", "type": "id", "needed": True}, "total": {"from": "total", "type": "money", "decimal": "."},
              "note": {"from": "note", "type": "text"}}
    nodes = [{"id": "orders", "kind": "source", "connector": "webhook", "connection": "first-run-webhook", "start": {"webhook": True},
              "config": {"key": "order_id", "fields": fields}},
             {"id": "clean", "kind": "step", "after": ["orders"], "code": "steps/clean.py"}, table("orders-table", "clean", "order_id"),
             rates(start={"every": "5m"}), table("rates-table", "rates", *day)]
    if shape == "browser":
        nodes += [{"id": "page", "kind": "source", "connector": "page", "runs": "browser", "timeout": 600, "start": {"every": "30m"}},
                  table("page-table", "page", "address")]
    return {**about, "mode": "live", "nodes": nodes}


def new(given: argparse.Namespace, _: AzureDeployer) -> None:
    files = {"pipeline.json": json.dumps(pipeline(given.shape, given.region, given.limit, given.at, given.zone), indent=1),
             "steps/clean.py": STEPS[given.step], "requirements.txt": PACKAGES if given.step == "packages" else "",
             "connectors/kept/connector.json": json.dumps(TABLE), "connectors/kept/connector.py": KEEPS,
             "connectors/page/connector.json": json.dumps(PAGE), "connectors/page/connector.py": OPENS}
    for name, text in files.items():
        path = given.folder / "pipeline" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if not (given.folder / "secret").exists():
        _keep(given.folder / "secret", secrets.token_urlsafe(32))
    print(f"Written: {given.folder / 'pipeline'}. Nothing was created in Azure.")


# A conta -------------------------------------------------------------------------------------------------------------------------------
def accounts(_: argparse.Namespace, deployer: AzureDeployer) -> None:
    for one in deployer.accounts():
        print(f"{one.id}: {one.name}, as {one.person}. {one.problem or 'Ready'}")


def found(given: argparse.Namespace, deployer: AzureDeployer) -> None:
    for thing in deployer.found(_account(deployer, given.subscription)):
        print(f"{thing.title}: {thing.text}")


def running(given: argparse.Namespace, deployer: AzureDeployer) -> None:
    for one in deployer.running(_account(deployer, given.subscription)):
        print(f"{one.pipeline}: {one.state}, {one.version or 'no code yet'}")


def plan(given: argparse.Namespace, deployer: AzureDeployer) -> Plan:
    asked = deployer.plan(model.load(given.folder / "pipeline"), _account(deployer, given.subscription), _made(given.folder)[0])
    _show(asked)
    return asked


def create(given: argparse.Namespace, deployer: AzureDeployer) -> None:
    asked, loaded = plan(given, deployer), model.load(given.folder / "pipeline")
    if not (yes := _yes(asked)):
        return
    sign_in = {"kind": "key", "provider": "webhook", "fields": {"webhook_secret": (given.folder / "secret").read_text()}, "signed_in_at": 0}
    receives = [node for node in loaded.of("source") if node.webhook]
    signed = {node.connection or "": auth.allow(sign_in, loaded.name, loaded.connectors[node.connector or ""]) for node in receives}
    began = time.monotonic()
    done = deployer.create(loaded, asked, yes, signed, _say, lambda one: _write(given.folder, one, ""))
    vault = deployer.connect(done).secrets
    for node in receives:
        while not (paper := vault.get(f"webhook-{node.id}")):  # o endereço nasce lá dentro, na primeira mensagem da fila
            time.sleep(5)
        _write(given.folder, done, paper["address"])
    print(f"Done in {time.monotonic() - began:.0f} seconds.")


def remove(given: argparse.Namespace, deployer: AzureDeployer) -> None:
    done, _ = _needed(given.folder)
    asked = deployer.removal(done.pipeline, done, given.data)
    _show(asked)
    if yes := _yes(asked):
        left = deployer.remove(asked, done, yes, _say, lambda one: _write(given.folder, one, ""))
        (given.folder / "made.json").unlink()
        _lines(left)
        print("Removed. Some things are still there." if left else "Removed. Nothing left.")


def _account(deployer: AzureDeployer, subscription: str) -> Account:
    account = next((one for one in deployer.accounts() if one.id == subscription), None)
    if account is None or account.problem:
        raise PlaceError(f"{subscription} cannot be used: {account.problem if account else 'the Azure tool does not know it.'}")
    return account


def _lines(items: Sequence[Item]) -> None:
    for item in items:
        print(f"{item.change:8}{item.service:23}{item.name}: {item.detail}{' (public)' if item.public else ''}")


def _show(asked: Plan) -> None:
    _lines(asked.items)
    for text in (f"{asked.account.name}, {asked.region}. {asked.cost}", *asked.warnings):
        print(text)


def _yes(asked: Plan) -> Approval | None:
    """O sim vale só para a lista que está na tela, e só de quem está no terminal."""
    if not sys.stdin.isatty():
        raise PlaceError("Only a person in a terminal can say yes to this list.")
    if input(f'Type "yes" to {asked.does} exactly this: ').strip() == "yes":
        return Approval(asked.hash, "first run", time.time())
    print("Nothing changed.")
    return None


def _say(text: str) -> None:
    print(f"  {time.strftime('%H:%M:%S')} {text}", flush=True)


# O que está rodando --------------------------------------------------------------------------------------------------------------------
def send(given: argparse.Namespace, _: AzureDeployer) -> None:
    """Pedidos como os de uma loja. O 200 só vem depois que cada um está na fila. `--large` põe 900 KB num campo que não é coluna."""
    _, address = _needed(given.folder)
    secret = "wrong" if given.wrong else (given.folder / "secret").read_text()
    answers: Counter[int] = Counter()
    began = time.monotonic()
    with contextlib.closing(Client(tries=1, timeout=60.0)) as client:
        for number in range(given.number, given.number + given.many):
            order = {"id": number, "total": f"{number}.50", "note": given.note, "photo": "x" * 900_000 if given.large else ""}
            headers = {"x-webhook-secret": secret, "webhook-id": f"order-{number}"}
            answers[client.post(address, json=order, headers=headers, ok=range(600)).status] += 1
    print(", ".join(f"{status} x {times}" for status, times in answers.items()), f"in {time.monotonic() - began:.1f} seconds")


def look(given: argparse.Namespace, deployer: AzureDeployer) -> None:
    done, _ = _needed(given.folder)
    for line in _seen(done, deployer, given.hours):
        print(line)


def _seen(done: Deployment, deployer: AzureDeployer, hours: float) -> Iterator[str]:
    place, now = deployer.connect(done), time.time()
    state, depth = place.state, place.queue.depth()
    if health := state.get("meta", "health"):
        yield f"Clock: {now - health.data['at']:.0f} seconds ago, with the code {health.data['version']}"
    yield f"Queue: {depth.waiting} waiting, {depth.working} working, {depth.dead} given up"
    if paused := state.get("meta", "paused"):
        yield f"Paused: {paused.data['why']}"
    for doc in state.list("node"):
        yield f"{doc.key}: {doc.data.get('rows', 0)} rows"
        for kept in state.list(f"row:{doc.key}", limit=5):
            yield f"  {json.dumps(kept.data['row'], ensure_ascii=False)}"
    for doc in state.list("run", limit=5):
        yield f"Run {doc.data['id']}: {doc.data['state']}, " + ", ".join(f"{id} {node['state']}" for id, node in doc.data["nodes"].items())
    for doc in state.list("incident"):
        yield f"Incident {doc.key}, {doc.data.get('state')}: {doc.data['title']}. {doc.data['text']}"
    for crash in deployer.crashes(done, now - 3600 * hours):
        at = time.strftime("%H:%M:%S", time.localtime(crash["at"]))
        yield f"Crash at {at} in {crash['where']}: {crash['kind']} {crash['text'][:300]}"


def release(given: argparse.Namespace, deployer: AzureDeployer) -> None:
    done, _ = _needed(given.folder)
    with contextlib.closing(Engine(deployer.connect(done), model.load(given.folder / "pipeline"), InProcess())) as engine:
        print(f"{engine.release(given.incident)} back in the queue.")


def pause(given: argparse.Namespace, deployer: AzureDeployer) -> None:
    deployer.pause(_needed(given.folder)[0], True)
    print("Paused.")


def resume(given: argparse.Namespace, deployer: AzureDeployer) -> None:
    deployer.pause(_needed(given.folder)[0], False)
    print("Running.")


# O que fica neste Mac ------------------------------------------------------------------------------------------------------------------
def _keep(path: Path, text: str) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        file.write(text)


def _write(folder: Path, done: Deployment, address: str) -> None:
    _keep(folder / "made.json", json.dumps({"deployment": dataclasses.asdict(done), "address": address}, indent=1))


def _made(folder: Path) -> tuple[Deployment | None, str]:
    path = folder / "made.json"
    if not path.exists():
        return None, ""
    kept = json.loads(path.read_text(encoding="utf-8"))
    return Deployment(**{**kept["deployment"], "account": Account(**kept["deployment"]["account"])}), kept["address"]


def _needed(folder: Path) -> tuple[Deployment, str]:
    done, address = _made(folder)
    if done is None:
        raise PlaceError(f"There is no made.json in {folder}: nothing was created from this folder.")
    return done, address


def main(arguments: Sequence[str] | None = None, deployer: AzureDeployer | None = None) -> int:
    try:
        given = _parser().parse_args(arguments)
        given.do(given, deployer or AzureDeployer())
    except PlaceError as error:
        print(error)
        if isinstance(error.__cause__, CommandFailed):  # inteiro: na primeira vez é o que diz o que consertar
            print(error.__cause__.said)
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="first-run", description="The first run of a pipeline in a real Azure account.")
    every = parser.add_subparsers(required=True, metavar="command")
    for do in (accounts, found, running, new, plan, create, send, look, release, pause, resume, remove):
        one = every.add_parser(do.__name__)
        one.set_defaults(do=do)
        if do not in (accounts, found, running):
            one.add_argument("folder", type=Path)
        if do in (found, running, plan, create):
            one.add_argument("--subscription", required=True)
        if do is new:
            one.add_argument("--region", required=True)
            one.add_argument("--shape", choices=NAMES, default="live")
            one.add_argument("--step", choices=STEPS, default="breaks")
            one.add_argument("--limit", type=int, default=20_000)
            one.add_argument("--at", default="06:00")
            one.add_argument("--zone", default="America/Sao_Paulo")
        elif do is send:
            one.add_argument("number", type=int)
            one.add_argument("--many", type=int, default=1)
            one.add_argument("--note", default="")
            one.add_argument("--large", action="store_true")
            one.add_argument("--wrong", action="store_true")
        elif do is look:
            one.add_argument("--hours", type=float, default=1)
        elif do is release:
            one.add_argument("incident")
        elif do is remove:
            one.add_argument("--data", action="store_true")
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
