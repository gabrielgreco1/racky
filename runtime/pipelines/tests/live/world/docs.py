"""A documentação da loja. As tabelas de campos das páginas e o OpenAPI saem da mesma lista.

Documentação que discorda dela mesma é defeito de app de verdade, e aqui estragaria a prova.
"""

from __future__ import annotations

import json
from typing import Any

from tests.live.world.site import Raw, page

Fields = tuple[tuple[str, str, str, Any], ...]  # nome, tipo, o que é, exemplo
TITLES = {"overview": "Overview", "authentication": "Authentication", "orders": "Orders", "customers": "Customers",
          "pagination": "Pagination", "rate-limits": "Rate limits", "webhooks": "Webhooks", "errors": "Errors"}
SCOPES = {"read_orders": "Read orders", "read_customers": "Read customers", "manage_webhooks": "Create and delete webhooks"}
ORDER: Fields = (
    ("id", "integer", "The order number. It never changes and is never used again.", 5120),
    ("status", "string", "<code>pending</code>, <code>paid</code>, <code>shipped</code> or <code>refunded</code>.", "shipped"),
    ("channel", "string", "<code>web</code>, or <code>store</code> for a sale at the counter: no customer and no delivery.", "web"),
    ("created_at", "time", "When the order was placed.", "2026-11-27T21:14:09-03:00"),
    ("updated_at", "time", "When anything in the order last changed.", "2026-11-30T10:41:52-03:00"),
    ("paid_at", "time or null", "When the payment was confirmed.", "2026-11-27T21:16:40-03:00"),
    ("shipped_at", "time or null", "When the order left our warehouse.", "2026-11-30T10:41:52-03:00"),
    ("refunded_at", "time or null", "When the money was returned.", None),
    ("currency", "string", "Always <code>BRL</code>.", "BRL"),
    ("subtotal", "string", "The items, before discount and shipping.", "R$ 1.287,60"),
    ("discount", "string", "What was taken off.", "R$ 64,38"),
    ("shipping", "string", "What the customer paid for the delivery.", "R$ 0,00"),
    ("total", "string", "What the customer paid.", "R$ 1.223,22"),
    ("total_cents", "integer", "The same total, in cents.", 122322),
    ("payment_method", "string", "<code>card</code>, <code>pix</code> or <code>boleto</code>.", "card"),
    ("customer", "object or null", "<code>id</code>, <code>name</code>, <code>email</code> and <code>phone</code>. The e-mail is exactly "
     "what the person typed at checkout, spaces and capital letters included.",
     {"id": 1207, "name": "Helena Prado", "email": "Helena.Prado@Example.com", "phone": "(11) 90000-2718"}),
    ("shipping_address", "object or null", "<code>city</code>, <code>state</code>, <code>postal_code</code> and <code>country</code>.",
     {"city": "Campinas", "state": "SP", "postal_code": "13010-111", "country": "BR"}),
    ("line_items", "list", "One entry per product: <code>sku</code>, <code>title</code>, <code>quantity</code>, <code>unit_price</code> "
     "and <code>unit_price_cents</code>.",
     [{"sku": "CP-2044", "title": "Vento M helmet", "quantity": 4, "unit_price": "R$ 321,90", "unit_price_cents": 32190}]))
DELETED: Fields = (
    ("id", "integer", "The order number.", 5097),
    ("status", "string", "Always <code>deleted</code>.", "deleted"),
    ("deleted_at", "time", "When the order was deleted.", "2026-11-29T14:02:31-03:00"),
    ("updated_at", "time", "When anything in the order last changed.", "2026-11-29T14:02:31-03:00"))
