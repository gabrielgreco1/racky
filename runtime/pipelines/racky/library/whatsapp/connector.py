"""WhatsApp: as mensagens que chegam e o caminho das que saem.

Tudo vem no campo `messages` do webhook da Meta, até mil novidades num aviso só. Não há o que perguntar: ela não entrega as antigas.
O tipo do evento é o da mensagem (`text`, `image`) ou o passo da que saiu (`sent`, `read`).
"""

import urllib.parse

from racky.http import HTTPError

API = "https://graph.facebook.com/v27.0"
EXPIRED = (0, 190)              # códigos de erro da Meta: o token não vale mais
BUSY = (2, 4, 17, 341, 80007)   # fora do ar, ou pedidos demais
SET_UP = ('In your app at Meta, open Use cases, Customize, Configuration. Set the callback URL to the address of this source, '
          'type your verify token and turn on "messages".')


def rows(ctx, event):
    """Na lista dos passos vem também o pagamento feito dentro da conversa, que não diz nada da mensagem."""
    values = [change["value"] for entry in event.body["entry"] for change in entry.get("changes") or () if change["field"] == "messages"]
    for error in [error for value in values for error in value.get("errors") or ()]:
        ctx.log(f"WhatsApp: {error.get('error_data', {}).get('details') or error['title']}", "warn")
    made = {
        "messages": [_message(one, value) for value in values for one in value.get("messages") or ()],
        "statuses": [_status(one, value) for value in values for one in value.get("statuses") or () if one.get("type") != "payment"],
    }
    return {table: made[table] for table in made if table in ctx.tables}  # as duas chegam no mesmo aviso, e a Meta não deixa pedir uma só


def _message(message, value):
    """Editar e apagar chegam como mensagens novas, que apontam para a original: é a linha dela que muda."""
    if message["type"] == "revoke":
        return {"id": message["revoke"]["original_message_id"], "_deleted": True}
    if message["type"] == "edit":
        new = {**message["edit"]["message"], "context": {}}
        return {**new, "id": message["edit"]["original_message_id"], "inside": _inside(new), "edited_at": message["timestamp"]}
    return {**message, "inside": _inside(message), **_around(value, message.get("from_user_id"), message.get("from"))}


def _inside(message):
    """O que a pessoa escreveu ou mandou vem num campo com o nome do tipo da mensagem."""
    inside = message.get(message["type"])
    return inside.get(inside["type"]) if message["type"] == "interactive" else inside


def _status(status, value):
    """Cada passo numa coluna, com a sua hora: eles chegam fora de ordem, e assim um não desfaz o outro."""
    who = status.get("recipient_participant_user_id") or status.get("recipient_participant_id")
    row = {**status, "status_id": status["id"], f"{status['status']}_at": status["timestamp"],
           **_around(value, who, status.get("recipient_user_id"), status.get("recipient_id"))}
    if status.get("recipient_type") == "group":  # a mensagem é uma só, e cada pessoa do grupo tem os seus passos
        row["group_id"] = row.pop("recipient_id")
        row["status_id"] = f"{status['id']}:{who}" if who else status["id"]
    return row


def _around(value, *ids):
    """O contato com quem foi a conversa e o número da empresa, que vêm fora da mensagem."""
    contacts = value.get("contacts") or [{}]
    known = {id: one for one in contacts for id in (one.get("wa_id"), one.get("user_id")) if id}
    alone = contacts[0] if len(contacts) == 1 else {}
    return {"metadata": value["metadata"], "contact": next((known[id] for id in ids if id in known), alone)}


def register(ctx, address):
    """O endereço do app só se põe à mão, na tela da Meta. Aqui se confere que é o nosso, e a conta passa a mandar as mensagens para o app.
    Um app entrega num lugar só: se for outro, trocar tiraria as mensagens de quem está lá."""
    found = _ask(ctx, "GET", ctx.values["phone_number_id"], params={"fields": "webhook_configuration"}).get("webhook_configuration") or {}
    others = [urllib.parse.urlsplit(one).hostname for one in found.values() if one and one != address]
    if others:
        ctx.stop(f"{SET_UP} It sends to {others[0]} now: if another system needs that, make a new app for Racky.")
    if not found.get("application"):
        ctx.stop(SET_UP)
    _ask(ctx, "POST", f"{_account(ctx)}/subscribed_apps")
    return {"id": _account(ctx)}


def unregister(ctx, registered):
    """A conta que não existe mais, ou que o token não alcança mais, vem como um 400 de código 100."""
    _ask(ctx, "DELETE", f"{registered['id']}/subscribed_apps", ok=(200, 404), gone=100)


def test(ctx):
    return {"account": _ask(ctx, "GET", _account(ctx), params={"fields": "name"})["name"]}


# Peças ---------------------------------------------------------------------------------------------------------------------------


def _account(ctx):
    id = str(ctx.values.get("account_id") or "").strip()
    if not id.isdecimal():
        ctx.stop(f'The WhatsApp Business Account ID has only numbers, not "{id[:40]}".')
    return id


def _ask(ctx, method, path, gone=None, **more):
    """A Meta pede para olhar o código do erro, e não o status: o 400 dela também é login vencido ou pedidos demais."""
    try:
        return ctx.http.request(method, f"{API}/{path}", **more).json()
    except HTTPError as error:
        said = (error.json() or {}).get("error") or {}
        if gone and said.get("code") == gone:
            return {}
        if said.get("code") in EXPIRED:
            ctx.sign_in("Meta no longer accepts the token. Make a new one.")
        if said.get("code") in BUSY:
            ctx.retry("Meta is busy.", after=60)
        if error.status in (400, 403, 404, 422):
            ctx.stop(f"Meta refused: {said.get('message') or error}")
        raise
