"""A loja: a API de pedidos e clientes, os avisos (webhooks) e a documentação que uma pessoa lê em `/docs`.

Tudo que ela faz está escrito na documentação, e só o que a documentação de um produto de verdade diria. Quem constrói o pipeline lê o que
leria de um app real: nada aqui conta que é um teste.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, TypeVar

from tests.live.world import docs
from tests.live.world.business import FIRST, STEPS, ZONE, Business, Customer, Order
from tests.live.world.courier import Courier, Hook
from tests.live.world.letters import comma
from tests.live.world.signin import NAME, SignIn, message, reachable
from tests.live.world.site import Answer, Ask, Bucket, Raw, asset, instant, page, route

T = TypeVar("T", Order, Customer)
Asked = dict[str, str]
EVENTS = (*(f"order.{step}" for step in STEPS), "order.updated")
STATUSES = ("pending", "paid", "shipped", "refunded")


class Shop(SignIn):
    name, host = "shop", "northwindbikes.localhost"
    burst, per_second = 10, 4

    def __init__(self, business: Business, port: int = 0):
        super().__init__(port)
        self.business, self.courier = business, Courier()
        self.hooks: dict[str, Hook] = {}
        self._buckets: dict[str, Bucket] = {}
        self._key = secrets.token_bytes(16)

    def up(self) -> None:
        super().up()
        self.courier.up()

    def down(self) -> None:
        self.courier.down()
        super().down()

    # Avisos ------------------------------------------------------------------------------------------------------------------------
    def event(self, order: Order, step: str) -> dict[str, Any]:
        """O aviso de um passo, com o pedido como ele está agora: feito passo a passo, cada aviso leva a foto da sua hora."""
        name = hashlib.sha256(f"{self.business.seed}/{order.id}/{step}/{order.updated}".encode()).hexdigest()[:20]
        return {"id": f"evt_{name}", "type": f"order.{step}", "created_at": iso(order.updated), "data": self.order(order)}

    def history(self, order: Order) -> list[dict[str, Any]]:
        """Os avisos que este pedido já deu, do primeiro ao último, cada um com o pedido como era."""
        steps = sorted(order.done.items(), key=lambda one: one[1])  # por hora: "updated" pode ter vindo de novo depois de "shipped"
        return [self.event(replace(order, done=dict(steps[:place + 1])), step) for place, (step, _) in enumerate(steps)]

    def publish(self, event: dict[str, Any]) -> None:
        for hook in list(self.hooks.values()):
            if event["type"] in hook.events:
                self.courier.send(hook, event)

    # Como a loja escreve cada coisa ------------------------------------------------------------------------------------------------
    def order(self, order: Order) -> dict[str, Any]:
        if order.status == "deleted":
            return {"id": order.id, "status": "deleted", "deleted_at": iso(order.at("deleted")), "updated_at": iso(order.updated)}
        one = order.customer
        return {
            "id": order.id, "status": order.status, "channel": "web" if one else "store",
            "created_at": iso(order.at("created")), "updated_at": iso(order.updated), "paid_at": iso(order.at("paid")),
            "shipped_at": iso(order.at("shipped")), "refunded_at": iso(order.at("refunded")), "currency": "BRL",
            "subtotal": brl(order.subtotal), "discount": brl(order.discount), "shipping": brl(order.shipping),
            "total": "a combinar" if order.broken else brl(order.total), "total_cents": None if order.broken else order.total,
            "payment_method": order.payment,
            "customer": one and {"id": one.id, "name": one.name, "email": order.email, "phone": one.phone},
            "shipping_address": one and {"city": one.city, "state": one.state, "postal_code": one.postal_code, "country": "BR"},
            "line_items": [{"sku": product.sku, "title": product.title, "quantity": many, "unit_price": brl(product.price),
                            "unit_price_cents": product.price} for product, many in order.items]}

    def customer(self, customer: Customer, orders: list[Order]) -> dict[str, Any]:
        return {"id": customer.id, "name": customer.name, "email": customer.email, "phone": customer.phone, "city": customer.city,
                "state": customer.state, "orders_count": sum(order.status != "deleted" for order in orders),
                "created_at": iso(customer.since), "updated_at": iso(_changed(customer, orders))}

    # A porta da API ------------------------------------------------------------------------------------------------------------------
    def answer(self, ask: Ask) -> Answer:
        if not ask.path.startswith("/v1/"):
            return super().answer(ask)
        try:
            self._enter(ask)
            answer = super().answer(ask)
        except Answer as refused:
            answer = refused
        if ask.who:
            bucket = self._buckets[ask.who.app.id]
            answer.headers |= {"x-ratelimit-limit": str(bucket.size), "x-ratelimit-remaining": str(int(bucket.left))}
        answer.headers["x-request-id"] = f"req_{secrets.token_hex(8)}"
        return answer

    def missing(self, ask: Ask, allowed: list[str]) -> Answer:
        if not ask.path.startswith("/v1/"):
            return message(405 if allowed else 404, "Page not found", "Check the address, or start from the home page.")
        if allowed:
            return _error(405, "method_not_allowed", f"This address answers {' and '.join(allowed)}.")
        return _error(404, "not_found", "There is nothing at this address.")

    def _enter(self, ask: Ask) -> None:
        kind, _, token = ask.headers.get("authorization", "").partition(" ")
        if kind.lower() != "bearer" or not token:
            raise _error(401, "missing_token", "Send the access token in a header: Authorization: Bearer ACCESS_TOKEN.",
                         www_authenticate="Bearer")
        grant, until = self.holder(token.strip())
        if grant is None or grant.dead:
            raise _error(401, "invalid_token", "This access token is not valid.", www_authenticate='Bearer error="invalid_token"')
        if until <= time.time():
            raise _error(401, "token_expired", "This access token has expired. Get another one with the refresh token.",
                         www_authenticate='Bearer error="invalid_token", error_description="The access token expired"')
        ask.who = grant
        with self.lock:
            bucket = self._buckets.setdefault(grant.app.id, Bucket(self.burst, self.per_second))
        if wait := bucket.take():
            raise _error(429, "rate_limited", "Too many requests. Wait for the seconds in Retry-After and try again.",
                         retry_after=str(int(wait) + 1))

    def _needs(self, ask: Ask, scope: str) -> None:
        if scope not in ask.who.scopes:
            raise _error(403, "insufficient_scope", f"This token was not given {scope}. Ask for it when the person signs in.",
                         www_authenticate=f'Bearer error="insufficient_scope", scope="{scope}"')

    # Pedidos e clientes --------------------------------------------------------------------------------------------------------------
    @route("GET", "/v1/shop")
    def show_shop(self, ask: Ask) -> Answer:
        return Answer(200, {"name": NAME, "email": self.email, "currency": "BRL", "time_zone": "America/Sao_Paulo",
                            "scopes": list(ask.who.scopes)})

    @route("GET", "/v1/orders")
    def list_orders(self, ask: Ask) -> Answer:
        self._needs(ask, "read_orders")

        def chosen(asked: Asked) -> list[tuple[int, Order]]:
            since, until = _when(asked, "updated_at_min"), _when(asked, "updated_at_max")
            status, gone = asked.get("status", ""), asked.get("include_deleted", "false")
            if status and status not in STATUSES:
                raise _wrong("status must be pending, paid, shipped or refunded.")
            if gone not in ("true", "false"):
                raise _wrong("include_deleted must be true or false.")
            return [(order.updated, order) for order in self.business.orders.values()
                    if order.done and (gone == "true" or order.status != "deleted") and status in ("", order.status)
                    and (since is None or order.updated >= since) and (until is None or order.updated <= until)]
        return self._list(ask, ("updated_at_min", "updated_at_max", "status", "include_deleted"), chosen, self.order)

    @route("GET", r"/v1/orders/(\d{1,12})")
    def show_order(self, ask: Ask, number: str) -> Answer:
        self._needs(ask, "read_orders")
        with self.business.lock:
            order = self.business.orders.get(int(number))
            if order is None or not order.done or order.status == "deleted":
                raise _error(404, "not_found", f"There is no order {number}.")
            return Answer(200, self.order(order))

    @route("GET", "/v1/customers")
    def list_customers(self, ask: Ask) -> Answer:
        self._needs(ask, "read_customers")
        orders = self._orders_by_customer()

        def chosen(asked: Asked) -> list[tuple[int, Customer]]:
            since = _when(asked, "updated_at_min") or 0
            pairs = [(_changed(one, orders.get(one.id, [])), one) for one in self.business.customers]
            return [(changed, one) for changed, one in pairs if changed >= since]
        return self._list(ask, ("updated_at_min",), chosen, lambda one: self.customer(one, orders.get(one.id, [])))

    @route("GET", r"/v1/customers/(\d{1,12})")
    def show_customer(self, ask: Ask, number: str) -> Answer:
        self._needs(ask, "read_customers")
        found = next((one for one in self.business.customers if one.id == int(number)), None)
        if found is None:
            raise _error(404, "not_found", f"There is no customer {number}.")
        return Answer(200, self.customer(found, self._orders_by_customer().get(found.id, [])))

    def _orders_by_customer(self) -> dict[int, list[Order]]:
        """Com os apagados: eles não contam mais, e apagar mudou o cliente."""
        found: dict[int, list[Order]] = {}
        with self.business.lock:
            for order in self.business.orders.values():
                if order.customer and order.done:
                    found.setdefault(order.customer.id, []).append(order)
        return found

    def _list(self, ask: Ask, known: tuple[str, ...], chosen: Callable[[Asked], list[tuple[int, T]]],
              show: Callable[[T], dict[str, Any]]) -> Answer:
        """Uma página, da mudança mais velha para a mais nova. Quem muda no meio da leitura vai para o fim: aparece de novo, nunca some."""
        for name in ask.query:
            if name not in (*known, "limit", "cursor"):
                raise _wrong(f"Unknown parameter: {name}. This address takes {', '.join((*known, 'limit', 'cursor'))}.")
        size = ask.query.get("limit", "50")
        if not size.isdecimal() or not 1 <= int(size) <= 100:
            raise _wrong("limit must be a number from 1 to 100.")
        after, asked = (0, 0), {name: value for name, value in ask.query.items() if name in known}
        if "cursor" in ask.query:
            after, asked = self._open_cursor(ask.query["cursor"])  # o cursor leva os filtros da primeira página com ele
        with self.business.lock:
            rows = sorted((changed, one.id, one) for changed, one in chosen(asked) if (changed, one.id) > after)
            shown, more = rows[:int(size)], len(rows) > int(size)
            return Answer(200, {"data": [show(one) for _, _, one in shown], "has_more": more,
                                "next_cursor": self._cursor(shown[-1][:2], asked) if more else None})

    def _cursor(self, place: tuple[int, int], asked: Asked) -> str:
        data = json.dumps([*place, asked], separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(hmac.digest(self._key, data, "sha256")[:6] + data).decode().rstrip("=")

    def _open_cursor(self, text: str) -> tuple[tuple[int, int], Asked]:
        try:
            raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
            if hmac.compare_digest(raw[:6], hmac.digest(self._key, raw[6:], "sha256")[:6]):
                changed, number, asked = json.loads(raw[6:])
                return (changed, number), asked
        except ValueError:
            pass
        raise _error(400, "invalid_cursor", "This cursor is not valid. Use next_cursor exactly as it came, or start from the first page.")

    # Cadastro de avisos ----------------------------------------------------------------------------------------------------------------
    @route("GET", "/v1/webhooks")
    def list_webhooks(self, ask: Ask) -> Answer:
        self._needs(ask, "manage_webhooks")
        return Answer(200, {"data": [_hook(hook) for hook in self.hooks.values()], "has_more": False, "next_cursor": None})

    @route("POST", "/v1/webhooks")
    def create_webhook(self, ask: Ask) -> Answer:
        self._needs(ask, "manage_webhooks")
        asked = ask.json()
        if not isinstance(asked, dict) or not isinstance(asked.get("url"), str):
            raise _error(400, "invalid_body", 'Send JSON with the url, like {"url": "https://example.com/hooks"}.')
        url, events = asked["url"], asked.get("events", list(EVENTS))
        if not reachable(url):
            raise _error(400, "invalid_url", "The url must start with https://. Only an address of your own computer can use http://.")
        if not isinstance(events, list) or not events or not all(isinstance(one, str) and one in EVENTS for one in events):
            raise _error(400, "invalid_events", f"events must be a list with one or more of: {', '.join(EVENTS)}.")
        with self.lock:
            if old := next((hook for hook in self.hooks.values() if hook.url == url), None):
                raise _error(409, "webhook_exists", f"This url already has a webhook: {old.id}. To get a new secret, delete it first.")
            name, secret = f"wh_{secrets.token_hex(8)}", f"whsec_{secrets.token_urlsafe(24)}"
            self.hooks[name] = hook = Hook(name, url, tuple(dict.fromkeys(events)), secret, int(time.time()))
        return Answer(201, _hook(hook) | {"secret": secret})

    @route("DELETE", r"/v1/webhooks/(\w+)")
    def delete_webhook(self, ask: Ask, name: str) -> Answer:
        self._needs(ask, "manage_webhooks")
        with self.lock:
            hook = self.hooks.pop(name, None)
        if hook is None:
            raise _error(404, "not_found", f"There is no webhook {name}.")
        hook.dead = True
        return Answer(204)

    # Páginas -------------------------------------------------------------------------------------------------------------------------
    @route("GET", "/")
    def home(self, ask: Ask) -> Answer:
        bikes = [one for one in self.business.products if one.sku.startswith("BK")]
        cards = [page("shop/card.html", title=one.title, price=brl(one.price), sku=one.sku, hue=160 + place * 57)
                 for place, one in enumerate(bikes)]
        return Answer(200, page("shop/home.html", brand=NAME, cards=Raw("".join(cards))))

    @route("GET", "/docs(?:/([a-z-]+))?")
    def show_docs(self, ask: Ask, name: str | None) -> Answer:
        found = docs.show(name or "overview", base=self.url, first=FIRST, since=self.business.start)
        return Answer(200, found) if found else self.missing(ask, [])

    @route("GET", r"/openapi\.json")
    def openapi(self, ask: Ask) -> Answer:
        return Answer(200, docs.openapi(self.url), access_control_allow_origin="*")

    @route("GET", r"/assets/(shop\.(?:css|svg))")
    def file(self, ask: Ask, name: str) -> Answer:
        return asset(f"shop/{name}")


def iso(at: int | None) -> str | None:
    return None if at is None else dt.datetime.fromtimestamp(at, ZONE).isoformat()


def brl(cents: int) -> str:
    return f"R$ {comma(cents)}"


def _changed(customer: Customer, orders: list[Order]) -> int:
    return max([customer.since, *(order.done[step] for order in orders for step in ("created", "deleted") if step in order.done)])


def _hook(hook: Hook) -> dict[str, Any]:
    return {"id": hook.id, "url": hook.url, "events": list(hook.events), "created_at": iso(hook.created)}


def _when(asked: Asked, name: str) -> int | None:
    if name not in asked:
        return None
    found = instant(asked[name])
    if found is None:
        raise _wrong(f"{name} must be a time with its zone, like 2026-11-30T09:00:00-03:00 or 2026-11-30T12:00:00Z.")
    return found


def _wrong(text: str) -> Answer:
    return _error(400, "invalid_parameter", text)


def _error(status: int, code: str, text: str, **headers: str) -> Answer:
    return Answer(status, {"error": {"code": code, "message": text}}, **headers)
