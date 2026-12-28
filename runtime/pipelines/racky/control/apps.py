"""Os apps que o Racky conecta: a biblioteca, os conectores que os agentes escreveram para um pipeline, e o logo de cada um.

`about` é o que um agente lê antes de desenhar: tem que bastar para ele configurar um app pronto sem abrir o código. `bring` é o único jeito de um
logo entrar num pipeline: buscado do site da marca, conferido e guardado com o resumo dele.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import hashlib
import http.client
import json
import re
import urllib.parse
import xml.etree.ElementTree
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import racky.http
from racky import model
from racky.connect import standard
from racky.control import look, store, words
from racky.control.parts import Doc, Parts
from racky.control.server import Problem
from racky.model import Connector, Invalid
from racky.places.base import PlaceError
from racky.places.mac.proxy import Proxy

APP = re.compile(r"[a-z][a-z0-9_]{0,38}")
OWN = re.compile(r"@?([a-z][a-z0-9-]{1,38}[a-z0-9])/([a-z][a-z0-9_]{0,38})")
ANY_APP = "webhook"                          # na folha "Add an app" ele é "Any app"
CLOUDS = ("aws", "gcp", "azure")
_SHARED = ("co", "com", "org", "net", "gov", "edu", "ac")   # acme.com.br: o dono é quem tem três partes
_HOPS = 5
_PATIENCE = 15.0
_PNG = b"\x89PNG\r\n\x1a\n"


class Apps:
    def __init__(self, parts: Parts):
        self.parts = parts

    # O desenho -------------------------------------------------------------------------------------------------------------------------
    def logo(self, name: str, dark: bool) -> bytes | None:
        if own := OWN.fullmatch(name):
            found = self._mine(own[1]).get(own[2]) if own[1] in self.parts.store.names() else None
            return _picture(found) if found else None
        known = standard.brands().get(name)
        if known is None:
            return None
        return (standard.LOGOS / (known.get("dark") if dark and known.get("dark") else known["file"])).read_bytes()

    def bring(self, name: str, app: str, address: str) -> Doc:
        """Busca o logo oficial e grava na pasta do conector, com de onde veio e o resumo. Só aqui o serviço abre um endereço que um agente escreveu."""
        shelf = self.parts.store.of(name)
        found = self._mine(name).get(app)
        if found is None or found.folder is None:
            raise Problem(f"There is no connectors/{words.short(app, 40)}/ in this pipeline. A connector from the library already has its logo.", 404)
        domains = _domains(found)
        folder = _folder(shelf.link.folder, app)
        data = _fetch(address, domains, found.title)
        kind = "png" if data.startswith(_PNG) else "svg"
        if wrong := _not_a_picture(data, kind):
            raise Problem(f"What is at {words.middle(address, 80)} {wrong} Racky needs the logo as an SVG or a PNG of up to 200 KB.")
        with shelf.turn:
            file = f"logo.{kind}"
            store.save(folder / file, data)
            about = json.loads((folder / "connector.json").read_text("utf-8"))
            about["logo"] = {"file": file, "from": address, "sha256": hashlib.sha256(data).hexdigest()}
            store.save(folder / "connector.json", json.dumps(about, ensure_ascii=False, indent=1).encode())
        self.parts.watch.changed(name)
        return {**about["logo"], "file": f"connectors/{app}/{file}"}

    # `racky pipeline connector new` e `remove` ---------------------------------------------------------------------------------------------
    def make(self, name: str, app: str, site: str) -> str:
        shelf = self.parts.store.of(name)
        if not APP.fullmatch(app):
            raise Problem(f"Name it with lowercase letters, numbers and _, like "
                          f"{re.sub('[^a-z0-9]+', '_', app.lower()).strip('_0123456789')[:39] or 'acme_shop'}.")
        site, host = _site(site) if site else ("", "")
        folder, ready = _folder(shelf.link.folder, app), _library().get(app)
        node = next((one for one in look.folder(Path(shelf.link.folder), name)[0].nodes if one.connector == app), None)
        with shelf.turn:
            if folder.exists():
                raise Problem(f"connectors/{app}/ is already there. See what it needs: racky pipeline connector check {app}", 409)
            if ready and ready.folder and not site:
                for file in sorted(ready.folder.rglob("*")):
                    if file.is_file() and "__pycache__" not in file.parts and file.name != "connector.json":
                        store.save(folder / file.relative_to(ready.folder), file.read_bytes())
                about = json.loads((ready.folder / "connector.json").read_text("utf-8"))
                about.pop("built", None)   # quem viu dado de verdade foi o que vem com o Racky, não esta cópia
            else:
                (folder / "samples").mkdir(parents=True, exist_ok=True)
                store.save(folder / "connector.py", (_SITE_CODE if site else _CODE).encode())
                auth = {"session": {"start": site}} if site and (node is None or node.connection) else {}
                about = {"racky": 1, "app": app, "title": words.sentence(app.replace("_", " ")), "kind": "site" if site else "app", "about": "",
                         "hosts": [host] if site else [], "auth": auth,
                         "asks": {"every": "1h"}, "gives": {}, "docs": [site] if site else []}
            store.save(folder / "connector.json",
                       json.dumps(about, ensure_ascii=False, indent=1).encode())   # por último: sem ele a pasta ainda não é um conector
        self.parts.agents.made(name, app)
        if ready and not site:
            return (f"Copied the ready {ready.title} connector to connectors/{app}/. "
                    f"From now on this pipeline uses the copy, so give it to one racky-pipeline-connector and say what is missing.\n"
                    f"The copy also needs samples/calls.json: racky pipeline guide connector")
        return (f"Created connectors/{app}/ with connector.json, connector.py and samples/.\nNow fill \"gives\" in connector.json: "
                f"tables, key, columns and types. "
                f"How the rest is written: racky pipeline guide {'site' if site else 'connector'}")

    def drop(self, name: str, app: str) -> str:
        """Sai do pipeline e fica guardado em `.racky/`, que não vai para lugar nenhum: num repositório da pessoa não há outra cópia."""
        shelf = self.parts.store.of(name)
        folder = _folder(shelf.link.folder, app) if APP.fullmatch(app) else None
        if folder is None or not folder.is_dir():
            raise Problem(f"There is no connectors/{words.short(app, 40)}/ in this pipeline.", 404)
        kept = look.private(Path(shelf.link.folder)) / f"{app}-{int(self.parts.now() * 1000):x}"
        with shelf.turn:
            folder.rename(kept)
        self.parts.watch.changed(name)
        users = [node.id for node in look.folder(Path(shelf.link.folder), name)[0].nodes if node.connector == app]
        then = "" if not users else (f" {words.listed(users)} {'uses' if len(users) == 1 else 'use'} the one that comes with Racky "
                                     f"now.") if app in _library() else \
            f" {words.listed(users)} still {'names' if len(users) == 1 else 'name'} it in pipeline.json: change that too."
        return f"Took connectors/{app}/ out of the pipeline.{then} The files are kept in .racky/{kept.name}/"

    # As telas --------------------------------------------------------------------------------------------------------------------------
    def library(self) -> Doc:
        yours = [{**self._line(one, pipeline), "id": f"@{pipeline}/{app}"} for pipeline in self.parts.store.names() for app,
                 one in self._mine(pipeline).items()]
        return {"title": "Library", "text": "Connectors Racky already has. Missing one? An agent builds it.", "off": None, "empty": None,
                "items": [self._line(one) for one in _library().values()],
                "yours": yours, "action": {"id": "ui.build_connector", "label": "Build a connector", "style": "outline", "icon": "plus"}}

    def _line(self, one: Connector, pipeline: str = "") -> Doc:
        return {"id": one.app, "mark": _mark(one, pipeline), "title": one.title, "text": _first(one.about), "kind": _kind(one)}

    def add(self, name: str, kind: str, after: str, words: str) -> Doc:
        if kind not in ("source", "step"):
            raise Problem("Choose an app or a step to add.")
        return self._sources(name, words) if kind == "source" else self._steps(name, after, words)

    def _sources(self, name: str, asked: str) -> Doc:
        look, asked = self.parts.watch.look(name), words.short(asked, 60)
        ready = {(app := one["app"]) for one in self.parts.connections.saved()}
        known = [(one, "") for one in _library().values()] + [(one, name) for one in self._mine(name).values()]
        known = [(one, own) for one, own in known if one.gives and (one.asks is not None or look.place != "mac")]   # neste Mac ninguém consegue chamar a gente
        known.sort(key=lambda pair: (pair[0].app == ANY_APP, pair[0].app not in ready, pair[0].title.lower()))
        items = [{"id": one.app, "mark": _mark(one, own), "title": "Any app" if one.app == ANY_APP else one.title, "text": _start(one, look.place),
                  "action": _add("app", one.app, None)} for one, own in known if _fits(one, asked)]
        named = any(asked.lower() in (one.app, one.title.lower()) for one, _ in known)
        build = {"text": f'Build a connector for "{asked}"', "action": {"id": "connector.build", "label": "Build", "style": "outline", "args": {"name": asked}}}
        return {"title": "Add an app", "items": items, "more": None, "ask": build if asked and not named else None}

    def _steps(self, name: str, after: str, asked: str) -> Doc:
        look, asked = self.parts.watch.look(name), words.short(asked, 200)
        node = next((one for one in look.nodes if one.id == after), None)
        agent = words.AGENTS[look.link.agent]
        ideas = [{"id": line["id"], "mark": {"icon": "bolt"}, "title": words.short(line["title"], 60), "text": f"{agent}'s idea",
                  "action": _add("idea", line["id"], after or None)}
                 for line in look.lines if line["kind"] == "idea" and line.get("node") in ("", None, after)]
        saved = {one["app"]: one for one in reversed(self.parts.connections.saved())}
        ends = [{"id": one.app, "mark": _mark(one), "title": _end(one), "text": _signed(one, saved.get(one.app)), "action": _add("app", one.app, after or None)}
                for one in _library().values() if one.writes and (one.app in saved or not one.auth and look.place == "mac")]
        shown = [one for one in [*ideas[-3:], *ends] if asked.lower() in one["title"].lower()]
        start = f"After {node.title}, " if node else ""
        describe = {"id": "describe", "mark": {"icon": "pencil"}, "title": "Describe it", "text": f"{agent} writes the step",
                    "action": {"id": "ui.write", "label": "Write", "style": "outline", "args": {"text": start + asked}}}
        return {"title": "Add a step", "items": [*shown, describe],
                "more": {"text": "All connectors", "action": {"id": "ui.open", "label": "Open", "style": "outline", "args": {"topic": "library"}}}, "ask": None}

    def new(self) -> Doc:
        with ThreadPoolExecutor(len(CLOUDS)) as many:   # cada nuvem responde pelo programa dela: uma por vez passaria de um clique
            signed = dict(zip(CLOUDS, many.map(self._signed_in, CLOUDS), strict=True))
        first = next((place for place in CLOUDS if signed[place]), "mac")
        places = [{"id": place, "label": label, "logo": place, "text": "Works while this Mac is on" if place == "mac" else "Signed in" if signed[place]
                   else "Sign in first", "selected": place == first, "off": None}
                  for place, label in words.PLACES.items()]
        return {"title": "New pipeline", "ask": {"placeholder": "Every order from the shop, in one clean table"},
                "name": {"label": "Name", "help": "Optional. Racky makes one from what you write."},
                "clients": self._clients(), "places": places, "agents": self._agents(), "action": {"id": "create", "label": "Create", "style": "primary"}}

    def _signed_in(self, place: str) -> bool:
        try:
            return bool(self.parts.plans.accounts(place))
        except (PlaceError, Problem):   # sem o programa da nuvem, ou sem login: a folha de entrar resolve os dois
            return False

    def _clients(self) -> list[Doc]:
        found: dict[str, Doc] = {}
        for look in self.parts.watch.looks():
            if client := look.pipeline.client:
                found.setdefault(client, {"name": client, "letter": client[0].upper(), "color": look.link.color})
        return sorted(found.values(), key=lambda one: one["name"].lower())

    def _agents(self) -> list[Doc]:
        state = {one["id"]: one["state"] for one in (self.parts.bridge.pushed("status") or {}).get("agents", ())}
        titles = {"claude": "Claude Code", "codex": "Codex"}
        off = {id: words.OPEN_RACKY if not self.parts.bridge.on
               else {"out": f"Sign in to {title} first.", "missing": f"{title} is not on this Mac yet."}.get(state.get(id, "in")) for id,
               title in titles.items()}
        first = next((id for id in titles if off[id] is None), "claude")
        return [{"id": id, "label": title, "logo": id, "selected": id == first, "off": off[id]} for id, title in titles.items()]

    # `racky pipeline apps` -------------------------------------------------------------------------------------------------------------
    def about(self, words: str, name: str) -> str:
        known = _library() | (self._mine(name) if name else {})
        asked = words.strip().lower()
        one = known.get(asked.replace(" ", "_").replace("-", "_")) or next((one for one in known.values() if one.title.lower() == asked), None)
        if one:
            return self._detail(one, name)
        found = [one for one in known.values() if _fits(one, asked)]
        if not found:
            return NOT_READY.format(asked=_word(asked), app=re.sub(r"[^a-z0-9]+", "_", asked).strip("_")[:39] or "acme")
        lines = [f"{one.app} · {one.title} · {_kind(one)}{'' if one.ours else ' · in connectors/' + one.app + '/'} · {_first(one.about)}" for one in found]
        return "\n".join([*lines, "", *self._saved(), f"All about one, with its tables and settings: racky pipeline apps {found[0].app}"])

    def _saved(self, app: str = "") -> list[str]:
        """As conexões que a pessoa já fez, para o agente não pedir de novo. Nunca a chave: só o nome, a conta e o que ela deixa fazer."""
        one = _library().get(app)
        provider = one.auth.get("provider") if one else None
        lines = [f"- {line['id']}: {_library()[line['app']].title if line['app'] in _library() else line['app']}, {line['account']}"
                 + (f" ({', '.join(line['scopes'])})" if line["scopes"] else "")
                 for line in self.parts.connections.saved() if not app or line["app"] == app or provider and line["provider"] == provider]
        return ["Accounts the person already signed in to (use the name as \"connection\"):", *lines,
                ""] if lines else [] if app else ["No account signed in yet.", ""]

    def _detail(self, one: Connector, name: str) -> str:
        place = self.parts.watch.look(name).place if name else ""
        config = {ask["name"]: ask.get("example", f"<{ask['title']}>") for ask in one.settings if ask.get("needed") and ask.get("on") != "connection"}
        lines = [f"{one.app} · {one.title}" + ("" if one.ours else f" · written for this pipeline, in connectors/{one.app}/"), one.about, ""]
        if one.gives:
            sends = one.asks is None and place == "mac"
            lines += ["As a source",
                      *_starts(one, place), f"Tables: {', '.join(one.gives)}. Name the ones you need in \"tables\": what you name is what comes."]
            for table, about in one.gives.items():
                columns = ", ".join(f"{column} ({how.get('type', 'text')}{', always there' if how.get('needed') else ''})"
                                    for column, how in (about.get("fields") or {}).items())
                lines += ["", f"Table {table}: {about.get('about', '')}".rstrip(), f"  key: {', '.join(about.get('key') or ()) or 'none: say it in the node'}",
                          f"  columns: {columns or 'the ones of the table or file it reads'}"]
                if raw := _raw(one, table):
                    lines.append(f"  one raw row, where \"add\" finds more columns: {raw}")
            start = {"webhook": True, **({"every": "6h"} if one.asks else {})} if one.receives and place not in ("",
                "mac") else {"every": one.asks["every"]} if one.asks else {"webhook": True}
            lines += [] if sends else ["", "In pipeline.json: " + _node(one, {"id": one.app.replace("_", "-"),
                                                                              "kind": "source"}, {"start": start, "tables": [next(iter(one.gives))]}, config)]
        if one.writes:
            how = one.writes.get("how") or model.HOW
            lines += ["", "As a destination", f"{one.writes.get('about', '')} how: {', '.join(how)}.".strip(),
                      "In pipeline.json: "
                      + _node(one, {"id": f"to-{one.app.replace('_', '-')}", "kind": "destination",
                                    "after": ["<node before>"]}, {"key": ["<columns that identify a row>"]} if "merge" in how else {"how": how[0]}, config)]
        if settings := [_setting(ask) for ask in one.settings if ask.get("on") != "connection"]:
            lines += ["", "Settings, in \"config\":", *settings]
        lines += ["", f"Sign-in: {_sign_in(one)}", *self._saved(one.app)]
        if one.ours and one.gives:
            lines += [f"Something is not even in the raw row? racky pipeline connector new {one.app} makes a copy for this pipeline, to change."]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()

    def _mine(self, name: str) -> dict[str, Connector]:
        """Os conectores escritos para este pipeline. O que está pela metade não aparece: `connector check` é que diz o que falta nele."""
        found = {}
        for file in sorted(Path(self.parts.store.of(name).link.folder).glob("connectors/*/connector.json")):
            with contextlib.suppress(Invalid, ValueError, OSError):
                one = model.connector(json.loads(file.read_text("utf-8")), file.parent)
                found[file.parent.name] = dataclasses.replace(one, app=file.parent.name)
        return found


_CODE = '''def test(ctx):
    """One cheap call that proves the sign-in. Returns {"account": "..."}."""


def fetch(ctx):
    """One page per yield, as the app sent it: yield {"orders": [...]}. Set ctx.cursor before each yield."""
'''
_SITE_CODE = '''def test(ctx):
    """One cheap request that proves the sign-in. Returns {"account": "..."}."""


def fetch(ctx):
    """The request behind the page, with ctx.http. A browser (ctx.browser) only when there is none."""
'''
NOT_READY = """Racky has no connector ready for "{asked}".
- It has an API that answers in JSON? http_api may do it with no code: racky pipeline apps http_api
- It can send a message to an address when something happens, and this pipeline is in a cloud? racky pipeline apps webhook
- Another app: racky pipeline connector new {app}
- A website with no API: racky pipeline connector new {app} --site <address>
All of them: racky pipeline apps"""


def _folder(root: str, app: str) -> Path:
    place = look.within(Path(root), f"connectors/{app}")
    if place is None:
        raise Problem("connectors/ has a link to another place. Everything of a pipeline stays in its own folder.")
    return place


def _site(address: str) -> tuple[str, str]:
    """(o endereço da página, o nome do site). Quem cola `http://` ou só o nome quer o mesmo site, com https."""
    text = address.strip() if "://" in address else f"https://{address.strip()}"
    try:
        parts = urllib.parse.urlsplit(text)
        host = (parts.hostname or "").lower()
        good = parts.scheme in ("http", "https") and _HOST.fullmatch(host) and not parts.username and parts.port in (None, 80, 443)
        if racky.http.near(host) and not parts.username:
            return text, parts.netloc.lower()
    except ValueError:
        good = None
    if not good:
        raise Problem("Say the address of the site as it is on the internet, without a port or a user, like --site https://portal.example.com/shipments.")
    return urllib.parse.urlunsplit(("https", host, parts.path, parts.query, "")), host


_HOST = re.compile(r"(?!localhost$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")


def _library() -> dict[str, Connector]:
    """Por nome na tela. O arquivo só muda com uma versão nova do Racky."""
    if not _ready:
        found = [model.connector(json.loads(file.read_text("utf-8")), file.parent) for file in model.LIBRARY.glob("*/connector.json")]
        _ready.update({one.app: one for one in sorted(found, key=lambda one: one.title.lower())})
    return dict(_ready)


_ready: dict[str, Connector] = {}


# Em palavras ----------------------------------------------------------------------------------------------------------------------------
def _kind(one: Connector) -> str:
    """O que a Library mostra ao lado do app."""
    if one.kind in ("mail", "database", "site"):
        return {"mail": "mailbox"}.get(one.kind, one.kind)
    return " and ".join([*(["webhook"] if one.receives else []), *(["API"] if one.asks is not None or one.writes else [])]) or "API"


def _start(one: Connector, place: str) -> str:
    """Como o dado chega neste lugar. Neste Mac nenhum app consegue chamar a gente, então a palavra webhook seria mentira."""
    kind = _kind(one)
    return kind if "webhook" not in kind else "webhook" if place != "mac" else "API"


def _starts(one: Connector, place: str) -> list[str]:
    asks = f'Asked again and again: "start": {{"every": "{one.asks["every"]}"}}. {one.asks.get("about", "")}'.strip() if one.asks else ""
    if not one.receives:
        return [asks]
    if place == "mac":
        return [asks or "It only sends: it needs a cloud, because no app can reach this Mac."]
    also = " In a cloud only." if not place else ""
    return [f'It calls Racky when something happens: "start": {{"webhook": '
            f'true{", " + chr(34) + "every" + chr(34) + ": " + chr(34) + "6h" + chr(34) if one.asks else ""}}}.{also}', *([asks] if asks else [])]


def _end(one: Connector) -> str:
    """O destino, em nome de coisa: "BigQuery table", "Slack message"."""
    return f"{one.title} {'message' if (one.writes or {}).get('once') else 'table'}" if one.kind == "database" or (one.writes or {}).get("once") else one.title


def _signed(one: Connector, saved: Mapping[str, Any] | None) -> str:
    """A conta, ou a empresa quando um login só abre vários apps dela."""
    provider = standard.providers().get(one.auth.get("provider", "")) or {}
    if saved is None:
        return "On this Mac, no sign-in"
    return f"Signed in as {words.short(saved['account'], 40)}" if provider.get("title", one.title) in (one.title,
        "Postgres") else f"Signed in with {provider['title']}"


def _sign_in(one: Connector) -> str:
    asked = [f"{ask['title']} ({ask['name']})" for ask in one.settings if ask.get("on") == "connection"] + [ask["title"] for ask in one.auth.get("fields")
        or ()]
    typed = f" The person types there: {', '.join(asked)}." if asked else ""
    if one.auth.get("optional"):
        typed += " Only needed when the data is not public."
    if not one.auth:
        return "none."
    if "session" in one.auth:
        return "the person signs in on the site, in a window of Racky." + typed
    return "on the person's screen, never by you." + typed


def _setting(ask: Mapping[str, Any]) -> str:
    kind = ask.get("type", "text")
    example = f" Example: {json.dumps(ask['example'], ensure_ascii=False)}." if "example" in ask else ""
    options = f" One of: {', '.join(str(one) for one in ask['options'])}." if ask.get("options") else ""
    return f"- {ask['name']} ({kind}{', needed' if ask.get('needed') else ''}): {ask['title']}. {ask.get('hint', '')}{options}{example}".rstrip()


def _node(one: Connector, first: Doc, last: Doc, config: Doc) -> str:
    account = {} if one.optional else {"connection": f"{one.app.replace('_', '-')}-main"}
    return json.dumps({**first, "connector": one.app, **account, **last, **({"config": config} if config else {})}, ensure_ascii=False)


def _raw(one: Connector, table: str) -> str:
    """Uma linha crua, como o app manda. Texto comprido e lista longa são cortados: o que importa é o nome de cada campo."""
    folder = (one.folder or Path()) / "samples"
    event = next(iter(one.gives[table].get("events") or ()), "")
    for file, body in ((f"{table}.json", False), (standard.sample_name(event), True)):
        with contextlib.suppress(OSError, ValueError, LookupError, TypeError):
            data = json.loads((folder / file).read_text("utf-8"))
            return json.dumps(_slim(data["body"] if body else data[0]), ensure_ascii=False)
    return ""


def _slim(value: Any) -> Any:
    if isinstance(value, dict):
        return {name: _slim(one) for name, one in value.items()}
    if isinstance(value, list):
        return [_slim(one) for one in value[:1]] + ([f"... {len(value) - 1} more"] if len(value) > 1 else [])
    return words.short(value, 60) if isinstance(value, str) else value


def _first(about: str) -> str:
    return re.split(r"\.(?:\s|$)", about, maxsplit=1)[0]


def _word(text: str) -> str:
    return words.short(text, 60)


def _fits(one: Connector, asked: str) -> bool:
    text = " ".join([one.app, one.title, one.about, _kind(one), *one.gives]).lower().replace("e-mail", "email")
    return all(word in text for word in asked.lower().replace("e-mail", "email").split())


def _add(what: str, id: str, after: str | None) -> Doc:
    return {"id": "add", "label": "Add", "style": "outline", "args": {what: id, "after": after}}


def _mark(one: Connector, pipeline: str = "") -> Doc:
    """O logo do app, ou as iniciais enquanto um conector novo não tem o oficial."""
    if one.logo in ("logo.svg", "logo.png") and pipeline:
        return {"logo": f"@{pipeline}/{one.app}"}
    return {"logo": one.logo} if one.logo in standard.brands() else {"letters": words.initials(one.title)}


# O logo ---------------------------------------------------------------------------------------------------------------------------------
def _picture(one: Connector) -> bytes | None:
    """Só o que `bring` guardou, conferido de novo: a pasta é do agente, e isto vai para a tela. Um PNG vai dentro de um SVG: o endereço é sempre `.svg`."""
    file = (one.folder or Path()) / (one.logo or "none")
    if one.logo not in ("logo.svg", "logo.png") or file.is_symlink() or not file.is_file() or file.stat().st_size > standard.MAX_LOGO:
        return standard.LOGOS.joinpath(standard.brands()[one.logo]["file"]).read_bytes() if one.logo in standard.brands() else None
    data = file.read_bytes()
    if _not_a_picture(data, one.logo.removeprefix("logo.")):
        return None
    if one.logo == "logo.svg":
        return data
    wide, high = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {wide} {high}"><image width="{wide}" height="{high}" '
            f'href="data:image/png;base64,').encode() + base64.b64encode(data) + b'"/></svg>'


def _not_a_picture(data: bytes, kind: str) -> str:
    if len(data) > standard.MAX_LOGO:
        return "is larger than 200 KB."
    if kind == "png":
        sides = [int.from_bytes(data[at:at + 4], "big") for at in (16, 20)]
        return "" if data.startswith(_PNG) and data[12:16] == b"IHDR" and all(16 <= side <= 4096
                                                                              for side in sides) and b"IEND" in data[-16:] else "is not a whole PNG."
    if unsafe := standard.unsafe_svg(data):
        return unsafe[0]
    try:
        drawn = {part.tag.rpartition("}")[2] for part in xml.etree.ElementTree.fromstring(data).iter()}
    except xml.etree.ElementTree.ParseError:
        return "is not a whole SVG."
    return "" if drawn & {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"} else "is an SVG with nothing drawn."


def _domains(one: Connector) -> list[str]:
    """Os sites da marca: os endereços com que o conector fala e os da documentação oficial dele."""
    auth = one.auth.get("oauth") or {}
    pages = [*one.docs, auth.get("where", ""), auth.get("authorize", ""), (one.auth.get("session") or {}).get("start", "")]
    hosts = [*one.hosts, *(urllib.parse.urlsplit(page).hostname or "" for page in pages)]
    return sorted({domain for host in hosts if (domain := _domain(host.partition(":")[0]))})


def _domain(host: str) -> str:
    """acme.example, de api.eu.acme.example."""
    names = host.lower().removeprefix("*.").split(".")
    if len(names) < 2 or "{" in names[-2] or names[-1].isdigit():
        return ""
    return ".".join(names[-3:] if len(names) > 2 and len(names[-1]) == 2 and names[-2] in _SHARED else names[-2:])


def _fetch(address: str, domains: Iterable[str], title: str) -> bytes:
    """Cada volta é conferida como a primeira. O túnel do Mac é quem abre a conexão:
    ele recusa este Mac e a rede dele, e liga no mesmo endereço que conferiu."""
    for _ in range(_HOPS):
        parts = urllib.parse.urlsplit(address)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not host or parts.username or parts.port not in (None, 443):
            raise Problem("A logo comes from an https address, like https://acme.example/brand/logo.svg.")
        if not any(host == domain or host.endswith(f".{domain}") for domain in domains):
            sites = words.listed(list(domains)) or "none yet: fill \"hosts\" and \"docs\" in connector.json first"
            raise Problem(f"{words.middle(host, 60)} is not a site of {title} (its sites: {sites}). Use its press or brand page, or leave the logo out: "
                          f"the screen shows the first letters.")
        found = _get(host, parts)
        if isinstance(found, bytes):
            return found
        address = urllib.parse.urljoin(address, found)
    raise Problem("That address keeps sending to another one. Use the address of the picture itself.")


def _get(host: str, parts: urllib.parse.SplitResult) -> bytes | str:
    """O conteúdo, ou para onde o site mandou."""
    with contextlib.closing(Proxy([host])) as door:
        line = http.client.HTTPSConnection("127.0.0.1", door.port, timeout=_PATIENCE, context=racky.http.tls())
        line.set_tunnel(host, 443)
        try:
            line.request("GET", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
                         headers={"accept": "image/svg+xml,image/png", "user-agent": "Racky"})
            answer = line.getresponse()
            if answer.status in (301, 302, 303, 307, 308) and (to := answer.getheader("location")):
                return to
            if answer.status != 200:
                raise Problem(f"{words.middle(host, 60)} answered {answer.status} for that address. "
                              f"Open the page, copy the address of the logo file and try again.")
            return answer.read(standard.MAX_LOGO + 1)
        except (OSError, http.client.HTTPException, UnicodeError) as error:
            why = (door.refusals() or ["it did not answer."])[0]
            raise Problem(f"Racky could not open {words.middle(host, 60)}: {why}") from error
        finally:
            line.close()