CUSTOMER: Fields = (
    ("id", "integer", "Never changes.", 1207),
    ("name", "string", "Full name.", "Helena Prado"),
    ("email", "string", "The address of the account.", "helena.prado@example.com"),
    ("phone", "string", "In Brazilian format.", "(11) 90000-2718"),
    ("city", "string", "Where the last delivery went.", "Campinas"),
    ("state", "string", "Two letters.", "SP"),
    ("orders_count", "integer", "Orders this customer has placed. The deleted ones do not count.", 3),
    ("created_at", "time", "When the account was opened.", "2025-04-02T18:20:11-03:00"),
    ("updated_at", "time", "When the account changed, or an order of this customer was placed or deleted.", "2026-11-27T21:14:09-03:00"))


def show(name: str, **facts: Any) -> Raw | None:
    """Uma página inteira, ou None quando ela não existe. `facts`: o que o texto diz desta loja, como o endereço."""
    if name not in TITLES:
        return None
    links = "".join(f'<a href="/docs{"" if one == "overview" else f"/{one}"}"{" class=on" if one == name else ""}>{title}</a>'
                    for one, title in TITLES.items())
    body = page(f"docs/{name}.html", order_fields=_table(ORDER), customer_fields=_table(CUSTOMER), order_json=_sample(ORDER),
                deleted_json=_sample(DELETED), customer_json=_sample(CUSTOMER), **facts)
    return page("docs/layout.html", title=TITLES[name], links=Raw(links), body=body)


def _table(fields: Fields) -> Raw:
    rows = "".join(f"<tr><td><code>{name}</code></td><td class=kind>{kind}</td><td>{text}</td></tr>" for name, kind, text, _ in fields)
    return Raw(f"<table><tr><th>Field</th><th>Type</th><th>What it is</th></tr>{rows}</table>")


def _sample(fields: Fields) -> str:
    return json.dumps({name: value for name, _, _, value in fields}, indent=2, ensure_ascii=False)


# OpenAPI --------------------------------------------------------------------------------------------------------------------------
_TIME = {"type": "string", "format": "date-time"}
_TEXTS = {"type": "array", "items": {"type": "string"}}
_REFUSALS = {"400": "A parameter is wrong", "401": "The access token is missing, wrong or expired",
             "403": "The token was not given this scope", "404": "It does not exist", "409": "It already exists",
             "429": "Too many requests: wait for `Retry-After` seconds"}


def openapi(base: str) -> dict[str, Any]:
    since = _query("updated_at_min", _TIME, "Only what changed at this time or later.")
    of_orders = [since, _query("updated_at_max", _TIME, "Only what changed at this time or earlier."),
                 _query("status", {"type": "string", "enum": ["pending", "paid", "shipped", "refunded"]}, "Only orders in this status."),
                 _query("include_deleted", {"type": "boolean", "default": False}, "Also list deleted orders, in short form.")]
    hook = {"id": {"type": "string"}, "url": {"type": "string"}, "events": _TEXTS, "created_at": _TIME}
    new_hook = _json({"type": "object", "required": ["url"], "properties": {"url": {"type": "string"}, "events": _TEXTS}})
    error = {"code": {"type": "string"}, "message": {"type": "string"}}
    sign_in = {"authorizationUrl": f"{base}/oauth/authorize", "tokenUrl": f"{base}/oauth/token", "refreshUrl": f"{base}/oauth/token",
               "scopes": SCOPES}
    return {
        "openapi": "3.1.0", "servers": [{"url": base}],
        "info": {"title": "Northwind Bikes API", "version": "1.4.0", "description": f"Guides: {base}/docs"},
        "paths": {
            "/v1/shop": {"get": _call("The store this token belongs to", "", {"type": "object"})},
            "/v1/orders": {"get": _list({"anyOf": [_ref("Order"), _ref("DeletedOrder")]},
                                        "List orders, the ones that changed first come first", "read_orders", of_orders)},
            "/v1/orders/{id}": {"get": _one("Order", "Get an order", "read_orders")},
            "/v1/customers": {"get": _list(_ref("Customer"), "List customers", "read_customers", [since])},
            "/v1/customers/{id}": {"get": _one("Customer", "Get a customer", "read_customers")},
            "/v1/webhooks": {
                "get": _call("List webhooks", "manage_webhooks", _page({"type": "object", "properties": hook})),
                "post": {**_call("Create a webhook. The secret is only in this answer", "manage_webhooks",
                                 {"type": "object", "properties": {**hook, "secret": {"type": "string"}}}, "400", "409", good="201"),
                         "requestBody": {"required": True, **new_hook}}},
            "/v1/webhooks/{id}": {
                "delete": _call("Delete a webhook", "manage_webhooks", None, "404", good="204", asks=(_id("string"),))}},
        "components": {
            "securitySchemes": {"oauth": {"type": "oauth2", "flows": {"authorizationCode": sign_in}}},
            "responses": {code: {"description": text, **_json(_ref("Error"))} for code, text in _REFUSALS.items()},
            "schemas": {"Order": _schema(ORDER), "DeletedOrder": _schema(DELETED), "Customer": _schema(CUSTOMER),
                        "Error": {"type": "object", "properties": {"error": {"type": "object", "properties": error}}}}}}


