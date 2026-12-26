"""Gmail: cada e-mail novo, e as planilhas que vêm nele.

A posição é o `historyId`: a Google devolve o que entrou na pasta depois dele, então nada se perde entre duas visitas nem é lido à toa.
Ela esquece um `historyId` velho (404) depois de uma semana, às vezes em horas: aí o que chegou desde a última visita é procurado pela
data.
"""

import base64
import datetime as dt
import functools
import re

import racky_mail
from racky.http import HTTPError

URL = "https://gmail.googleapis.com/gmail/v1/users/me"
PLAIN = re.compile(r"[\w.+@-]+")  # o que vai na busca sem virar comando dela


def test(ctx):
    return {"account": _ask(ctx, "/profile")["emailAddress"]}


def fetch(ctx):
    rules, label = racky_mail.Rules(ctx), _label(ctx)
    if not ctx.cursor or ctx.cursor["label"] != label:
        ctx.cursor = racky_mail.start(ctx, label=label, **_now(ctx))
    yield from racky_mail.deliver(ctx, rules, _new(ctx, rules, label))


def _now(ctx):
    return {"history": _ask(ctx, "/profile")["historyId"], "last": ""}


def _new(ctx, rules, label):
    """`(posição, id, ler)`: primeiro o que se pediu por data, depois o que entrou na pasta desde a posição."""
    if ctx.cursor["since"]:
        yield from _by_date(ctx, rules, label)
    try:
        yield from _changes(ctx, rules, label)
    except HTTPError as error:
        if error.status != 404:
            raise
        ctx.cursor.update(_now(ctx), since=racky_mail.again(ctx))  # a posição nova vem primeiro: o que chegar no meio fica depois dela
        yield from _by_date(ctx, rules, label)
        yield from _changes(ctx, rules, label)


def _changes(ctx, rules, label):
    asked = {"startHistoryId": ctx.cursor["history"], "labelId": label, "historyTypes": ["messageAdded", "labelAdded"], "maxResults": 500}
    newest = 0
    for page in _pages(ctx, "/history", **asked):
        newest = newest or int(page["historyId"])  # o da 1ª página: o que chegar durante a leitura fica para a próxima visita
        for record in page.get("history") or ():
            moved = [one for one in record.get("labelsAdded") or () if label in one["labelIds"]]  # chegou antes e entrou na pasta agora
            for id in dict.fromkeys(one["message"]["id"] for one in [*(record.get("messagesAdded") or ()), *moved]):
                yield {}, id, functools.partial(_read, ctx, rules, id)
            yield {"history": record["id"]}, None, None
    yield {"history": str(max(newest, int(ctx.cursor["history"])))}, None, None


def _by_date(ctx, rules, label):
    """Um dia por vez: a lista vem sem data e sem ordem prometida, e assim parar no meio de um mês não recomeça o mês."""
    since, last = ctx.cursor["since"], ctx.cursor["last"]
    asked = {"labelIds": label, "includeSpamTrash": str(label in ("SPAM", "TRASH")).lower(), "maxResults": 500}
    while since < ctx.now:
        end = since + racky_mail.DAY
        until = f" before:{end + 1}" if end < ctx.now else ""  # o último dia fica aberto: o relógio daqui pode estar atrasado
        pages = _pages(ctx, "/messages", q=f"after:{since - 1}{until}{_senders(rules)}", **asked)
        for id in sorted(one["id"] for page in pages for one in page.get("messages") or ()):
            if id > last:
                yield {"since": since, "last": id}, id, functools.partial(_read, ctx, rules, id)
        since, last = end, ""
        yield {"since": since, "last": last}, None, None
    yield {"since": None, "at": int(ctx.now)}, None, None


def _senders(rules):
    """O remetente já vai na busca, sempre mais largo que o filtro, que confere de novo: `no-reply*@acme.com` vira `from:acme.com`."""
    asked = [one if PLAIN.fullmatch(one) else one.partition("@")[2] for one in rules.senders]
    return f" {{{' '.join('from:' + one for one in asked)}}}" if asked and all(map(PLAIN.fullmatch, asked)) else ""


# Um e-mail -----------------------------------------------------------------------------------------------------------------------
def _read(ctx, rules, id):
    try:
        if rules.senders or rules.subject:  # primeiro só o cabeçalho: custa um terço da cota do e-mail inteiro
            head = _ask(ctx, f"/messages/{id}", format="metadata", metadataHeaders=["From", "Subject"])
            if not rules.head(_mail(head)):
                return None
        found = _ask(ctx, f"/messages/{id}", format="full")
        mail = _mail(found)
        mail["text"], files = _parts(ctx, id, found.get("payload") or {})
    except HTTPError as error:
        if error.status == 404:
            return None  # apagado depois de entrar na lista
        raise
    return mail, files


