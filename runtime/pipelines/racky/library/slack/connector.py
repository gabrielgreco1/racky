"""Slack: escreve num canal (destino) ou lê as mensagens dele (fonte).

O Slack não tem como dizer "esta mensagem eu já mandei". Por isso cada mensagem nossa leva uma marca no `block_id`, que ninguém vê: a
primeira e a última linha que ela conta. Antes de escrever, lemos o canal, e o que já está lá não vai de novo. A mesma marca separa o que
nós escrevemos do que as pessoas escreveram.
"""

import datetime as dt
import hashlib
import itertools
import re
import urllib.parse

from racky import values

API = "https://slack.com/api"
PAGE = 200                # por pedido, como o Slack recomenda
SHOWN = 10                # linhas que aparecem quando uma mensagem resume muitas
LONGEST = 2900            # letras de uma mensagem: um bloco aceita 3.000
DAY = 86400
SIGN_IN = ("invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired")
LATER = ("ratelimited", "rate_limited", "internal_error", "fatal_error", "service_unavailable", "request_timeout", "team_added_to_org")
NOT_THERE = "This sign-in is not in the channel. In Slack, join the channel, or type /invite in it to add the app."
_channels = {}            # (equipe, nome) → id: um aviso por mensagem não pode custar uma pergunta ao Slack a cada vez


# Fonte ---------------------------------------------------------------------------------------------------------------------------
def fetch(ctx):
    """As mais novas vêm primeiro, então `newest` só vira ponto de partida quando a leitura chega ao fim."""
    channel, place = _channel(ctx), dict(ctx.cursor or {})
    oldest = place.get("oldest") or f"{max(_start(ctx), float(place.get('newest') or 0) - DAY):.6f}"
    while True:
        answer = _history(ctx, channel, oldest, place.get("page"))
        page = _next(answer)
        newest = max([place.get("newest") or oldest, *(message["ts"] for message in answer["messages"])], key=float)
        ctx.cursor = place = {"oldest": oldest, "page": page, "newest": newest} if page else {"newest": newest}
        yield {"messages": [_row(channel, {"reply_count": 0, **message}) for message in answer["messages"] if not _mark(message)]}
        if not page or ctx.hurry():
            return


def rows(ctx, event):
    """O aviso traz a mensagem nova, a que mudou (em `message`) ou só a hora da que foi apagada (`deleted_ts`)."""
    if event.type != "message":
        return {}
    body, place = event.body["event"], (event.body["team_id"], ctx.config.get("channel"))
    if place not in _channels:
        _channels[place] = _channel(ctx)
    if body["channel"] != _channels[place]:
        return {}
    if body.get("subtype") == "message_deleted":
        return {"messages": [{"channel": body["channel"], "ts": body["deleted_ts"], "_deleted": True}]}
    message = body["message"] if body.get("subtype") == "message_changed" else body
    return {"messages": [] if _mark(message) else [_row(body["channel"], message)]}  # sem isto o pipeline conversaria sozinho


def _row(channel, message):
    text = (message.get("text") or "").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")  # as três trocas que o Slack faz
    return {**message, "channel": channel, "text": text, "files": [file.get("name") for file in message.get("files") or ()]}


# Destino -------------------------------------------------------------------------------------------------------------------------
def prepare(ctx):
    if not str(ctx.config.get("text") or "").strip():
        ctx.stop('"text" is missing. Write the message, like {name} bought {order_total:money}.')
    _channel(ctx)


def write(ctx, rows):
    channel, limit = _channel(ctx), _limit(ctx)
    ids = ctx.table.get("ids") or [hashlib.sha256(values.dumps(row).encode()).hexdigest()[:32] for row in rows]
    due, sent = {id: row for id, row in zip(ids, rows) if not row.get("_deleted")}, list(_sent(ctx, channel, rows))
    for message in sent:
        if message["first"] in ids and message["last"] in ids:
            for id in ids[ids.index(message["first"]):ids.index(message["last"]) + 1]:
                due.pop(id, None)
    groups = [list(due.items())] if len(due) > limit else [[item] for item in due.items()]
    recent = [message for message in sent if message["at"] > ctx.now - 60]
    for done, group in enumerate(groups):
        if len(recent) + done >= limit:
            ctx.retry(f"This channel got {limit} messages in a minute. The rest goes in the next one.", 61)
        _post(ctx, channel, group)


def read(ctx, limit):
    week = _ours(ctx, _channel(ctx), ctx.now - 7 * DAY)
    return [{"sent_at": dt.datetime.fromtimestamp(message["at"], dt.timezone.utc), "rows": message["rows"], "text": message["text"]}
            for message in itertools.islice(week, limit)]


def count(ctx):
    ctx.stop("Slack does not say how many messages a channel has.")


def _limit(ctx):
    try:
        return max(1, int(ctx.config.get("per_minute") or 20))
    except ValueError:
        ctx.stop('"per_minute" must be a number, like 20.')