def _call(text: str, scope: str, answer: dict[str, Any] | None, *others: str, good: str = "200",
          asks: tuple[dict[str, Any], ...] = ()) -> dict[str, Any]:
    """Uma chamada. `answer`: o que ela devolve, ou None quando não devolve nada."""
    refusals = {code: {"$ref": f"#/components/responses/{code}"} for code in ("401", "403", "429", *others)}
    return {"summary": text, "security": [{"oauth": [scope] if scope else []}], "parameters": list(asks),
            "responses": {good: {"description": "Done", **(_json(answer) if answer else {})}, **refusals}}


def _list(item: dict[str, Any], text: str, scope: str, filters: list[dict[str, Any]]) -> dict[str, Any]:
    pages = (_query("limit", {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}, "Items per page."),
             _query("cursor", {"type": "string"}, "`next_cursor` of the page before. It already carries the filters."))
    return _call(text, scope, _page(item), "400", asks=(*filters, *pages))


def _one(what: str, text: str, scope: str) -> dict[str, Any]:
    return _call(text, scope, _ref(what), "404", asks=(_id("integer"),))


def _ref(what: str) -> dict[str, Any]:
    return {"$ref": f"#/components/schemas/{what}"}


def _page(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": {
        "data": {"type": "array", "items": item}, "has_more": {"type": "boolean"}, "next_cursor": {"type": ["string", "null"]}}}


def _query(name: str, kind: dict[str, Any], text: str) -> dict[str, Any]:
    return {"name": name, "in": "query", "required": False, "schema": kind, "description": text}


def _id(kind: str) -> dict[str, Any]:
    return {"name": "id", "in": "path", "required": True, "schema": {"type": kind}}


def _json(schema: dict[str, Any]) -> dict[str, Any]:
    return {"content": {"application/json": {"schema": schema}}}


def _schema(fields: Fields) -> dict[str, Any]:
    return {"type": "object", "required": [name for name, *_ in fields], "properties": {
        name: {**_type(kind, value), "description": text.replace("<code>", "`").replace("</code>", "`"), "example": value}
        for name, kind, text, value in fields}}


def _type(kind: str, value: Any) -> dict[str, Any]:
    """O tipo de um campo no OpenAPI; os campos de dentro saem do exemplo."""
    def inside(example: dict[str, Any]) -> dict[str, Any]:
        return {name: {"type": "integer" if isinstance(one, int) else "string"} for name, one in example.items()}
    name = {"time": "string", "list": "array"}.get(kind.removesuffix(" or null"), kind.removesuffix(" or null"))
    found: dict[str, Any] = {"type": [name, "null"] if kind.endswith("null") else name}
    if kind.startswith("time"):
        found["format"] = "date-time"
    if name == "array":
        found["items"] = {"type": "object", "properties": inside(value[0])}
    return found | ({"properties": inside(value)} if name == "object" else {})
