"""Qualquer API que responde em JSON, descrita só em `config`: ninguém escreve código para uma API comum.

A ordem de cada volta: monta o pedido (desde quando + página), acha a lista, descobre a próxima página, guarda até onde foi, entrega.
`config.fields` dá nome e tipo às colunas; `learn` propõe esse mapa a partir das primeiras linhas. O item que não dá para ler espera no cursor
e é tentado de novo em toda leitura: os outros seguem, e ele não se perde quando o "desde quando" passa dele.
"""

import base64
import collections
import datetime as dt
import hashlib
import json
import re
import urllib.parse

from racky import clean, values
from racky.http import HTTPError

OVERLAP = 300     # segundos relidos a cada vez: quem gravou durante a última leitura não fica de fora
WAITING = 50      # itens ilegíveis que esperam no cursor; mais que isso, quem está errado é o mapa
WEEK = 7 * 86400  # quanto espera o que não tem identidade: ninguém saberia que a versão consertada dele já chegou
SPACE = 30_000    # bytes de todos eles juntos: o cursor é um documento de até 300 KB
KNOWN = 15_000    # itens de que se lembra o último conteúdo: 16 letras cada, no cursor
RECENT = 5_000    # quando a API diz só o que mudou bastam os últimos: são os que `OVERLAP` traz outra vez
PAGE = 1_000      # linhas por página entregue: cada uma custa gravar o cursor
UNSURE = bytes(6)  # no lugar do conteúdo de um item: não se sabe o que o destino tem dele
END = ["end"]     # o lugar de quem leu a última página junto com o fim do tempo: o motor pergunta de novo, e não há mais nada a pedir
_SECRET = re.compile(r"(^|[_-])(authorization|cookie|api[_-]?key|secret|passw(or)?d|token|signature)$", re.IGNORECASE)
_PUBLIC = re.compile(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9](:\d+)?")


class _Forgotten(Exception):
    """A API não aceita mais a página guardada: em muitas, o código da próxima página vence."""


def fetch(ctx):
    _check(ctx)
    try:
        yield from _reading(ctx, dict(ctx.cursor or {}))
    except _Forgotten:  # começa a leitura outra vez, uma vez só
        yield from _reading(ctx, {name: value for name, value in ctx.cursor.items() if name not in ("place", "newest", "began")} | {"over": True})


def _reading(ctx, state):
    since, newest, place, began = state.get("since", _start(ctx)), state.get("newest"), state.get("place"), state.get("began", int(ctx.now))
    waited, told, seen = state.get("left") or {}, dict(state.get("told") or {}), _Known(ctx, state)
    # Uma leitura ao vivo que passa da meia-noite acaba no dia em que começou: a página guardada é da lista daquele dia.
    day = ctx.day if ctx.run is not None or place is None else dt.datetime.fromtimestamp(began, ctx.zone).date()
    before, again, over = None, [json.loads(item) for _, item in waited.values()], {"over": True} if state.get("over") else {}
    left, why, page, short = {}, {}, [], state.get("short", False)

    def deliver(after):
        if page and (unsure := seen.unsure(ctx.cursor or {})):
            ctx.cursor = unsure
            yield {}
        kept = {name: dict(value) for name, value in (("left", left), ("told", told)) if value} | seen.kept(after is None)
        if after is not None:
            ctx.cursor = {"since": since, "newest": newest, "place": after, "began": began, **({"short": True} if short else {}), **over, **kept}
        elif ctx.config.get("since_param"):
            ctx.cursor = {"since": since if newest is None else newest, **kept}
        else:  # quem lê tudo a cada vez não precisa lembrar mais nada: o item ilegível também vem de novo
            ctx.cursor = seen.kept(True) or None
        yield {"items": page}

    while True:
        saved = before is None and place is not None and not over
        try:
            body, answer, url = _ask(ctx, since, place, saved, day, short) if place != END else (None, None, "")
        except Exception:  # o que já veio segue: senão uma API com limite por hora daria sempre as mesmas páginas
            if page:
                yield from deliver(place)
            raise
        items = _items(ctx, body) if answer else []
        newest = _newest(ctx, items, newest, began)
        after = _following(ctx, body, answer, url, items, place) if answer and items != before else None
        if after is not None and after == place:
            ctx.stop('The API sent the same next page twice. Check "page_at".')
        short = len(items) < _whole(ctx, "page_size", 0)
        if after is None and place != END and ctx.hurry():
            after = END
        old = set(left) | set(waited)
        rows = _typed(ctx, again + items, left, why, waited)
        if ctx.run is not None:  # em que corrida veio, por último, um item bom e um ruim
            told |= ({"good": ctx.run} if rows else {}) | ({"bad": ctx.run} if set(left) - old else {})
        page += seen.new(ctx, rows)
        late = after == END or after is not None and ctx.hurry()
        full = len(page) >= PAGE and (seen.key or not seen.before)  # sem chave, só no fim se sabe o que saiu da lista
        if after is None or late or full:
            yield from deliver(after)
            page = []
        if after is None:
            break
        if late:  # o resto continua de `place` na próxima chamada
            return
        place, before, again = after, items, []
    if left:
        _report(ctx, left, why, told)


