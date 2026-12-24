"""Qualquer app que manda um aviso para um endereço: ninguém escreve código para receber um aviso comum.

A porta já conferiu a prova quando o aviso chega aqui. Este arquivo acha as linhas dentro dele e dá nome e tipo às colunas de
`config.fields`; sem `fields` elas vão como vieram, e `learn` propõe o mapa a partir das primeiras. Daqui não sai pedido nenhum: o endereço
que está em `hosts` não existe.

`config.signature`, `type`, `id` e `time` têm o formato de `receives` e tomam o lugar do que está em connector.json. O jeito que muitos
apps seguem, Standard Webhooks, é este:

    {"scheme": "hmac", "header": "webhook-signature", "prefix": "v1,", "encoding": "base64", "key": "base64",
     "signs": "{header:webhook-id}.{time}.{body}", "time": "header:webhook-timestamp"}
"""

import re

from racky import clean

ENVELOPES = ("data.object", "data", "payload", "record", "resource", "object")  # onde os apps põem o objeto, do mais fundo ao mais raso


def rows(ctx, event):
    """Uma linha por item de `list`, ou uma do aviso inteiro."""
    fields, key = ctx.config.get("fields") or {}, _words(ctx.config.get("key"))
    _check(ctx, fields, key)
    wanted, gone = _words(ctx.config.get("events")), event.type in _words(ctx.config.get("deletes"))
    if wanted and not gone and event.type not in wanted:
        return {}
    body = event.query if event.body in ("", None) else event.body  # alguns apps mandam tudo no endereço
    around = {"_body": body, "_headers": event.headers, "_query": event.query}  # {"from": "_body.store.id"}: o que está fora do item
    return {"events": [_row(ctx, item, around, fields, key, gone) for item in _items(ctx, body)]}


def learn(samples):
    """As colunas propostas a partir das primeiras linhas, e em `list` onde está o objeto quando todas o trazem dentro de um envelope.

    Só roda no Mac, enquanto o pipeline é montado.
    """
    from racky.library.http_api import learn as columns
    for path in ENVELOPES:
        inside = [clean.pick(sample, path) for sample in samples]
        if inside and all(isinstance(one, dict) for one in inside):
            return {"list": path, **columns.learn(inside)}
    return columns.learn(samples)


def test(ctx):
    """Não há conta para perguntar: quem prova o segredo é o primeiro aviso que a porta aceita."""
    return {"account": "Webhook"}


def _items(ctx, body):
    path = str(ctx.config.get("list") or "").strip()
    if not isinstance(body, (dict, list)):
        ctx.stop(f"This message is not JSON and not a form. It starts with: {str(body).strip()[:80]}")
    found = clean.pick(body, path) if path else body
    if found is None:
        ctx.stop(f'This message has nothing in "{path}". It has: {", ".join(body)[:200] if isinstance(body, dict) else "a list"}.')
    return [item if isinstance(item, dict) else {"value": item} for item in (found if isinstance(found, list) else [found])]


def _row(ctx, item, around, fields, key, gone):
    """A linha com nome e tipo. Sem a chave ou uma coluna `needed`, o aviso fica segurado. Outro valor ilegível só fica de fora."""
    mark = {"_deleted": True} if gone else {}
    if not fields:
        return {**item, **mark}
    row, missing, _, unread = clean.item({**item, **around}, fields)
    needed = {*key, *(column for column in fields if fields[column].get("needed") and not gone)}  # quem apaga só precisa da chave
    for column, why in unread:
        if column in needed:
            ctx.stop(f'"{column}" could not be read: {why}')
        ctx.log(f'"{column}" was left out: {why}', "warn")
    for column in [*key, *missing]:
        if column in needed and row.get(column) is None:
            ctx.stop(f'"{column}" is missing.')
    return {**row, **mark}


def _check(ctx, fields, key):
    for column, field in fields.items():
        if not isinstance(field, dict) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", column):
            ctx.stop(f'"{column}" is not right in "fields". Write it like "order_total": {{"from": "total", "type": "money"}}.')
    for path, message, hint in clean.problems(fields):
        ctx.stop(f'"fields" is not right at {path}: {message} {hint}')
    for column in key if fields else ():
        if column not in fields:
            ctx.stop(f'"key" has "{column}", and "fields" has no such column.')


def _words(given):
    """`["order_id", "day"]` ou `"order_id, day"`."""
    return [word.strip() for word in given.split(",") if word.strip()] if isinstance(given, str) else list(given or ())
