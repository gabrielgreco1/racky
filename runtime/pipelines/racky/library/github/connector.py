"""GitHub: issues, pull requests e commits de um repositório. Um repositório público funciona sem login, com 60 pedidos por hora.

O número é a chave certa de um item: o `id` de um pull request muda conforme de onde ele vem. A lista de issues traz pull requests
misturados, mas volta vazia quando o repositório desligou as issues; por isso eles são lidos da lista deles. Estrelas ficaram de fora: desde
julho de 2026 só quem administra ou colabora no repositório pode listar quem deu.
"""

import datetime as dt
import re
import secrets

from racky.http import retry_after

API = "https://api.github.com"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
PATHS = {"repo_issues": "issues", "pull_requests": "pulls", "commits": "commits"}         # tabela → lista na API
EVENTS = {"repo_issues": "issues", "pull_requests": "pull_request", "commits": "push"}    # tabela → evento do webhook
MEANT = (200, 201, 304, 403, 404, 409, 429)   # todo status que diz algo a quem pergunta
PAGE = 100


def fetch(ctx):
    ctx.cursor = dict(ctx.cursor or {})
    for table in _bring(ctx):
        if not ctx.hurry():
            yield from _commits(ctx) if table == "commits" else _changed(ctx, table)


def _changed(ctx, table):
    """Do mais novo para o mais velho, até onde a última vez chegou. O que muda durante a leitura sobe ao topo: pode repetir, nunca some."""
    place = ctx.cursor.get(table) or {"until": _start(ctx)}
    if "next" in place:
        answer = _ask(ctx, place["next"])
    else:
        newest_first = {"state": "all", "sort": "updated", "direction": "desc", "per_page": PAGE}
        answer = _ask(ctx, f"{_address(ctx)}/{PATHS[table]}", params=newest_first, etag=place.get("etag"))
        if answer.status != 200:  # 304: nada mudou. 404: o repositório desligou esta parte
            return
        newest = max([place["until"], *(item["updated_at"] for item in answer.json())])
        place = {**place, "newest": newest, "etag": answer.headers.get("etag")}
    while True:
        items = answer.json()
        fresh = [item for item in items if item["updated_at"] >= place["until"]]
        more = _next(answer) if len(fresh) == len(items) else None
        ctx.cursor = {**ctx.cursor, table: {**place, "next": more} if more else {"until": place["newest"], "etag": place["etag"]}}
        yield {table: [_item(_name(item), item) for item in fresh if table == "pull_requests" or "pull_request" not in item]}
        if not more or ctx.hurry():
            return
        answer = _ask(ctx, more)


def _commits(ctx):
    """O que a ponta do ramo tem e a ponta da última vez não tinha. Por data, um ramo antigo juntado hoje passaria sem ninguém ver."""
    place = ctx.cursor.get("commits") or {}
    if "next" in place:
        answer = _ask(ctx, place["next"])
    else:
        answer = _ask(ctx, f"{_address(ctx)}/commits", params={"per_page": 1}, etag=place.get("etag"))
        if answer.status != 200:  # 304: nada novo. 409: o repositório ainda está vazio
            return
        old, top = place.get("head"), answer.json()[0]["sha"]
        place = {"top": top, "etag": answer.headers.get("etag")}
        answer = _ask(ctx, f"{_address(ctx)}/compare/{old}...{top}", params={"per_page": PAGE}) if old else None
        if answer is None or answer.status == 404:  # primeira vez, ou a ponta antiga não existe mais: lê a lista toda
            answer = _ask(ctx, f"{_address(ctx)}/commits", params={"sha": top, "since": _start(ctx) or None, "per_page": PAGE})
    while True:
        found, more = answer.json(), _next(answer)
        found = found["commits"] if isinstance(found, dict) else found
        ctx.cursor = {**ctx.cursor, "commits": {**place, "next": more} if more else {"head": place["top"], "etag": place["etag"]}}
        yield {"commits": [{**commit, "repository": _name(commit)} for commit in found]}
        if not more or ctx.hurry():
            return
        answer = _ask(ctx, more)


def rows(ctx, event):
    table = next((table for table in _bring(ctx) if EVENTS[table] == event.type), None)
    if table is None:  # `ping`, que chega quando o webhook nasce
        return {}
    body, repository = event.body, event.body["repository"]["full_name"]
    if table == "commits":
        in_main = body["ref"] == f"refs/heads/{body['repository']['default_branch']}"
        return {"commits": [{**commit, "repository": repository} for commit in body["commits"]] if in_main else []}
    item = body["issue" if table == "repo_issues" else "pull_request"]
    return {table: [{**_item(repository, item), "_deleted": body["action"] in ("deleted", "transferred")}]}