class _Known:
    """O último conteúdo que seguiu de cada item, em resumos: ao vivo só segue o que mudou.

    O item que volta a ser como era antes segue de novo, e leva o número da leitura: sem ele, para o motor seria o mesmo que já passou. O que
    já foi esquecido vai só com a hora em que mudou (`_changed`), e aí é o motor que sabe se ele já passou. Sem chave não se sabe o que tomou
    o lugar do quê, e vale o que a última leitura trouxe. Numa corrida segue tudo: é ela inteira que chega ao destino.
    """

    def __init__(self, ctx, state):
        self.live, self.whole, self.key = ctx.run is None, not ctx.config.get("since_param"), _identity(ctx.config)
        self.before, self.here = _pairs(state.get("known", "")), _pairs(state.get("here", ""))  # os que esta leitura já viu ficam em `here`
        self.reading, self.changed, self.times = state.get("reading", 0), set(), collections.Counter()
        if "place" not in state:
            self.before, self.here, self.reading = self.before | self.here, {}, self.reading + 1

    def new(self, ctx, rows):
        if not self.live:
            return rows
        new = []
        for row in rows:
            name, content = self._name({name: value for name, value in row.items() if name != "_changed"})
            old = self.before.pop(name, None) or self.here.pop(name, None)
            self.here[name] = content
            if old and old != content:
                self.changed.add(name)
            if old != content:
                new.append(row if old is None and "_changed" in row else {**row, "_reading": self.reading})
        if self.whole and len(self.here) > KNOWN:
            ctx.stop(f'This API sends more than {KNOWN:,} items every time. Say in "since_param" how to ask only for what changed, or run this '
                     "pipeline on a schedule.")
        return new

    def _name(self, row):
        content = _digest(row)
        known = [row.get(column) for column in self.key]
        if known and None not in known:
            return _digest(known), content
        name = content
        while name in self.here:  # duas linhas iguais são duas linhas
            self.times[content] += 1
            name = _digest([content.hex(), self.times[content]])
        return name, name

    def unsure(self, cursor):
        """O cursor guardado, sem a certeza sobre o que vai mudar agora. Se a página sair e o processo cair antes de a posição nova ser guardada, o
        destino pode ter a versão nova quando a API já voltou para a velha: assim o item segue outra vez, venha como vier. Sem chave, a dúvida
        é sobre todos os que ainda não apareceram nesta leitura."""
        names, self.changed = self.changed if self.key else set(self.before), set()
        parts = {part: _pairs(cursor[part]) for part in ("known", "here") if part in cursor}
        if not any(names & pairs.keys() for pairs in parts.values()):
            return None
        return {**cursor, **{part: _packed({name: UNSURE if name in names else content for name, content in pairs.items()}) for part, pairs in parts.items()}}

    def kept(self, end):
        if not self.live:
            return {}
        most = KNOWN if self.whole else RECENT
        if end:
            known = self.here if self.here and not self.key else self.before | self.here
            return {"reading": self.reading, "known": _packed(known, most)}
        return {"reading": self.reading, "known": _packed(self.before, most - len(self.here)), "here": _packed(self.here, most)}


