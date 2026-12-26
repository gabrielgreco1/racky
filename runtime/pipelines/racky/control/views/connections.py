"""A tela Connections (ConnectionsDoc). Conta pura sobre o que `connections.py` já sabe."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from racky.control import words
from racky.places.base import Deployment, Thing

GOOD = {"text": "Connected", "tone": "good"}
WAITING = ("cloud", "new")     # `kind` de quem não tem nada no cofre: algo da nuvem que entra pelo papel dela, ou que ainda espera a senha
TOOLS = {"claude": "Claude Code", "codex": "Codex"}


@dataclass(frozen=True, slots=True)
class Cloud:
    """O que se sabe de uma nuvem agora. `state`: asking (ainda sem resposta), in, out, install ou problem."""

    place: str
    command: str                         # "aws login"
    link: str                            # a página oficial da ferramenta
    state: str = "asking"
    text: str = ""                       # o problema, para a pessoa
    selected: bool = False
    things: tuple[Thing, ...] = ()
    running: tuple[Deployment, ...] = ()  # pipelines nossos criados de outro Mac


@dataclass(frozen=True, slots=True)
class App:
    """Um app em que dá para entrar com um clique e ninguém entrou ainda."""

    id: str
    title: str
    mark: Mapping[str, str]
    way: str                             # "Google"


def document(saved: Sequence[Mapping[str, Any]], clouds: Sequence[Cloud], apps: Sequence[App], agents: Sequence[Mapping[str, Any]] | None,
             uses: Mapping[str, Sequence[str]], stopped: Collection[str], pages: int) -> dict[str, Any]:
    """`agents`: o que o app empurrou, None sem app. `uses`: conexão → os pipelines que param sem ela. `stopped`: as que o app não aceita mais."""
    chosen = next((one for one in clouds if one.selected), None)
    found = _found(chosen, clouds, {one["found"]: one for one in saved if one.get("found")}, uses)
    there = {item["id"] for item in found["items"]} if found else set()     # o que já está no quadro da nuvem não aparece duas vezes
    signed = [one for one in saved if one["kind"] not in WAITING and one.get("found") not in there]
    databases = [_database(one, uses[one["id"]], one["id"] in stopped) for one in signed if _is_database(one)]
    others = [card for one in signed if not _is_database(one) for card in _apps(one, uses[one["id"]], one["id"] in stopped)]
    new = [_card(one.id, one.mark, one.title, f"Sign in with {one.way}", action=act("sign_in", "Sign in", args={"id": one.id})) for one in apps]
    return {"title": "Connections", "text": "Sign in once. Every pipeline can use it, on this Mac and in the cloud.",
            "ai": _agents(agents), "ai_note": "You sign in inside the original tool. Racky never sees or stores that login.",
            "clouds": [_cloud(one) for one in clouds],
            "clouds_text": "Pick one when you set up Racky. Claude builds there with the official command line tool, on your login.",
            "found": found, "found_note": "Only the agent that builds uses this login. Agents that browse the web never get it.",
            "databases": databases, "databases_add": act("sign_in", "Add a database", icon="plus", args={"provider": "postgres"}),
            "others": [*_told(others), *new], "pages": _pages(pages)}


def _pages(pages: int) -> dict[str, Any] | None:
    if not pages:
        return None
    return {"text": f"{words.many(pages, 'page is', 'pages are')} open in your browser",
            "action": act("pages.close", "Close it" if pages == 1 else "Close them", "plain")}


def act(id: str, label: str, style: str = "outline", **more: Any) -> dict[str, Any]:
    return {"id": id, "label": label, "style": style, **more}


def _card(id: str, mark: Mapping[str, str], title: str, text: str, **more: Any) -> dict[str, Any]:
    return {"id": id, "mark": dict(mark), "title": title, "text": text, "mono": False, "state": None, "action": None, "note": None, "selected": False,
            "menu": [], **more}


def _agents(agents: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    if agents is None:
        return [_card(id, {"logo": id}, title, words.OPEN_RACKY, places=[]) for id, title in TOOLS.items()]
    return [_agent(one) for one in agents]


def _agent(one: Mapping[str, Any]) -> dict[str, Any]:
    state = {"in": ("Signed in", "good"), "out": ("Signed out", "warn"), "missing": ("Not on this Mac", "neutral")}[one["state"]]
    places = ["This Mac"] if one["state"] == "in" else []
    return _card(one["id"], {"logo": one["id"]}, one["title"], one["text"], state={"text": state[0], "tone": state[1]},
                 note=f"Sign in inside {one['title']}" if one["state"] == "out" else None, places=places)


def _cloud(cloud: Cloud) -> dict[str, Any]:
    args = {"id": cloud.place}
    shown: dict[str, Any] = {
        "asking": {"note": "Checking"}, "in": {"state": {"text": "Signed in", "tone": "good"}}, "out": {"action": act("sign_in", "Sign in", args=args)},
        "problem": {"note": cloud.text, "action": act("sign_in", "Try again", args=args)},
        "install": {"note": f"The {words.PLACES[cloud.place]} tool is not on this Mac yet.", "action": act("ui.open", "Install", args={"url": cloud.link}),
                    "menu": [act("sign_in", "Check again", "plain", args=args)]}}[cloud.state]
    return _card(cloud.place, {"logo": cloud.place}, words.PLACES[cloud.place], cloud.command, mono=True, selected=cloud.selected, **shown)


def _found(chosen: Cloud | None, clouds: Sequence[Cloud], added: Mapping[str, Mapping[str, Any]],
           uses: Mapping[str, Sequence[str]]) -> dict[str, Any] | None:
    """O que já existe na nuvem escolhida e, de todas, o que roda lá e este Mac ainda não conhece."""
    items = [_running(one.place, deployment) for one in clouds for deployment in one.running]
    items += [_thing(one, added.get(thing_id(one)), uses) for one in chosen.things] if chosen else []
    if chosen is None or not items:
        return None
    return {"mark": {"logo": chosen.place}, "title": ["Found in your", words.PLACES[chosen.place], "account"],
            "text": "No host or password to type. Drop any of these on a pipeline.", "items": items}


def _running(place: str, deployment: Deployment) -> dict[str, Any]:
    args = {"place": place, "account": deployment.account.id, "pipeline": deployment.pipeline}
    return _card(f"{place}:{deployment.pipeline}", {"logo": place}, deployment.pipeline, f"Also running in this account, {words.PLACES[place]}",
                 action=act("pipeline.adopt", "Bring it here", args=args))


def thing_id(thing: Thing) -> str:
    """`rds:shop-prod`: o mesmo a cada vez que a conta é lida."""
    return f"{thing.logo.partition('_')[2] or thing.logo}:{thing.title}"


def _thing(thing: Thing, added: Mapping[str, Any] | None, uses: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    id, mark = thing_id(thing), {"logo": thing.logo}
    if added:
        names = uses[added["id"]]
        state = {"text": "Added", "tone": "neutral"} if added["kind"] == "new" else GOOD     # ninguém entrou: só o endereço está guardado
        return _card(id, mark, thing.title, thing.text, state=state, menu=[_who(thing.text, added["account"], names), _leave(added["id"], names)])
    if not thing.connector:   # senhas: a pessoa sabe que existem, e ninguém as copia
        return _card(id, mark, thing.title, thing.text, note="Never copied")
    return _card(id, mark, thing.title, thing.text, action=act("connection.use", "Add", args={"id": id}))


def _is_database(one: Mapping[str, Any]) -> bool:
    return bool(one["fields"].get("host") and one["fields"].get("database"))


def _database(one: Mapping[str, Any], names: Sequence[str], stopped: bool) -> dict[str, Any]:
    fields = {name: words.visible(value) for name, value in one["fields"].items()}
    text = f"{one['title']}, as {fields['user']}" if fields.get("user") else one["title"]
    return _account(one, one["app"], one["id"], f"{fields['database']} on {fields['host']}", text, names, stopped)


def _apps(one: Mapping[str, Any], names: Sequence[str], stopped: bool) -> list[dict[str, Any]]:
    """Um cartão por app: a mesma conta do Google aparece em BigQuery e em Google Sheets."""
    ids = {app: one["id"] if len(one["apps"]) == 1 else f"{one['id']}/{app}" for app in one["apps"]}
    return [_account(one, app, ids[app], words.visible(about["title"]), f"Sign in with {one['title']}", names, stopped) for app, about in one["apps"].items()]


def _account(one: Mapping[str, Any], app: str, id: str, title: str, text: str, names: Sequence[str], stopped: bool) -> dict[str, Any]:
    mark, connection = one["apps"][app]["mark"], {"connection": one["id"]}
    if one.get("left"):   # saiu daqui, e uma nuvem não respondeu para apagar a cópia dela
        note = f"Signed out here. {words.listed([words.PLACES[place] for place in one['left']])} still has a copy."
        return _card(id, mark, title, text, note=note, action=act("connection.remove", "Erase it", args=connection))
    another = [act("sign_in", "Add another account", "plain", icon="plus", args={"id": app})] if one["apps"][app]["ours"] else []
    menu = [_who(one["title"], one["account"], names), *another, _leave(one["id"], names)]
    if stopped:
        again = act("sign_in", "Sign in again", args=connection)
        return _card(id, mark, title, text, note="It does not accept this sign-in any more.", action=again, menu=menu)
    return _card(id, mark, title, text, state=GOOD, menu=menu)


def _told(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Duas contas do mesmo app dizem qual é qual; uma só não precisa."""
    titles = [card["title"] for card in cards]
    return [{**card, "text": card["menu"][0]["label"]} if titles.count(card["title"]) > 1 and card["menu"] else card for card in cards]


def _who(title: str, account: str, names: Sequence[str]) -> dict[str, Any]:
    return act("connection.show", f"{title}, as {words.visible(account)}" if account else title, "plain",
               off=f"Used by {words.listed(list(names), most=len(names))}" if names else "No pipeline uses it yet")


def leaving(names: Sequence[str]) -> str:
    if not names:
        return "No pipeline uses it now."
    return f"{words.listed(list(names), most=len(names))} {'stops' if len(names) == 1 else 'stop'} asking for new data until you sign in again."


def _leave(id: str, names: Sequence[str]) -> dict[str, Any]:
    return act("connection.remove", "Sign out", "danger", args={"connection": id}, ask=f"Sign out? {leaving(names)}")
