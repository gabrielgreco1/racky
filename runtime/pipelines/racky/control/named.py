"""Os sites que a pessoa citou no pedido: aparecem na tela, com o logo, antes de qualquer agente começar.

`find` lê a frase sem rede nenhuma: um endereço escrito por extenso, ou o nome de um site que está em `sites.json`. O que ele não conhece, o agente
conta com `racky pipeline found`. Cada um vira uma pasta em `named/<app>/` no que o Racky guarda do pipeline, com `about.json` e o logo que o próprio
site publica. Um app da biblioteca só entra quando não dá para confundir com o destino: "manda para o Slack" não é uma fonte.
"""

from __future__ import annotations

import functools
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from racky import model
from racky.control import words
from racky.control.store import Shelf, save
from racky.model import Connector

MOST = 12
NAME = re.compile(r"[a-z][a-z0-9_]{0,38}")
_ANY = ("http_api", "mcp", "webhook", "imap", "gmail", "outlook")     # não dizem de onde: a caixa de e-mail pode ser a de quem recebe o aviso
_HOST = re.compile(r"(?<![\w@.-])(https?://)?((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,12})(?![\w@-])", re.IGNORECASE)
# Sem https na frente, só o que ninguém confunde com um arquivo ("precos.csv") ou com o fim de uma frase
_ENDS = ("com", "org", "net", "br", "pt", "es", "fr", "it", "de", "uk", "us", "ca", "mx", "ar", "cl", "co", "io", "dev", "app", "gov", "edu", "news", "ai", "tv", "eu")
_PARTS = ("com", "co", "org", "net", "gov", "edu", "ac", "uol", "globo", "abril")      # folha.uol.com.br chama-se folha, e não uol


@functools.cache
def sites() -> dict[str, tuple[str, str, tuple[str, ...]]]:
    """{app: (nome, endereço, como as pessoas o chamam)}"""
    read = json.loads((Path(__file__).parent / "sites.json").read_text("utf-8"))
    return {app: (title, host, tuple(names)) for app, (title, host, names, *_) in read.items()}


@functools.cache
def _shorts() -> dict[str, str]:
    """O nome que cabe embaixo do logo, dos que não cabem inteiros: `Folha`, e não `Folha de…`."""
    read = json.loads((Path(__file__).parent / "sites.json").read_text("utf-8"))
    return {app: more[0] for app, (_, _, _, *more) in read.items() if more}


def short(app: str, title: str) -> str:
    return _shorts().get(app) or words.short(title, 10)


@functools.cache
def _names() -> dict[str, tuple[str, str, str]]:
    """{o nome sem acento: (app, título, endereço)}; endereço vazio = é da biblioteca."""
    found = {name: (app, title, f"https://{host}") for app, (title, host, names) in sites().items() for name in names}
    for file in sorted(model.LIBRARY.glob("*/connector.json")):
        about = json.loads(file.read_text("utf-8"))
        if not about.get("writes") and about["app"] not in _ANY:
            found[_plain(about["title"])] = (about["app"], about["title"], "")
    return found


def _plain(text: str) -> str:
    """Sem acento, sem maiúscula, e só um espaço entre as palavras: "S.Paulo" e "S. Paulo" são o mesmo."""
    flat = "".join(one for one in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(one))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", flat).split())


def find(asked: str) -> list[Connector]:
    """Na ordem em que a pessoa citou."""
    asked = asked[:4000]
    left, hosts = asked, []
    for one in _HOST.finditer(asked):
        host = one[2].lower()
        if not one[1] and host.rpartition(".")[2] not in _ENDS:
            continue
        app, title = of(host)
        hosts.append(site(app, title, f"https://{host}"))
        left = left.replace(one[0], f" zq{len(hosts) - 1}qz ", 1)      # guarda o lugar dele na frase
    text = f" {_plain(left)} "
    spots = [(text.find(f" zq{n}qz "), one) for n, one in enumerate(hosts)]
    for name, (app, title, address) in sorted(_names().items(), key=lambda pair: -len(pair[0])):    # "cnn brasil" antes de "cnn"
        while (at := text.find(f" {name} ")) >= 0:
            text = text[:at + 1] + "#" * len(name) + text[at + 1 + len(name):]
            spots.append((at, site(app, title, address)))
    found: dict[str, Connector] = {}
    for _, one in sorted(spots, key=lambda pair: pair[0]):
        found.setdefault(one.app, one)
    return [*found.values()][:MOST]