def _packed(pairs, most=KNOWN):
    """Os últimos, que são os que apareceram por último."""
    return base64.b64encode(b"".join(name + content for name, content in list(pairs.items())[max(0, len(pairs) - max(0, most)):])).decode()


def _pairs(text):
    data = base64.b64decode(text)
    return {data[i:i + 6]: data[i + 6:i + 12] for i in range(0, len(data), 12)}


def _digest(value):
    return hashlib.sha256(json.dumps(values.plain(value), sort_keys=True).encode()).digest()[:6]


def _report(ctx, left, why, told):
    """Uma corrida parada não levaria os itens bons ao destino: ela só para quando nada do que apareceu nela serviu."""
    more = f" {len(left) - 1} other items wait too." if len(left) > 1 else ""
    said = " ".join(next(iter(why.values()))) + more
    if ctx.run is None or told.get("good") != ctx.run and told.get("bad") == ctx.run:
        ctx.stop(said)
    ctx.log(said, "warn")


def learn(samples):
    """As colunas propostas a partir das primeiras linhas. Só roda no Mac, enquanto o pipeline é montado."""
    from racky.library.http_api import learn as columns
    return columns.learn([{name: value for name, value in row.items() if name not in ("_reading", "_changed")} for row in samples])


def test(ctx):
    """Só prova a chave: um 404 aqui é caminho que não existe, não chave errada."""
    _check(ctx)
    try:
        ctx.http.get(f"https://{_host(ctx)}{_dated(ctx.config.get('path') or '/', ctx.day)}")
    except HTTPError as error:
        if error.status in (401, 403):
            ctx.sign_in(f"{_host(ctx)} did not accept this key.")
        if error.status >= 500 or error.status == 429:
            raise
    return {"account": _host(ctx)}


# O pedido ------------------------------------------------------------------------------------------------------------------------
def _host(ctx):
    """O endereço preso à conexão vale mais que o do nó: a chave só vai para o endereço que a pessoa digitou junto com ela."""
    return str(ctx.values.get("host") or ctx.config.get("host") or "").strip().lower()


def _method(ctx):
    return str(ctx.config.get("method") or "GET").upper()


def _check(ctx):
    config = ctx.config
    if not _PUBLIC.fullmatch(_host(ctx)) or _host(ctx).split(":")[0].endswith((".internal", ".local", ".localhost")):
        ctx.stop('"host" must be a public name, like api.example.com. No https:// and no path.')
    if not str(config.get("path") or "/").startswith("/"):
        ctx.stop('"path" must start with /, like /v1/orders.')
    if _method(ctx) not in ("GET", "POST"):
        ctx.stop('"method" must be GET or POST: this connector only reads.')
    if config.get("start_from") and not config.get("since_param"):
        ctx.stop('"start_from" needs "since_param": the name of the parameter that asks for what changed.')
    if config.get("start_from") and config.get("since_as") == "id":
        ctx.stop('"start_from" is a day, and this API counts with numbers. Take it out.')
    if config.get("since_as") == "id" and not config.get("since_at"):
        ctx.stop('"since_at" is missing: the field of each item with the number that grows.')
    for place in ("params", "headers"):
        for name in config.get(place) or {}:
            if _SECRET.search(name):  # `config` mora em pipeline.json, que vai para o git
                ctx.stop(f'"{name}" looks like a secret. Put it in the connection, not in "{place}".')
    _check_fields(ctx, config.get("fields") or {})


def _check_fields(ctx, fields):
    for column, field in fields.items():
        if not isinstance(field, dict) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", column):
            ctx.stop(f'"{column}" is not right in "fields". Write it like "order_total": {{"from": "order.total", "type": "money"}}.')
    for path, message, hint in clean.problems(fields):
        ctx.stop(f'"fields" is not right at {path}: {message} {hint}')
    for name in _identity(ctx.config) if fields else ():
        if name not in fields:
            ctx.stop(f'"key" has "{name}", and "fields" has no such column.')


