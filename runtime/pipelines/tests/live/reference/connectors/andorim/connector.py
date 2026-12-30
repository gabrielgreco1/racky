"""As entregas da transportadora. Não há API nem documentação: este é o pedido que a própria página "Meus envios" faz."""

import time

LIST = "http://portal.andorim.localhost:47101/portal/api/envios"
PAUSE = 1  # segundos entre uma página e outra: é o que o robots.txt do portal pede


def test(ctx):
    _page(ctx, 1)
    return {"account": "Andorim Cargas"}


def fetch(ctx):
    """As mais novas vêm primeiro. A posição são as que ainda não tinham chegado: a visita acaba quando reviu todas elas e só vê entregues."""
    first, waiting, still, number = ctx.cursor is None, set(ctx.cursor or ()), [], 1
    while True:
        page = _page(ctx, number)
        moving = [one["codigo"] for one in page["envios"] if not one["entrega"]]
        still += moving
        waiting -= {one["codigo"] for one in page["envios"]}
        last = number >= page["paginas"] or not (first or waiting or moving)
        if last:
            ctx.cursor = still
        yield {"shipments": [{**one, "order_id": one["pedido"].removeprefix("NW-").lstrip("0")} for one in page["envios"]]}
        if last:
            return
        number += 1
        time.sleep(PAUSE)


def _page(ctx, number):
    return ctx.http.get(LIST, params={"pagina": number, "por_pagina": 100}, headers={"X-Requested-With": "XMLHttpRequest"}).json()
