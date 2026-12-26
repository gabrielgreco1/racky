"""Outlook: cada e-mail novo de uma conta Microsoft (Outlook.com ou Microsoft 365), e as planilhas que vêm nele.

A posição é o `deltaLink`: a Microsoft guarda nele o que já mostrou e devolve só o que entrou na pasta depois. Quando ela o esquece, um link
novo começa de agora e o que chegou desde a última visita é procurado pela data.
"""

import datetime as dt
import functools
import urllib.parse

import racky_mail
from racky.http import HTTPError

URL = "https://graph.microsoft.com/v1.0/me"
SAME_ID = {"prefer": 'IdType="ImmutableId"'}  # em todo pedido: o id comum muda quando o e-mail troca de pasta
HEAD = "id,subject,from,receivedDateTime"
ENOUGH = 4000                                 # um link com filtro de data só mostra 5.000 e-mails: antes disso, começa outro
KNOWN = ("inbox", "archive", "junkemail", "sentitems", "deleteditems", "drafts")  # valem em qualquer idioma


def test(ctx):
    _ask(ctx, f"{URL}/mailFolders/inbox", **{"$select": "id"})  # prova que dá para ler e-mail; o perfil, sozinho, não prova
    me = _ask(ctx, URL, **{"$select": "mail,userPrincipalName"})
    return {"account": me.get("mail") or me["userPrincipalName"]}


def fetch(ctx):
    rules, folder = racky_mail.Rules(ctx), _folder(ctx)
    if not ctx.cursor or ctx.cursor["folder"] != folder:
        ctx.cursor = racky_mail.start(ctx, folder=folder, **_now(ctx, folder))
    yield from racky_mail.deliver(ctx, rules, _new(ctx, rules, folder))


def _now(ctx, folder):
    """Um link que já viu o que está na pasta. O filtro só evita ler uma pasta de anos: ele começa no e-mail mais novo de agora.

    Um e-mail com data do futuro, comum em caixa que mudou de servidor, não conta como o mais novo: esconderia tudo o que chegasse até lá.
    """
    place, asked = f"{URL}/mailFolders/{folder}/messages", {"$orderby": "receivedDateTime desc", "$select": "receivedDateTime", "$top": 1}
    newest = _ask(ctx, place, **{"$filter": f"receivedDateTime lt {_time(ctx.now)}"}, **asked)["value"]
    after = newest[0]["receivedDateTime"] if newest else _time(0)
    for page in _pages(ctx, f"{place}/delta", **{"changeType": "created", "$select": HEAD, "$filter": f"receivedDateTime gt {after}"}):
        link = page.get("@odata.deltaLink")
    return {"link": link, "after": after, "seen": 0}


def _new(ctx, rules, folder):
    """`(posição, id, ler)`: primeiro o que se pediu por data, depois o que entrou na pasta desde a posição."""
    if ctx.cursor["since"]:
        yield from _by_date(ctx, rules, folder)
    if not (yield from _changes(ctx, rules)):
        ctx.cursor.update(_now(ctx, folder), since=racky_mail.again(ctx))
        yield from _by_date(ctx, rules, folder)
        yield from _changes(ctx, rules)


def _changes(ctx, rules):
    """Falso quando o link acabou: venceu, ou está perto de encher."""
    try:
        for page in _pages(ctx, ctx.cursor["link"]):
            # Sem data é o que saiu da pasta; com data antiga, o que alguém marcou como lido. A Microsoft manda os dois sem ninguém pedir.
            new = [one for one in page["value"] if (one.get("receivedDateTime") or "") > ctx.cursor["after"]]
            for one in sorted(new, key=lambda one: one["receivedDateTime"]):
                yield {}, *_mail(ctx, rules, one)
            seen = ctx.cursor["seen"] + len(page["value"])
            if seen > ENOUGH:
                return False
            yield {"link": page.get("@odata.nextLink") or page["@odata.deltaLink"], "seen": seen}, None, None
    except HTTPError as error:
        if error.status != 410 and b"syncstatenotfound" not in error.body.lower():
            raise
        return False
    return True