def _mail(found):
    head, at = _head(found.get("payload") or {}), found.get("internalDate")  # a hora da Google, não a que o remetente escreveu
    when = dt.datetime.fromtimestamp(int(at) // 1000, dt.timezone.utc) if at else None  # falta quando só se pede o cabeçalho
    return racky_mail.mail(found["id"], *racky_mail.sender(head.get("from")), head.get("subject"), when)


def _parts(ctx, id, payload):
    texts, files, waiting = {"text/plain": [], "text/html": []}, [], [(payload, True)]
    while waiting:
        part, own = waiting.pop(0)  # falso dentro de um e-mail encaminhado como anexo: o texto dele não é o deste
        type, name, body, head = part.get("mimeType") or "", part.get("filename"), part.get("body") or {}, _head(part)
        size, read = body.get("size") or 0, functools.partial(_content, ctx, id, body)
        loose = not head.get("content-disposition", "").lower().startswith("attachment")
        if type == "message/rfc822" and body.get("attachmentId"):
            files.append((racky_mail.forwarded(name), size, read))
        elif type == "message/rfc822":
            files.append((racky_mail.forwarded(name), None, "is an e-mail, not a sheet."))
            waiting[:0] = [(one, False) for one in part.get("parts") or ()]
        elif part.get("parts"):
            waiting[:0] = [(one, own) for one in part["parts"]]
        elif loose and type.startswith("image/"):
            continue  # imagem solta no texto é enfeite: o logo, a assinatura
        elif name or not loose or type == "text/csv":
            files.append((racky_mail.named(name, type), size, read))
        elif own and type in texts:
            texts[type].append(_letters(read(), head.get("content-type", "")))
    return racky_mail.written(texts["text/plain"], texts["text/html"]), files


def _head(part):
    return {(one.get("name") or "").lower(): one.get("value") or "" for one in part.get("headers") or ()}


def _content(ctx, id, body):
    """O texto vem dentro da resposta; um arquivo, num pedido à parte."""
    if body.get("attachmentId"):
        body = _ask(ctx, f"/messages/{id}/attachments/{body['attachmentId']}")
    return base64.urlsafe_b64decode((body.get("data") or "") + "==")


def _letters(data, content_type):
    """A Google costuma dar o texto já em UTF-8, mesmo que o cabeçalho ainda diga outra coisa. O japonês antigo se denuncia pelo ESC."""
    said = re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", content_type, re.IGNORECASE)
    charset = said[1] if said else None
    return racky_mail.decode(data, charset) if b"\x1b" in data else racky_mail.decode(data, "utf-8", charset)


# Pedidos -------------------------------------------------------------------------------------------------------------------------
def _label(ctx):
    asked = str(ctx.config.get("folder") or "INBOX").strip()
    if asked.upper() == "INBOX":
        return "INBOX"
    labels = _ask(ctx, "/labels").get("labels") or []
    found = next((one["id"] for one in labels if asked.casefold() in (one["name"].casefold(), one["id"].casefold())), None)
    return found or ctx.stop(f'There is no label "{asked[:60]}" in this mailbox. It has: {", ".join(one["name"] for one in labels[:40])}.')


def _pages(ctx, path, **params):
    page = {"nextPageToken": None}
    while "nextPageToken" in page:
        page = _ask(ctx, path, pageToken=page["nextPageToken"], **params)
        yield page


def _ask(ctx, path, **params):
    try:
        return ctx.http.get(URL + path, params=params).json()
    except HTTPError as error:
        if error.status == 403:
            _refused(ctx, error)
        raise


def _refused(ctx, error):
    """A Google responde 403 para coisas bem diferentes. O motivo de verdade vem dentro da resposta."""
    said = (error.json() or {}).get("error") or {}
    reasons = {one.get("reason") for one in [*(said.get("errors") or ()), *(said.get("details") or ())]}
    if reasons & {"rateLimitExceeded", "userRateLimitExceeded"}:
        ctx.retry("Gmail asked to go slower.", 60)
    if "dailyLimitExceeded" in reasons:
        ctx.retry("Your Google project used all its Gmail requests of today.", 3600)
    if reasons & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        ctx.sign_in("Racky cannot read this mailbox. Sign in again and keep the box for reading e-mail checked.")
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED"}:
        ctx.stop("The Gmail API is off in your Google project. Turn it on in Google Cloud, under APIs and services.")
    if "domainPolicy" in reasons:
        ctx.stop("Your company does not let apps read Gmail. Ask the Google Workspace admin to allow yours.")