def _post(ctx, channel, group):
    ids, rows = zip(*group)
    if len(rows) == 1:
        text = _line(ctx, rows[0], LONGEST)
    else:
        lines = [f"• {_line(ctx, row, LONGEST // SHOWN - 10)}" for row in rows[:SHOWN]]
        text = "\n".join([f"*{len(rows)} new rows*", *lines, *([f"and {len(rows) - SHOWN} more"] if len(rows) > SHOWN else [])])
    mark = f"racky:{ids[0]}:{ids[-1]}:{len(ids)}"
    _call(ctx, "POST", "chat.postMessage", channel=channel, text=text, unfurl_links=False, unfurl_media=False,
          blocks=[{"type": "section", "block_id": mark, "text": {"type": "mrkdwn", "text": text, "verbatim": True}}])


def _line(ctx, row, longest):
    """O que vem da linha é dado: um cliente chamado `<!channel>` não pode avisar o canal inteiro."""
    text = ctx.text(str(ctx.config["text"]), {name: _escaped(value) for name, value in row.items()}).strip() or "(empty)"
    link = ctx.text(str(ctx.config.get("link") or ""), row)
    link = f" <{_escaped(urllib.parse.quote(link, safe=':/?#[]@!$&()*+,;=%~'))}|Open>" if link.startswith("https://") else ""
    return text[:longest - len(link)] + link if len(link) < longest / 2 else text[:longest]


def _escaped(value):
    if isinstance(value, (dict, list)):
        value = values.dumps(value)
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") if isinstance(value, str) else value


def _sent(ctx, channel, rows):
    """As nossas mensagens que podem falar destas linhas, e as do último minuto. `_v` é a hora em que a linha mudou, em milissegundos."""
    times = [row["_v"] / 1000 if row.get("_v", 0) > 10 ** 12 else ctx.now - DAY for row in rows]
    return _ours(ctx, channel, min([*times, ctx.now]) - 60)


def _ours(ctx, channel, since):
    """As nossas mensagens, da mais nova para a mais velha."""
    page = None
    while True:
        answer = _history(ctx, channel, f"{since:.6f}", page)
        for message in answer["messages"]:
            if _mark(message):
                yield {**_mark(message), "at": float(message["ts"]), "text": message.get("text")}
        page = _next(answer)
        if not page:
            return


def _mark(message):
    for block in message.get("blocks") or ():
        found = re.fullmatch(r"racky:(\w+):(\w+):(\d+)", block.get("block_id") or "")
        if found:
            return {"first": found[1], "last": found[2], "rows": int(found[3])}


# O Slack -------------------------------------------------------------------------------------------------------------------------
def test(ctx):
    return {"account": _call(ctx, "POST", "auth.test")["team"]}


def _call(ctx, method, name, **arguments):
    """O Slack responde 200 até quando recusa: o motivo vem no corpo, como um nome."""
    sent = {"params": arguments} if method == "GET" else {"json": arguments}
    answer = ctx.http.request(method, f"{API}/{name}", **sent).json()
    error = None if answer.get("ok") else answer.get("error") or "no answer"
    if error in SIGN_IN:
        ctx.sign_in("Slack no longer accepts this sign-in.")
    if error in LATER:
        ctx.retry(f"Slack had a problem ({error}).")
    if error in ("not_in_channel", "channel_not_found"):
        ctx.stop(NOT_THERE)
    if error == "missing_scope":
        ctx.stop(f"The Slack app needs the permission {answer.get('needed')}. Add it in OAuth & Permissions and install the app again.")
    if error:
        ctx.stop(f"Slack refused: {error}.")
    return answer


def _history(ctx, channel, oldest, page):
    return _call(ctx, "GET", "conversations.history", channel=channel, oldest=oldest, cursor=page, limit=PAGE)


def _next(answer):
    return (answer.get("response_metadata") or {}).get("next_cursor")


def _channel(ctx):
    """O id do canal. Um nome é procurado só entre os canais em que o login está, que é onde ele pode ler e escrever."""
    asked, page = str(ctx.config.get("channel") or "").strip(), None
    found = re.search(r"(?:^|/)([CG][A-Z0-9]{8,})(?:[/?]|$)", asked)  # o id, sozinho ou dentro do link do canal
    if found:
        return found[1]
    while True:
        answer = _call(ctx, "GET", "users.conversations", types="public_channel,private_channel", limit=999, cursor=page)
        for channel in answer["channels"]:
            if channel["name"] == asked.lstrip("#").lower():
                return channel["id"]
        page = _next(answer)
        if not page:
            ctx.stop(NOT_THERE)


def _start(ctx):
    asked = str(ctx.config.get("start_from") or "").strip()
    try:
        return dt.datetime.fromisoformat(asked).replace(tzinfo=dt.timezone.utc).timestamp() if asked else ctx.now - 30 * DAY
    except ValueError:
        ctx.stop(f'"start_from" must be a date like 2026-01-01, not "{asked[:40]}".')
