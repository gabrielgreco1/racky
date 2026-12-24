"""Google Calendar: os eventos de um calendário, só o que mudou.

Cada leitura termina com um `nextSyncToken`: mandado na próxima vez, o Google devolve só o que mudou desde ali, inclusive o que foi apagado.
O aviso (webhook) chega vazio: diz apenas que algo mudou. Quem pergunta o quê é `rows`.
"""

import datetime as dt
import hashlib
import secrets
import urllib.parse

from racky.http import HTTPError

API = "https://www.googleapis.com/calendar/v3"
DAY = 86400
BEFORE = 600  # segundos: o aviso pode chegar um pouco depois da mudança
WAIT = ("rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded")


def fetch(ctx):
    """O cursor é o que mandar no próximo pedido: por onde começar ou de onde continuar, e a página."""
    begin = {"timeMin": _start(ctx)}
    place = ctx.cursor or begin
    page = _list(ctx, place, forgot=(400, 410))
    if page is None:  # o lugar guardado venceu: o Google manda ler tudo de novo
        place, page = begin, _list(ctx, begin)
    while True:
        more = page.get("nextPageToken")
        ctx.cursor = place = {**place, "pageToken": more} if more else {"syncToken": page["nextSyncToken"]}
        yield {"events": _rows(page)}
        if not more or ctx.hurry():
            return
        page = _list(ctx, place)


def rows(ctx, event):
    asked, found = {"timeMin": _start(ctx), "updatedMin": _iso(event.at - BEFORE)}, []
    page = _list(ctx, asked, forgot=(410,))  # 410: o aviso ficou guardado por semanas, e a leitura de sempre já trouxe a mudança
    while page:
        found += _rows(page)
        more = page.get("nextPageToken")
        page = _list(ctx, {**asked, "pageToken": more}) if more else None
    return {"events": found}


def _rows(page):
    """De um evento apagado o Google só garante o id."""
    return [{**event, "calendar": page.get("summary"), "all_day": "date" in event.get("start", {}),
             "_deleted": event.get("status") == "cancelled"} for event in page["items"]]


def register(ctx, address):
    """O Google não lista os canais abertos nem renova um: antes de `expires_at` abre-se outro, e `unregister` fecha o antigo.

    O nome tem de ser novo a cada canal. Ele sai do endereço e do dia: repetir no mesmo dia acha o nome em uso (400 ou 409), abre o
    seguinte e fecha o que já existia.
    """
    proof, used = secrets.token_urlsafe(32), []
    for turn in range(9):
        name = hashlib.sha256(f"{address} {_events(ctx)} {ctx.now // DAY} {turn}".encode()).hexdigest()[:40]
        asked = {"id": name, "type": "web_hook", "address": address, "token": proof}
        answer = _ask(ctx, "POST", f"{_events(ctx)}/watch", json=asked, ok=(200, 400, 409))
        if answer.status == 200:
            break
        used.append(name)
    else:
        ctx.stop(f"Google Calendar refused the webhook: {answer.json()['error']['message']}")
    channel = answer.json()
    for other in used:
        _stop(ctx, other, channel["resourceId"])
    return {"id": name, "resource": channel["resourceId"], "secret": proof, "expires_at": int(channel["expiration"]) // 1000}


def unregister(ctx, registered):
    _stop(ctx, registered["id"], registered["resource"])


def _stop(ctx, id, resource):
    _ask(ctx, "POST", f"{API}/channels/stop", json={"id": id, "resourceId": resource}, ok=(200, 204, 404))


def test(ctx):
    return {"account": _list(ctx, {"maxResults": 1})["summary"]}


# O Google ------------------------------------------------------------------------------------------------------------------------
def _events(ctx):
    name = str(ctx.config.get("calendar") or "primary").strip()
    return f"{API}/calendars/{urllib.parse.quote(name, safe='')}/events"


def _list(ctx, asked, forgot=()):
    """Uma página, ou None quando o Google responde que já esqueceu o lugar de onde pedimos para continuar."""
    asked = {"maxResults": 250, "singleEvents": "true", "showDeleted": "true", **asked}
    answer = _ask(ctx, "GET", _events(ctx), params=asked, ok=(200, *forgot))
    return answer.json() if answer.status == 200 else None


def _ask(ctx, method, url, **request):
    try:
        return ctx.http.request(method, url, **request)
    except HTTPError as error:
        said = (error.json() or {}).get("error", {})
        reason = said["errors"][0].get("reason") if said.get("errors") else None
        if error.status == 403 and reason in WAIT:
            ctx.retry("Google Calendar asked to wait.", error.retry_after)
        if error.status == 410:
            ctx.retry("Google Calendar lost the place. The next try reads it all again.")
        if error.status == 404:
            ctx.stop(f'This account cannot see the calendar "{ctx.config.get("calendar") or "primary"}". Check the calendar ID.')
        if error.status in (400, 403):
            ctx.stop(f"Google Calendar refused: {said.get('message') or reason or error}")
        raise


def _start(ctx):
    asked = str(ctx.config.get("start_from") or "").strip()
    try:
        return f"{dt.date.fromisoformat(asked)}T00:00:00Z" if asked else _iso(ctx.now - 30 * DAY)
    except ValueError:
        ctx.stop(f'"start_from" must be a date like 2026-01-01, not "{asked[:40]}".')


def _iso(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
