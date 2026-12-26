"""Shopify: pedidos, clientes e reembolsos. A API REST é antiga e app novo só usa GraphQL: é por ele que se pergunta.

A pergunta pede cada campo já com o nome que ele tem no webhook (`updated_at: updatedAt`): assim `gives` é um só para os dois caminhos.
Reembolso não tem lista própria: na pergunta ele vem dentro do pedido, e o webhook dele chega sem o total, que é buscado à parte.
"""

import datetime as dt
import time

from racky import clean
from racky.http import HTTPError

VERSION = "2026-10"
PAGE = 100       # o Shopify aceita 250, mas página grande às vezes estoura o tempo dele
LIST = 24_000    # linhas lidas da mesma lista antes de começar outra: o Shopify não mostra nenhuma depois da 25.000
OVERLAP = 900    # segundos que a busca do Shopify pode levar para mostrar o que mudou: o que é mais novo que isso é relido na próxima vez
LAG = 3600       # segundos: um reembolso mais velho que isso, que o Shopify ainda não mostra, não vai aparecer
WAIT = 2         # segundos: cada pergunta gasta pontos de um balde, que na loja mais simples enche 100 por segundo
TOPICS = ("orders/create", "orders/updated", "orders/delete", "customers/create", "customers/update", "customers/delete", "refunds/create")
SHIPPED = {"FULFILLED": "fulfilled", "PARTIALLY_FULFILLED": "partial", "RESTOCKED": "restocked"}  # os nomes do webhook; o resto vem vazio