def known(host: str) -> tuple[str, str] | None:
    bare = host.removeprefix("www.")
    return next(((app, title) for app, (title, one, _) in sites().items() if one.removeprefix("www.") == bare), None)


def of(host: str) -> tuple[str, str]:
    """(app, nome) de um endereço: os da lista, ou o que vem antes do domínio."""
    bare = host.removeprefix("www.")
    if one := known(host):
        return one
    names = bare.split(".")[:-1]
    while len(names) > 1 and names[-1] in _PARTS:
        names.pop()
    word = names[-1] if names else bare
    app = re.sub(r"[^a-z0-9]+", "_", word).strip("_") or "site"
    if app in sites():
        return app, sites()[app][0]
    return (app if NAME.fullmatch(app) else f"site_{app}"[:39]), words.sentence(word)


def site(app: str, title: str, address: str) -> Connector:
    if not address:
        return library()[app]
    host = re.sub(r"^https://", "", address).partition("/")[0].lower()
    return Connector(app=app, title=title, logo="", short=short(app, title), kind="site", hosts=(host,), docs=(address,))


@functools.cache
def library() -> dict[str, Connector]:
    return {file.parent.name: model.connector(json.loads(file.read_text("utf-8")), file.parent) for file in sorted(model.LIBRARY.glob("*/connector.json"))}


# O que fica guardado -----------------------------------------------------------------------------------------------------------------------
def keep(shelf: Shelf, found: Iterable[Connector]) -> list[Connector]:
    """Guarda os que ainda não estavam. Devolve só estes."""
    with shelf.turn:
        before = shelf.read("named.json")
        rows = [one for one in before if isinstance(one, dict)] if isinstance(before, list) else []
        new = [one for one in found if one.app not in {row.get("app") for row in rows}][:max(0, MOST - len(rows))]
        if new:
            shelf.write("named.json", [*rows, *({"app": one.app, "title": one.title, "site": "" if one.ours else one.docs[0]} for one in new)])
    return new


def kept(shelf: Shelf) -> tuple[Connector, ...]:
    rows = shelf.read("named.json")
    return tuple(one for row in (rows if isinstance(rows, list) else ()) if (one := _read(shelf, row)))


def _read(shelf: Shelf, row: Any) -> Connector | None:
    if not isinstance(row, dict) or not NAME.fullmatch(app := str(row.get("app"))):
        return None
    if not (address := str(row.get("site") or "")):
        return library().get(app)
    one, folder = site(app, str(row.get("title") or app), address), shelf.folder / "named" / app
    logo = next((name for name in ("logo.svg", "logo.png") if (folder / name).is_file()), "")
    return Connector(**{field: getattr(one, field) for field in ("app", "title", "short", "kind", "hosts", "docs")}, logo=logo, folder=folder)


def picture(shelf: Shelf, app: str, kind: str, data: bytes, address: str) -> None:
    folder = shelf.folder / "named" / app
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    save(folder / f"logo.{kind}", data)
    save(folder / "from.json", json.dumps({"from": address}).encode())


def source(one: Connector) -> str:
    """De onde veio o logo guardado."""
    try:
        return str(json.loads(((one.folder or Path()) / "from.json").read_text("utf-8"))["from"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def like(named: Iterable[Connector], app: str, hosts: Iterable[str] = ()) -> Connector | None:
    """O citado que é este conector: o mesmo nome, ou o mesmo site com outro nome ("folha_sp" e "folha")."""
    named, bare = list(named), {host.removeprefix("*.").removeprefix("www.") for host in hosts}
    return next((one for one in named if one.app == app), None) or next(
        (one for one in named if bare & {host.removeprefix("www.") for host in one.hosts}), None) or next(
        (one for one in named if app.startswith(f"{one.app}_") or one.app.startswith(f"{app}_")), None)


def mark(name: str, one: Connector, brands: Mapping[str, Any]) -> dict[str, str]:
    if one.logo in ("logo.svg", "logo.png"):
        return {"logo": f"@{name}/{one.app}"}
    return {"logo": one.logo} if one.logo in brands else {"letters": words.initials(one.title)}
