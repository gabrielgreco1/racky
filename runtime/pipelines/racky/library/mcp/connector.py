"""Linhas de uma ferramenta de qualquer servidor MCP: chama com os argumentos de `config`, acha a lista na resposta e segue as páginas.

A ferramenta foi feita para um agente e não diz o que mudou: cada volta lê tudo, e o motor só leva adiante o que é novo.
`config.fields` dá nome e tipo às colunas; sem ele as linhas vão como vieram, e `learn` propõe o mapa a partir das primeiras.
"""

import contextlib
import json
import re

from racky import clean
from racky.connect import mcp
from racky.http import HTTPError

READS = {"get", "list", "search", "find", "read", "fetch", "query", "describe", "count"}
WRITES = {"create", "add", "insert", "update", "upsert", "write", "edit", "set", "delete", "remove", "archive", "cancel", "send", "post", "publish"}


def fetch(ctx):
    fields, key = _fields(ctx)
    bad, odd, good, before = [], {}, 0, None
    with _server(ctx) as server:
        _check(ctx, server)
        body, place = _first(ctx, server)
        while True:
            items = _items(ctx, body)
            after = _following(ctx, body, items, place, before)
            rows = _typed(items, fields, key, bad, odd)
            good += len(rows)
            ctx.cursor = after  # None no fim: a próxima volta começa da primeira página
            yield {"rows": rows}
            if after is None or ctx.hurry():
                break
            body, place, before = _ask(ctx, server, after), after, items
    for column, why in odd.items():
        ctx.log(f'"{column}" was left out of some rows: it {why}', "warn")
    if bad:
        said = bad[0] + (f" In all, {len(bad)} items were left out." if len(bad) > 1 else "")
        if ctx.cursor is None and (ctx.run is None or not good):
            ctx.stop(said)
        ctx.log(said, "warn")  # parar aqui não deixaria os bons desta corrida chegarem ao destino


def learn(samples):
    """As colunas propostas a partir das primeiras linhas. Só roda no Mac, enquanto o pipeline é montado."""
    from racky.library.http_api import learn as columns
    return columns.learn(samples)


def test(ctx):
    """O protocolo não diz de quem é a conta: o nome é o do servidor. Com `tool` escolhida, prova também que ela existe e só lê."""
    with _server(ctx) as server:
        if ctx.config.get("tool"):
            _check(ctx, server)
        else:
            server.tools()
    return {"account": _host(ctx)}


# O servidor ----------------------------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def _server(ctx):
    """O servidor da conexão, ou o de `config` quando ele não pede login. O que dá errado nele sai do jeito que o motor entende."""
    try:
        with mcp.Client(ctx.values.get("url") or f"https://{_host(ctx)}{ctx.config.get('path') or '/mcp'}", ctx.http) as server:
            yield server
    except mcp.Failed as error:
        ctx.stop(str(error))
    except mcp.SignInAgain as error:
        ctx.sign_in(error.reason)
    except HTTPError as error:
        if error.status != 403:
            raise
        ctx.stop(f"{_host(ctx)} does not allow this.")


def _host(ctx):
    return str(ctx.values.get("host") or ctx.config.get("host"))


def _check(ctx, server):
    """A ferramenta existe, só lê e conhece os argumentos? Ela roda sozinha de tempos em tempos: uma que cria ou apaga faria isso toda vez.
    E um argumento com o nome errado seria ignorado sem ninguém notar."""
    name, asked = str(ctx.config.get("tool") or ""), ctx.config.get("arguments") or {}
    tools = {str(tool.get("name")): tool for tool in server.tools()}
    if name not in tools:
        why = server.skipped.get(name) or "this server does not have it"
        ctx.stop(f'Racky cannot use the tool "{name}": {why}. The tools are: {", ".join(tools)[:500]}.')
    if _writes(tools[name]):
        ctx.stop(f'"{name}" changes things in the app, and a source only reads. Choose another tool.')
    if not isinstance(asked, dict):
        ctx.stop('"arguments" is not right. Write it like {"status": "paid"}.')
    takes = tools[name]["inputSchema"].get("properties")
    for one in [*asked, *filter(None, [ctx.config.get("page_param")])] if takes and isinstance(takes, dict) else ():
        if one not in takes:
            ctx.stop(f'"{name}" does not take "{one}". It takes: {", ".join(takes)[:500]}.')


def _writes(tool):
    """O que o servidor diz da ferramenta. Quando ele não diz, o nome: a especificação manda desconfiar, e muitos calam até nas que só leem."""
    reads, breaks = clean.pick(tool, "annotations.readOnlyHint"), clean.pick(tool, "annotations.destructiveHint")
    if reads is not None or breaks:
        return not reads
    words = [word.lower() for word in re.findall(r"[A-Z]?[a-z]+|[A-Z]+", tool["name"])] or [""]
    return words[0] not in READS and bool({words[0], words[-1]} & WRITES)