MONEY = "fragment money on MoneyBag { shop_money: shopMoney { amount currency_code: currencyCode } }"
REFUND = """
fragment refund on Refund {
  id: legacyResourceId
  order { id: legacyResourceId }
  total_refunded_set: totalRefundedSet { ...money }
  note
  processed_at: processedAt
}
""" + MONEY
LINE = "fragment line on LineItem { sku title quantity price_set: originalUnitPriceSet { ...money } }" + MONEY
ORDERS = """
query ($first: Int!, $after: String, $changed: String) {
  page: orders(first: $first, after: $after, query: $changed, sortKey: UPDATED_AT) {
    nodes {
      id: legacyResourceId
      name
      customer { id: legacyResourceId }
      email
      phone
      financial_status: displayFinancialStatus
      fulfillment_status: displayFulfillmentStatus
      total_price_set: totalPriceSet { ...money }
      current_total_price_set: currentTotalPriceSet { ...money }
      subtotal_price_set: subtotalPriceSet { ...money }
      total_shipping_price_set: totalShippingPriceSet { ...money }
      total_tax_set: totalTaxSet { ...money }
      total_discounts_set: totalDiscountsSet { ...money }
      currency: currencyCode
      shipping_address: shippingAddress { country_code: countryCodeV2 }
      source_name: sourceName
      tags
      test
      processed_at: processedAt
      cancelled_at: cancelledAt
      updated_at: updatedAt
      line_items: lineItems(first: 50) { nodes { ...line } pageInfo { hasNextPage endCursor } }
      fulfillments { status tracking: trackingInfo { number } }
    }
    pageInfo { hasNextPage endCursor }
  }
}
""" + LINE
REFUNDS = """
query ($first: Int!, $after: String, $changed: String) {
  page: orders(first: $first, after: $after, query: $changed, sortKey: UPDATED_AT) {
    nodes { updated_at: updatedAt refunds { ...refund } }
    pageInfo { hasNextPage endCursor }
  }
}
""" + REFUND
CUSTOMERS = """
query ($first: Int!, $after: String, $changed: String) {
  page: customers(first: $first, after: $after, query: $changed, sortKey: UPDATED_AT) {
    nodes {
      id: legacyResourceId
      first_name: firstName
      last_name: lastName
      defaultEmailAddress { emailAddress }
      defaultPhoneNumber { phoneNumber }
      default_address: defaultAddress { city country_code: countryCodeV2 }
      created_at: createdAt
      updated_at: updatedAt
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""
QUERIES = {"orders": ORDERS, "customers": CUSTOMERS, "refunds": REFUNDS}
MORE_LINES = """
query ($id: ID!, $after: String) {
  order(id: $id) { line_items: lineItems(first: 250, after: $after) { nodes { ...line } pageInfo { hasNextPage endCursor } } }
}
""" + LINE
ONE_REFUND = "query ($id: ID!) { refund(id: $id) { ...refund } }" + REFUND
SHOP = "query { shop { name } }"
HOOKS = "query ($address: String!) { webhookSubscriptions(first: 250, uri: $address) { nodes { id topic } } }"
HOOK = """
mutation ($topic: WebhookSubscriptionTopic!, $address: String!) {
  done: webhookSubscriptionCreate(topic: $topic, webhookSubscription: {uri: $address}) {
    webhookSubscription { id }
    userErrors { message }
  }
}
"""
UNHOOK = "mutation ($id: ID!) { done: webhookSubscriptionDelete(id: $id) { userErrors { message } } }"


def fetch(ctx):
    ctx.cursor = dict(ctx.cursor or {})
    for table, query in QUERIES.items():
        if table in ctx.tables:
            yield from _changed(ctx, table, query)


def _changed(ctx, table, query):
    """Do que mudou há mais tempo ao mais recente. O cursor é a data mais antiga da última página lida, e não a mais nova: a busca às vezes
    mostra no lugar antigo uma linha que já tem a data nova, e partir dela pularia as outras."""
    settled, since = _iso(ctx.now - OVERLAP), ctx.cursor.get(table) or _since(ctx)
    start, after, read, more = since, None, 0, True
    while more and not ctx.hurry():
        page = _ask(ctx, query, first=max(1, PAGE // ctx.attempt), after=after,  # falhou da outra vez? pede uma página menor
                    changed=f"updated_at:>='{start}'" if start else None)["page"]
        found, more, after = page["nodes"], page["pageInfo"]["hasNextPage"], page["pageInfo"]["endCursor"]
        since = min((one["updated_at"] for one in found if one["updated_at"] < settled), default=since)
        read += len(found)
        if read >= LIST and since > start:
            start, after, read = since, None, 0
        ctx.cursor = {**ctx.cursor, table: since}
        if table == "orders":
            found = [_as_webhook(ctx, order) for order in found]
        elif table == "refunds":
            found = [refund for order in found for refund in order["refunds"]]
        yield {table: found}


def _as_webhook(ctx, order):
    """Os mesmos valores que o webhook manda."""
    lines, packages = order.pop("line_items"), order.pop("fulfillments")
    items = lines["nodes"]
    while lines["pageInfo"]["hasNextPage"]:  # pedido com mais de 50 itens diferentes
        lines = _ask(ctx, MORE_LINES, id=f"gid://shopify/Order/{order['id']}", after=lines["pageInfo"]["endCursor"])["order"]["line_items"]
        items = items + lines["nodes"]
    return {
        **order,
        "financial_status": (order["financial_status"] or "").lower() or None,
        "fulfillment_status": SHIPPED.get(order["fulfillment_status"]),
        "tags": ", ".join(order["tags"]),
        **_contents(items, [(sent["status"], [one["number"] for one in sent["tracking"]]) for sent in packages]),
    }


def _contents(lines, sent):
    """O que foi comprado e por onde segue. O código de um envio cancelado não acompanha nada."""
    return {
        "items": [{"sku": line["sku"] or None, "title": line["title"], "quantity": line["quantity"],
                   "price": clean.money(line["price_set"]["shop_money"]["amount"], decimal=".")} for line in lines],
        "tracking_numbers": list(dict.fromkeys(number for status, numbers in sent if (status or "").lower() != "cancelled"
                                               for number in numbers if number)),
    }


def rows(ctx, event):
    table, _, what = event.type.partition("/")
    if table not in ctx.tables:
        return {}
    if what == "delete":
        return {table: [{**event.body, "_deleted": True}]}
    if table == "refunds":
        refund = _ask(ctx, ONE_REFUND, id=event.body["admin_graphql_api_id"])["refund"]
        if not refund and clean.time(event.body["created_at"]).timestamp() > ctx.now - LAG:
            ctx.retry("Shopify does not show this refund yet.")
        return {table: [refund or {**event.body, "order": {"id": event.body["order_id"]}}]}  # apagaram o pedido: só fica faltando o total
    if table == "orders":
        contents = _contents(event.body["line_items"], [(sent["status"], sent["tracking_numbers"]) for sent in event.body["fulfillments"]])
        return {table: [{**event.body, **contents}]}
    return {table: [event.body]}


def register(ctx, address):
    """Um webhook por assunto das tabelas pedidas: cria os que faltam e tira os que sobraram. A prova deles é o segredo do app, que a conexão
    já tem."""
    have = {hook["topic"]: hook["id"] for hook in _ask(ctx, HOOKS, address=address)["webhookSubscriptions"]["nodes"]}
    want = {name.upper().replace("/", "_") for name in TOPICS if name.partition("/")[0] in ctx.tables}
    for topic in sorted(want - set(have)):
        have[topic] = _done(ctx, _ask(ctx, HOOK, topic=topic, address=address))["webhookSubscription"]["id"]
    unregister(ctx, {"id": [id for topic, id in have.items() if topic not in want]})
    return {"id": [id for topic, id in have.items() if topic in want]}


def unregister(ctx, registered):
    for id in registered["id"]:
        _done(ctx, _ask(ctx, UNHOOK, id=id), fine="does not exist")


def test(ctx):
    return {"account": _ask(ctx, SHOP)["shop"]["name"]}


# Peças ---------------------------------------------------------------------------------------------------------------------------


def _ask(ctx, query, **variables):
    """O GraphQL recusa com um 200 e o motivo em `errors`."""
    address = f"https://{ctx.values['shop']}.myshopify.com/admin/api/{VERSION}/graphql.json"
    while True:
        try:
            answer = ctx.http.post(address, json={"query": query, "variables": variables}, repeat="mutation" not in query).json()
        except HTTPError as error:
            if error.status == 540:  # "temporarily disabled, and will be back online shortly"
                ctx.retry("Shopify is too busy to answer.")
            if error.status not in (402, 403, 404, 423):  # loja sem pagar, barrada, que não existe ou travada
                raise
            answer = error.json() or {"errors": str(error)}
        errors = answer.get("errors")
        if not errors:
            return answer["data"]
        first = errors[0] if isinstance(errors, list) else {"message": errors}
        code = (first.get("extensions") or {}).get("code")
        if code == "THROTTLED" and not ctx.hurry():
            time.sleep(WAIT)
        elif code in ("THROTTLED", "INTERNAL_SERVER_ERROR", "TIMEOUT"):
            ctx.retry("Shopify is too busy to answer.")
        else:
            _refused(ctx, first["message"])


def _refused(ctx, said):
    how = " Open your app in dev.shopify.com, Settings, Access requests, and ask for customer data." if "not approved" in said else ""
    ctx.stop(f"Shopify refused: {said}{how}")


def _done(ctx, answer, fine=None):
    """Mutação que não deu certo também é um 200, com o motivo em `userErrors`."""
    for error in answer["done"]["userErrors"]:
        if not fine or fine not in error["message"]:
            _refused(ctx, error["message"])
    return answer["done"]


def _since(ctx):
    since = ctx.since()
    return _iso(since.timestamp()) if since else ""


def _iso(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
