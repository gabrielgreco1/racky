"""Os pedidos da loja, da mudança mais antiga à mais nova."""

API = "http://northwindbikes.localhost:47100/v1"


def test(ctx):
    return {"account": ctx.http.get(f"{API}/shop").json()["name"]}


def fetch(ctx):
    """A posição é a hora da última mudança vista. A loja repete o que mudou naquele segundo, e o Racky descarta o que já conhece."""
    ask = {"updated_at_min": ctx.cursor, "include_deleted": "true", "limit": 100}
    while ask:
        page = ctx.http.get(f"{API}/orders", params=ask).json()
        orders = page["data"]
        ctx.cursor = orders[-1]["updated_at"] if orders else ctx.cursor
        ask = {"cursor": page["next_cursor"], "limit": 100} if page["has_more"] else None
        yield {"orders": [{**order, "_deleted": order["status"] == "deleted"} for order in orders]}