def _identity(config):
    """As colunas que dizem de quem é a linha: uma lista, ou `"id, day"`."""
    key = config.get("key") or []
    return [name.strip() for name in key.split(",")] if isinstance(key, str) else key


def _ask(ctx, since, place, saved, day, short):
    """O corpo, a resposta e o endereço pedido. Sem resposta = essa página não existe: a anterior era a última. `saved`: a página foi guardada
    por outra chamada, quem sabe há dias. `short`: a anterior veio com menos itens do que se pediu, e há API que recusa a que não existe."""
    config, method = _dated(ctx.config, day), _method(ctx)
    url, asked = f"https://{_host(ctx)}{config.get('path') or '/'}", _asked(ctx, config, since, place)
    if config.get("paging") == "next" and place:
        url, asked = place, asked if method == "POST" else {}
    headers = {"accept": "application/json", **{name.lower(): str(value) for name, value in (config.get("headers") or {}).items()}}
    if method == "GET" and asked:
        pairs = {name: str(value).lower() if isinstance(value, bool) else value for name, value in asked.items()}
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(pairs, doseq=True, quote_via=urllib.parse.quote)
    try:
        answer = ctx.http.get(url, headers=headers) if method == "GET" else ctx.http.post(url, json=asked, headers=headers, repeat=True)
        return answer.json(), answer, url
    except HTTPError as error:
        if place and config.get("paging") in ("page", "offset") and (error.status == 404 or short and error.status in (400, 410, 422)):
            return None, None, url
        if error.status in (400, 404, 410, 422) and saved:
            raise _Forgotten from None
        if error.headers.get("x-ratelimit-remaining") == "0" and error.status in (403, 429):
            ctx.retry(f"{_host(ctx)} asked to wait: too many requests.", after=_reset(ctx, error))
        _refused(ctx, error)
    except ValueError:
        ctx.stop(f"{_host(ctx)} did not answer in JSON. It starts with: {answer.text.strip()[:80]}")


def _dated(value, day):
    """Uma cópia em que `{date}`, no caminho, num parâmetro ou no corpo, é o dia."""
    if isinstance(value, dict):
        return {name: _dated(inside, day) for name, inside in value.items()}
    if isinstance(value, list):
        return [_dated(inside, day) for inside in value]
    return value.replace("{date}", day.isoformat()) if isinstance(value, str) else value


def _asked(ctx, config, since, place):
    """Os parâmetros deste pedido: na query de um GET, no corpo de um POST."""
    paging = config.get("paging")
    asked = config.get("params" if _method(ctx) == "GET" else "body") or {}  # já é uma cópia: `_dated` fez outra
    put = asked.__setitem__ if _method(ctx) == "GET" else lambda name, value: _deep(asked, name, value)
    if since is not None and config.get("since_param"):
        put(config["since_param"], _since(config, since))
    if config.get("size_param") and config.get("page_size"):
        put(config["size_param"], _whole(ctx, "page_size", 0))
    if paging == "page":
        put(config.get("page_param") or "page", _whole(ctx, "first_page", 1) if place is None else place)
    elif paging == "offset":
        put(config.get("page_param") or "offset", place or 0)
    elif paging == "cursor" and place is not None:
        put(config.get("page_param") or "cursor", place)
    return asked


def _deep(asked, name, value):
    """`page.after` vira `{"page": {"after": ...}}`."""
    *outer, last = name.split(".")
    for part in outer:
        asked = asked.setdefault(part, {})
    asked[last] = value


def _refused(ctx, error):
    if error.status in (401, 408, 425, 429) or error.status >= 500:  # o motor já sabe: pedir login ou tentar mais tarde
        raise error
    said = re.sub(r"<[^>]*>", " ", error.body[:4000].decode("utf-8", "replace"))
    said = " ".join(str(_message(error.json()) or said).split())[:200]
    ctx.stop(f"{_host(ctx)} answered {error.status} to {_method(ctx)} {ctx.config.get('path') or '/'}" + (f": {said}" if said else "."))


