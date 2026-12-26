"""Stripe: cobranças, clientes, faturas, reembolsos e assinaturas.

O webhook e a pergunta trazem a mesma coisa: eventos, cada um com o objeto inteiro, como ele ficou. Por isso a pergunta lê cada lista uma
vez só e depois segue a de eventos, em vez de reler tudo atrás do que mudou. A Stripe guarda 30 dias deles: parado há mais tempo, recomeça.
"""

import re
from decimal import Decimal

from racky import clean
from racky.http import HTTPError

API = "https://api.stripe.com/v1"
VERSION = "2026-12-16.endive"
PAGE = 100       # o máximo da Stripe
OVERLAP = 300    # segundos: um evento pode entrar na lista pouco depois da hora dele, então os últimos são relidos na próxima vez
DATED = ("charges", "invoices", "refunds")  # as que "start_from" corta: cliente e assinatura antigos ainda valem, e vêm todos
EVENTS = {
    "charges": ("charge.succeeded", "charge.failed", "charge.pending", "charge.captured", "charge.expired", "charge.updated",
                "charge.refunded", "charge.dispute.created"),
    "refunds": ("refund.created", "refund.updated", "refund.failed"),
    "customers": ("customer.created", "customer.updated", "customer.deleted"),
    "subscriptions": ("customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"),
    "invoices": ("invoice.created", "invoice.finalized", "invoice.updated", "invoice.paid", "invoice.voided",
                 "invoice.marked_uncollectible", "invoice.deleted"),
}
GONE = ("customer.deleted", "invoice.deleted")  # a assinatura "deleted" só acabou: continua na Stripe, e na tabela
MONEY = ("amount", "amount_refunded", "total", "total_excluding_tax", "amount_paid", "amount_remaining")
# Moedas que não têm duas casas. A coroa islandesa e o xelim de Uganda não têm centavos, mas a Stripe manda como se tivessem.
PLACES = {
    **dict.fromkeys("bif clp djf gnf jpy kmf krw mga pyg rwf vnd vuv xaf xof xpf".split(), 0),
    **dict.fromkeys("bhd jod kwd omr tnd".split(), 3),
}


class Lost(Exception):
    """O lugar onde a leitura parou não existe mais: um evento de mais de 30 dias, ou um item apagado."""


def fetch(ctx):
    try:
        yield from _read(ctx)
    except Lost:
        ctx.cursor = None
        yield from _read(ctx)


def _read(ctx):
    """A lista de cada tabela, uma vez, e depois os eventos. A marca neles vem antes das listas: o que mudar durante a leitura chega por
    eles. Tabela que a pessoa escolheu depois ainda não está em `read`, e a que ela tirou e pôs de volta recomeça."""
    place = ctx.cursor or {"event": _newest(ctx), "read": []}
    place = {**place, "read": [table for table in place["read"] if table in ctx.tables]}
    while (left := [table for table in EVENTS if table in ctx.tables and table not in place["read"]]) and not ctx.hurry():
        table = left[0]
        page = _get(ctx, table, limit=PAGE, starting_after=place.get("after", {}).get(table), **_only(ctx, table))
        if page["has_more"]:
            place = {**place, "after": {table: page["data"][-1]["id"]}}
        else:
            place = {"event": place["event"], "read": [*place["read"], table]}
        ctx.cursor = place
        yield {table: [_in_money(one) for one in page["data"]]}
    event, more = place["event"], True
    while more and not ctx.hurry():
        page = _get(ctx, "events", limit=PAGE, ending_before=event)  # os 100 que vieram logo depois deste, o mais novo primeiro
        found, more = page["data"], page["has_more"]
        if more and not event:  # sem marca, a lista começa pelos mais novos: não dá para saber o que ficou para trás
            raise Lost
        if not found:
            return
        event = found[0]["id"]
        rows = _tables(ctx, [*reversed(found), *_unnamed_refunds(ctx, found)])
        place = {**place, "event": next((one["id"] for one in found if one["created"] < ctx.now - OVERLAP), place["event"])}
        ctx.cursor = place
        yield rows


def _newest(ctx):
    return next((event["id"] for event in _get(ctx, "events", limit=1)["data"]), None)


def _only(ctx, table):
    if table == "subscriptions":
        return {"status": "all"}  # sem isto as canceladas não vêm
    since = ctx.since() if table in DATED else None
    return {"created[gte]": int(since.timestamp())} if since else {}


