"""Uma linha por pedido: o que a loja diz, quanto ele custa hoje no fornecedor e onde está a entrega."""

DELIVERY = {
    "Aguardando coleta": "waiting",
    "Em trânsito": "in transit",
    "Saiu para entrega": "out for delivery",
    "Entregue": "delivered",
    "Atrasado": "late",
}


def one_table(rows, ctx):
    """Chegou um pedido ou uma entrega: refaz aquele pedido. Chegou uma tabela de preços: refaz todos, porque ela vale também para os antigos."""
    orders = {order["order_id"]: order for order in ctx.rows("shop")}
    costs = {price["code"]: price["cost"] for price in ctx.rows("prices")}
    shipments = {shipment["order_id"]: shipment for shipment in ctx.rows("carrier")}
    changed = orders if rows[0]["_source"] == "prices" else dict.fromkeys(row["order_id"] for row in rows)
    return [_ready(orders[id], costs, shipments.get(id, {}), ctx) for id in changed if id in orders]


def _ready(order, costs, shipment, ctx):
    """Parte do pedido guardado, com as marcas dele: a linha continua sendo da loja, e sai da tabela quando ela o apaga."""
    items = order.pop("items")
    unknown = [item["sku"] for item in items if item["sku"] not in costs]
    if unknown:
        ctx.log(f"Order {order['order_id']} has no cost: {', '.join(unknown)} is not in the last price list.", "warn")
    return {
        **order,
        "cost": None if unknown else sum(costs[item["sku"]] * item["quantity"] for item in items),
        "tracking_code": shipment.get("tracking_code"),
        "delivery": DELIVERY.get(shipment.get("delivery"), shipment.get("delivery")),
        "posted_on": shipment.get("posted_on"),
        "promised_on": shipment.get("promised_on"),
        "delivered_on": shipment.get("delivered_on"),
    }