def _reset(ctx, error):
    """Quando o limite volta. Umas APIs dizem a hora, em segundos desde 1970, e outras quanto falta."""
    at = error.headers.get("x-ratelimit-reset", "")
    if error.retry_after is not None or not at.isdecimal():
        return error.retry_after
    return max(0, int(at) - ctx.now) if int(at) > 10 ** 9 else int(at)


def _message(body):
    return clean.pick(body, "error.message | errors[0].message | errors[0].detail | message | detail | error") if isinstance(body, dict) else None


def _whole(ctx, name, default):
    value = ctx.config.get(name, default)
    if not re.fullmatch(r"\d{1,9}", str(value)):
        ctx.stop(f'"{name}" must be a whole number.')
    return int(value)


# As linhas -----------------------------------------------------------------------------------------------------------------------
def _typed(ctx, items, left, why, waited):
    """As linhas com nome e tipo de `config.fields`, sem nenhuma pela metade.

    `left`: identidade → desde quando espera, e o item, em texto, que não deu para ler. Uma versão nova do mesmo item toma o lugar da velha ou
    a tira dali. A identidade é a chave, ou o `id` que quase toda API dá, ou nenhuma.
    """
    fields, key, at = ctx.config.get("fields"), _identity(ctx.config), ctx.config.get("since_at")
    if not fields:
        return items
    rows = []
    for item in items:
        row, missing, _, unread = clean.item(item, fields)
        known = [clean.pick(item, fields[column].get("from") or column) for column in key]
        if not known or None in known:
            known = [] if item.get("id") is None else [item["id"]]
        name = hashlib.sha256(json.dumps(known or item, sort_keys=True, default=str).encode()).hexdigest()[:16]
        left.pop(name, None)
        why.pop(name, None)
        wrong = [f'"{column}" could not be read: {reason}' for column, reason in unread]
        wrong += [f'"{column}" is missing.' for column in [*missing, *key] if row.get(column) is None]
        since, text = waited.get(name, [int(ctx.now)])[0], json.dumps(item, ensure_ascii=False)
        if not wrong:
            rows.append({**row, **({"_changed": str(clean.pick(item, at))} if at else {})})
        elif known:
            left[name] = [since, text]
            why[name] = f'Item "{", ".join(map(str, known))}": {wrong[0]}', 'It waits until it changes in the app, or "fields" does.'
        elif ctx.now - since < WEEK:
            left[name] = [since, text]
            why[name] = f"In one item, {wrong[0]}", 'It waits 7 days for a change in "fields".'
        else:
            ctx.log(f"One item waited 7 days and was left out: {wrong[0]}", "warn")
    if len(left) > WAITING:
        ctx.stop(f'{next(iter(why.values()))[0]} Too many items have a problem to go on. Check "fields".')
    if sum(len(item.encode()) for _, item in left.values()) > SPACE:
        ctx.stop(f'{next(iter(why.values()))[0]} It is too large to wait while the others go on. Fix it in the app, or in "fields".')
    return rows


# A resposta ----------------------------------------------------------------------------------------------------------------------
def _items(ctx, body):
    path = str(ctx.config.get("list") or "").strip()
    found = clean.pick(body, path) if path else body
    if path and found is None and not _has(body, path):
        said = _message(body)
        ctx.stop(f'There is no "{path}" in the answer. ' + (f"The API says: {str(said)[:200]}" if said else f"Lists here: {_lists(body)}."))
    if isinstance(found, dict):
        if not path and _lists(body) != "none":
            ctx.stop(f'Say in "list" where the rows are. Lists here: {_lists(body)}.')
        found = [found]
    if found is not None and not isinstance(found, list):
        ctx.stop(f'"{path}" is not a list.' if path else "The answer is not a list.")
    return [item if isinstance(item, dict) else {"value": item} for item in found or ()]


def _has(body, path):
    """O caminho existe, mesmo vazio: `"data": null` é uma lista sem nada, não um caminho errado."""
    outer, _, last = path.rpartition(".")
    holder = clean.pick(body, outer) if outer else body
    return isinstance(holder, dict) and last in holder