def _unnamed_refunds(ctx, events):
    """A lista traz os eventos na versão da API que a conta usa. Antes de 2024-10-28 o reembolso só aparecia no evento da cobrança, que não
    diz qual foi: é preciso perguntar."""
    for event in events if "refunds" in ctx.tables else ():
        if event["type"] == "charge.refunded" and (event["api_version"] or "") < "2024-10-28":
            for one in _get(ctx, "refunds", limit=PAGE, charge=event["data"]["object"]["id"])["data"]:
                yield {"type": "refund.created", "data": {"object": one}}


def rows(ctx, event):
    return _tables(ctx, [event.body])


def _tables(ctx, events):
    """O objeto de cada evento, na tabela dele. O que mudou três vezes sai uma vez só, como ficou."""
    tables = {}
    for event in events:
        one = event["data"]["object"]
        table = one["object"] + "s"
        if table == "disputes":  # na cobrança só isto muda, e a Stripe não manda a cobrança junto
            table, row = "charges", {"id": one["charge"], "disputed": True}
        elif table not in EVENTS or "id" not in one:  # o aviso da fatura que ainda vai nascer vem sem id
            continue
        else:
            row = {"id": one["id"], "_deleted": True} if event["type"] in GONE else _in_money(one)
        known = tables.setdefault(table, {})
        known[row["id"]] = {**known.get(row["id"], {}), **row}
    return {table: list(known.values()) for table, known in tables.items() if table in ctx.tables}


def _in_money(one):
    """A Stripe conta na menor unidade da moeda: 9990 são 99,90 reais, mas são 9990 ienes."""
    if one["object"] == "subscription":
        one = {**one, "amount": _per_period(one["items"])}
    places = PLACES.get(one.get("currency"), 2)
    return {**one, **{name: Decimal(one[name]).scaleb(-places) for name in MONEY if one.get(name) is not None}}


def _per_period(items):
    """A soma dos preços. Nada quando um deles depende do uso, quando cobram em ritmos diferentes ou quando são tantos que só vieram os
    primeiros: a conta não seria verdade."""
    total, rhythms = Decimal(0), set()
    for item in items["data"]:
        price = item.get("price") or {}
        each = price.get("recurring") or {}
        if each.get("usage_type") != "licensed" or price.get("unit_amount_decimal") is None or price.get("transform_quantity"):
            return None
        total += Decimal(price["unit_amount_decimal"]) * item["quantity"]
        rhythms.add((each["interval"], each["interval_count"]))
    return total if len(rhythms) == 1 and not items.get("has_more") else None


def register(ctx, address):
    """O segredo só aparece quando o webhook nasce: registrar de novo cria outro e apaga o antigo."""
    old = [hook["id"] for hook in _get(ctx, "webhook_endpoints", limit=PAGE)["data"] if hook["url"] == address]
    events = [name for table, names in EVENTS.items() if table in ctx.tables for name in names]
    asked = {"url": address, "enabled_events[]": events, "api_version": VERSION, "description": "Racky"}
    new = _ask(ctx, "POST", "webhook_endpoints", form=asked).json()
    for id in old:
        unregister(ctx, {"id": id})
    return {"id": new["id"], "secret": new["secret"]}


def unregister(ctx, registered):
    _ask(ctx, "DELETE", f"webhook_endpoints/{registered['id']}", ok=(200, 404))


def test(ctx):
    """Uma chave restrita quase nunca pode ler o nome da conta, mas a recusa também diz de qual conta ela é."""
    said = _ask(ctx, "GET", "account", ok=(200, 403)).json()
    if "error" in said:
        return {"account": next(iter(re.findall(r"acct_\w+", said["error"]["message"])), "Stripe")}
    return {"account": clean.pick(said, "settings.dashboard.display_name | business_profile.name | email | id")}


# Peças ---------------------------------------------------------------------------------------------------------------------------


def _get(ctx, path, **params):
    return _ask(ctx, "GET", path, params=params).json()


def _ask(ctx, method, path, **more):
    """A recusa da Stripe diz qual permissão falta na chave: é o que a pessoa precisa ler."""
    try:
        return ctx.http.request(method, f"{API}/{path}", headers={"Stripe-Version": VERSION}, **more)
    except HTTPError as error:
        said = (error.json() or {}).get("error") or {}
        if said.get("code") == "resource_missing":
            raise Lost from None
        if error.status in (400, 403, 404):
            ctx.stop(f"Stripe refused: {said.get('message') or error}")
        raise