def _by_date(ctx, rules, folder):
    """O que está na pasta desde `since`, do mais velho ao mais novo: a posição é a data de cada um.

    A Microsoft conta as páginas por posição: quando um e-mail sai da pasta no meio da leitura, os outros andam, e um deles cairia entre
    duas páginas. Por isso a próxima é pedida pela data do último. O `nextLink` é para um segundo com mais e-mails do que cabe numa página.
    """
    place, asked = f"{URL}/mailFolders/{folder}/messages", {"$orderby": "receivedDateTime", "$select": HEAD, "$top": 200}
    done, new, page = set(), True, {"@odata.nextLink": None}
    while "@odata.nextLink" in page:
        since = f"receivedDateTime ge {_time(ctx.cursor['since'])}"
        page = _ask(ctx, place, **{"$filter": since}, **asked) if new else _ask(ctx, page["@odata.nextLink"])
        new = [one for one in page["value"] if one["id"] not in done]
        for one in new:
            done.add(one["id"])
            yield {"since": int(dt.datetime.fromisoformat(one["receivedDateTime"]).timestamp())}, *_mail(ctx, rules, one)
    yield {"since": None, "at": int(ctx.now)}, None, None


# Um e-mail -----------------------------------------------------------------------------------------------------------------------
def _mail(ctx, rules, one):
    """`(id, ler)`, com o id vazio quando o e-mail não passa no filtro: a lista já traz o remetente e o assunto."""
    sender = (one.get("from") or {}).get("emailAddress") or {}
    mail = racky_mail.mail(one["id"], sender.get("name"), sender.get("address") or "", one.get("subject"), one["receivedDateTime"])
    return rules.head(mail) and one["id"], functools.partial(_read, ctx, mail)


def _read(ctx, mail):
    url = f"{URL}/messages/{_part(mail['message_id'])}"
    try:
        body = _ask(ctx, url, **{"$select": "body"}).get("body") or {}
        pages = list(_pages(ctx, f"{url}/attachments", **{"$select": "id,name,contentType,size,isInline"}))
    except HTTPError as error:
        if error.status == 404:
            return None  # apagado depois de entrar na lista
        raise
    text = [body.get("content") or ""]
    mail["text"] = racky_mail.written(text, []) if body.get("contentType") == "text" else racky_mail.written([], text)
    return mail, [_file(ctx, url, one) for page in pages for one in page["value"] if not _decoration(one)]


def _decoration(one):
    """Imagem solta no texto: o logo, a assinatura."""
    return one.get("isInline") and (one.get("contentType") or "").startswith("image/")


def _file(ctx, url, one):
    type, name, size = one.get("@odata.type") or "", one.get("name"), one.get("size") or 0
    if type.endswith("referenceAttachment"):
        return name or "file", None, "is a link to a file in the cloud, not a file."
    name = racky_mail.forwarded(name) if type.endswith("itemAttachment") else racky_mail.named(name, one.get("contentType"))
    return name, size, lambda: ctx.http.get(f"{url}/attachments/{_part(one['id'])}/$value", headers=SAME_ID).body


# Pedidos -------------------------------------------------------------------------------------------------------------------------
def _folder(ctx):
    """O id da pasta: `Suppliers`, na raiz ou dentro da Inbox, ou o caminho inteiro, como `Inbox/Suppliers/2026`."""
    id = ""
    for name in str(ctx.config.get("folder") or "inbox").strip("/ ").split("/"):
        name, known = name.strip(), name.replace(" ", "").lower()
        if not id and known in KNOWN:
            id = known
            continue
        here = _folders(ctx, f"/{id}/childFolders") if id else _folders(ctx, "/inbox/childFolders") | _folders(ctx, "")
        id = next((one for shown, one in here.items() if shown.casefold() == name.casefold()), None)
        if not id:
            ctx.stop(f'There is no folder "{name[:60]}" in this mailbox. It has: {", ".join(list(here)[:40]) or "none"}.')
    return id


def _folders(ctx, inside):
    pages = _pages(ctx, f"{URL}/mailFolders{inside}", **{"$select": "id,displayName", "$top": 100})
    return {one["displayName"]: _part(one["id"]) for page in pages for one in page["value"]}


def _pages(ctx, url, **params):
    while url:
        page = _ask(ctx, url, **params)
        yield page
        url, params = page.get("@odata.nextLink"), {}


def _ask(ctx, url, **params):
    try:
        return ctx.http.get(url, params=params, headers=SAME_ID).json()
    except HTTPError as error:
        if error.status == 403:
            ctx.sign_in("Microsoft did not let Racky read this mailbox. A company account may need its administrator to approve it first.")
        raise


def _part(id):
    return urllib.parse.quote(id, safe="")


def _time(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