def _lists(body, before=""):
    """`data, data.items`: onde há listas de objetos, para dizer à pessoa o que escrever."""
    found = []
    for name, value in body.items() if isinstance(body, dict) else ():
        if isinstance(value, list) and all(isinstance(item, dict) for item in value):
            found.append(before + name)
        elif isinstance(value, dict) and before.count(".") < 2 and _lists(value) != "none":
            found.append(_lists(value, f"{before}{name}."))
    return ", ".join(found)[:200] or "none"


def _following(ctx, body, answer, url, items, place):
    """Onde está a próxima página, ou None quando esta era a última."""
    config, paging = ctx.config, ctx.config.get("paging")
    if not paging or (config.get("more_at") and not clean.pick(body, config["more_at"])):
        return None
    if paging in ("page", "offset"):
        if not items:  # uma página curta não é a última: muita API manda no máximo 100 a quem pede 250, sem dizer
            return None
        return (place or 0) + len(items) if paging == "offset" else (_whole(ctx, "first_page", 1) if place is None else place) + 1
    at = str(config.get("page_at") or "")
    if at.startswith("item."):  # APIs que pedem "depois deste id"
        return clean.pick(items[-1], at[5:]) if items else None
    found = clean.pick(body, at) if at else _link(answer.headers.get("link", ""))
    return _same_site(ctx, answer, url, str(found)) if found and paging == "next" else found or None


def _link(header):
    """`<https://...?page=2>; rel="next"`"""
    found = re.search(r'<([^>]+)>\s*;[^,]*\brel="?next\b', header)
    return found[1] if found else None


def _same_site(ctx, answer, asked, link):
    """O endereço seguinte vai para o estado do pipeline: sai dele a chave que o login pôs na query. E só vale no mesmo site."""
    parts = urllib.parse.urlsplit(urllib.parse.urljoin(asked, link))
    if parts.netloc.lower().removesuffix(":443") != _host(ctx):
        ctx.stop(f"The next page is at {parts.netloc[:100]}, and this source only talks to {_host(ctx)}.")
    added = _names(answer.url) - _names(asked)
    query = [pair for pair in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if pair[0] not in added]
    return urllib.parse.urlunsplit(("https", _host(ctx), parts.path, urllib.parse.urlencode(query), ""))


def _names(url):
    return {name for name, _ in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True)}


# Desde quando --------------------------------------------------------------------------------------------------------------------
def _start(ctx):
    since = ctx.since()
    return int(since.timestamp()) if since else None


def _newest(ctx, items, newest, began):
    """O maior `since_at` até agora, ou a hora em que esta leitura começou quando os itens não dizem a deles.

    Nunca depois de `began`: um item de uma página já lida pode ter mudado enquanto as outras eram lidas, e a próxima leitura tem que trazê-lo.
    Uma data errada, no futuro, também esconderia tudo o que chegasse até lá.
    """
    at = ctx.config.get("since_at")
    if not ctx.config.get("since_param"):
        return None
    if not at:
        return began
    found = [value for value in (clean.pick(item, at) for item in items) if value is not None]
    if items and not found:
        ctx.stop(f'No item has "{at}", the field in "since_at".')
    if ctx.config.get("since_as") == "id":
        values = [int(value) for value in found]
    else:
        values = [min(_seconds(ctx, value, at), began) for value in found]
    return max(values + ([] if newest is None else [newest]), default=None)


def _seconds(ctx, value, name):
    try:
        return int(clean.time(value, zone="UTC").timestamp())  # sem fuso é UTC: `OVERLAP` cobre um erro pequeno
    except (ValueError, TypeError, AttributeError, OverflowError):
        ctx.stop(f'"{name}" is not a time Racky can read: {str(value)[:40]}.')


def _since(config, since):
    how = config.get("since_as") or "iso"
    if how == "id":
        return since
    at = dt.datetime.fromtimestamp(since - (86400 if how == "date" else OVERLAP), dt.timezone.utc)  # o dia deles pode ser em outro fuso
    if how in ("seconds", "ms"):
        return int(at.timestamp()) * (1000 if how == "ms" else 1)
    return at.date().isoformat() if how == "date" else at.strftime("%Y-%m-%dT%H:%M:%SZ")