def register(ctx, address):
    """Um webhook por endereço. Se ele já existe, troca o segredo: o GitHub nunca mostra o antigo de novo."""
    hooks, secret = f"{_address(ctx)}/hooks", secrets.token_hex(32)
    wanted = {"active": True, "events": [EVENTS[table] for table in _bring(ctx)],
              "config": {"url": address, "content_type": "json", "secret": secret, "insecure_ssl": "0"}}
    known = _ask(ctx, hooks, params={"per_page": PAGE})
    if known.status == 404:
        ctx.stop("Only an admin of the repository can create its webhook. Sign in as one, or let Racky ask every 15 minutes.")
    old = next((hook["id"] for hook in known.json() if hook["config"].get("url") == address), None)
    hook = _ask(ctx, f"{hooks}/{old}", "PATCH", json=wanted) if old else _ask(ctx, hooks, "POST", json={"name": "web", **wanted})
    return {"id": str(hook.json()["id"]), "secret": secret}


def unregister(ctx, registered):
    ctx.http.delete(f"{_address(ctx)}/hooks/{registered['id']}", headers=HEADERS, ok=(204, 404))


def test(ctx):
    return {"account": _ask(ctx, f"{API}/user").json()["login"]}


# Peças ---------------------------------------------------------------------------------------------------------------------------


def _ask(ctx, address, method="GET", *, etag=None, **request):
    """Um 404 é o repositório que não existe, e aí não adianta seguir, ou só uma parte que ele não tem."""
    answer = ctx.http.request(method, address, headers={**HEADERS, "If-None-Match": etag}, ok=MEANT, **request)
    if answer.status in (403, 429):
        _refused(ctx, answer)
    if answer.status == 404 and address != _address(ctx) and _ask(ctx, _address(ctx)).status == 404:
        ctx.stop(f'GitHub has no repository "{ctx.config["repository"]}", or this sign-in cannot see it.')
    return answer


def _refused(ctx, answer):
    """"Espere" e "você não pode" chegam os dois como 403: quem diz qual é são os cabeçalhos. Insistir antes da hora pode dar bloqueio."""
    after, said = retry_after(answer.headers), str((answer.json() or {}).get("message"))
    if after is None and answer.headers.get("x-ratelimit-remaining") == "0":
        after = float(answer.headers["x-ratelimit-reset"]) - ctx.now
    if after is None and (answer.status == 429 or "rate limit" in said.lower()):
        after = 60
    if after is None:
        needs = answer.headers.get("x-accepted-github-permissions")
        ctx.stop(f"GitHub refused: {said}." + (f" It asks for the permission {needs}." if needs else ""))
    alone = answer.headers.get("x-ratelimit-limit") == "60"
    ctx.retry("GitHub asked to wait." + (" With a sign-in it allows 5,000 requests an hour instead of 60." if alone else ""), max(1, after))


def _next(answer):
    found = re.search(r'<([^>]+)>;\s*rel="next"', answer.headers.get("link", ""))
    return found and found[1]


def _name(item):
    """`https://api.github.com/repos/octocat/Hello-World/issues/1`: o nome de hoje, com as maiúsculas certas, como o webhook manda."""
    return "/".join(item["url"].split("/")[4:6])


def _item(repository, item):
    """Etiquetas e pessoas chegam como objetos cheios de endereços; na tabela só interessa o nome."""
    return {**item, "repository": repository, "assignees": [person["login"] for person in item.get("assignees") or ()],
            "labels": [label if isinstance(label, str) else label["name"] for label in item.get("labels") or ()]}


def _address(ctx):
    found = re.fullmatch(r"(?:https://github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?/?", str(ctx.config.get("repository") or "").strip())
    if not found:
        ctx.stop('"repository" must be like octocat/hello-world.')
    return f"{API}/repos/{found[1]}/{found[2]}"


def _bring(ctx):
    raw = ctx.config.get("bring") or list(PATHS)
    asked = raw if isinstance(raw, list) else re.split(r"[,\s]+", str(raw).strip())
    wrong = next((name for name in asked if name not in PATHS), None)
    if wrong is not None:
        ctx.stop(f'"bring" takes {", ".join(PATHS)}. "{str(wrong)[:40]}" is not one of them.')
    return [table for table in PATHS if table in asked]


def _start(ctx):
    asked = str(ctx.config.get("start_from") or "").strip()
    try:
        return f"{dt.date.fromisoformat(asked)}T00:00:00Z" if asked else ""
    except ValueError:
        ctx.stop(f'"start_from" must be a date like 2026-01-01, not "{asked[:40]}".')