def _first(ctx, server):
    """A página em que a última volta parou, ou a primeira: um servidor não guarda para sempre onde alguém estava."""
    if ctx.cursor is not None and ctx.config.get("page_param"):
        with contextlib.suppress(mcp.Failed):
            return _ask(ctx, server, ctx.cursor), ctx.cursor
    return _ask(ctx, server, None), None


def _ask(ctx, server, place):
    page = {} if place is None else {ctx.config["page_param"]: place}
    result = server.call(ctx.config["tool"], {**(ctx.config.get("arguments") or {}), **page})
    found = mcp.data(result)
    if isinstance(found, str):  # um servidor feito com o SDK oficial de Python manda cada linha num bloco de texto só dela
        with contextlib.suppress(AttributeError, TypeError, ValueError):
            return [json.loads(block.get("text")) for block in result.get("content") or ()]
    return found


# A resposta ----------------------------------------------------------------------------------------------------------------------
def _items(ctx, body):
    path = str(ctx.config.get("list") or "").strip()
    if not body:
        return []
    if isinstance(body, str):
        ctx.stop(f'"{ctx.config["tool"]}" answered with text, not with data: {" ".join(body.split())[:200]}')
    found = clean.pick(body, path) if path else body
    if found is None and not _has(body, path):
        ctx.stop(f'There is no "{path}" in the answer: {json.dumps(body)[:200]}')
    if isinstance(found, dict) and not path and not ctx.config.get("fields") and any(isinstance(value, list) for value in found.values()):
        ctx.stop(f'Say in "list" where the rows are. The answer has: {", ".join(found)[:200]}.')
    items = found if isinstance(found, list) else [found] if found else []
    return [item if isinstance(item, dict) else {"value": item} for item in items]


def _has(body, path):
    """O lugar da lista existe, mesmo vazio: muitos servidores escrevem `"issues": null` quando não há nenhuma."""
    outer, _, last = path.rpartition(".")
    holder = clean.pick(body, outer) if outer else body
    return isinstance(holder, dict) and last in holder


def _following(ctx, body, items, place, before):
    """Onde está a próxima página, ou None quando esta era a última. Um nome errado em `config` para tudo: seguir só com a primeira página
    pareceria certo."""
    config = ctx.config
    more = clean.pick(body, config["more_at"]) if config.get("more_at") else None
    if not config.get("page_param") or more is False:
        return None
    if not config.get("page_at"):
        return (place or 1) + 1 if items and items != before else None  # depois do fim, alguns repetem a última
    after = clean.pick(body, config["page_at"])
    if after is None and more:
        ctx.stop(f'The answer says there is more, and there is nothing in "{config["page_at"]}". Check "page_at".')
    if items and after is not None and after == place:
        ctx.stop('The server sent the same page twice. Check "page_param".')
    ended = not items and not more and str(after).isdigit()  # "a partir do 40" cresce para sempre: quem diz que acabou é a página vazia
    return None if ended or after == place else after


# As linhas -----------------------------------------------------------------------------------------------------------------------
def _fields(ctx):
    """O mapa de colunas e a chave, conferidos antes de pedir qualquer coisa."""
    fields, key = ctx.config.get("fields") or {}, ctx.config.get("key") or []
    key = [name.strip() for name in key.split(",")] if isinstance(key, str) else key
    for column, field in fields.items():
        if not isinstance(field, dict) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", column):
            ctx.stop(f'"{column}" is not right in "fields". Write it like "order_total": {{"from": "total", "type": "money"}}.')
    for path, message, hint in clean.problems(fields):
        ctx.stop(f'"fields" is not right at {path}: {message} {hint}')
    for column in key if fields else ():
        if column not in fields:
            ctx.stop(f'"key" has "{column}", and "fields" has no such column.')
    return fields, key


def _typed(items, fields, key, bad, odd):
    """As linhas com nome e tipo. Sem a chave ou uma coluna `needed` a linha não segue, e `bad` diz por quê. Outro valor ilegível só fica
    de fora dela, e vai para `odd`."""
    if not fields:
        return items
    rows, needed = [], [*key, *(column for column in fields if fields[column].get("needed"))]
    for item in items:
        row, _, _, unread = clean.item(item, fields)
        why = {column: f"could not be read: {reason}" for column, reason in unread}
        lost = next((column for column in needed if row.get(column) is None), None)
        if lost is None:
            rows.append(row)
            odd.update(why)
        else:
            name = ", ".join(str(row[column]) for column in key if row.get(column) is not None)
            bad.append(f'{f"Item {name}" if name else "One item"} was left out: "{lost}" {why.get(lost, "is missing.")}')
    return rows
