"""Mixpanel: eventos crus, dia por dia, e os perfis das pessoas.

O evento de um celular sem sinal chega até 5 dias depois, com a data antiga. Por isso um dia só fecha 5 dias depois de acabar: até lá ele
é relido, e `mp_processing_time_ms` (a hora em que a Mixpanel recebeu) diz quais linhas já entregamos. A exportação aceita 60 pedidos por
hora e por projeto; usamos no máximo `HOURLY`, para não travar quem mais exporta dele.
O id da pessoa fica fora da chave do evento: a Mixpanel o troca depois, quando descobre que dois ids são a mesma pessoa.

`round`, no cursor, é quando começou a volta que o tempo cortou: a chamada seguinte continua, sem reler o que acabou de entregar.
"""

import datetime as dt
import hashlib
import io
import json
import time
import zoneinfo

from racky.http import HTTPError, Unreachable

HOSTS = {"us": ("https://data.mixpanel.com", "https://mixpanel.com"), "eu": ("https://data-eu.mixpanel.com", "https://eu.mixpanel.com"),
         "in": ("https://data-in.mixpanel.com", "https://in.mixpanel.com")}
FIRST = "7d"              # na primeira vez, sem `start_from`
LATE = 5                  # dias em que um evento ainda pode chegar
AGAIN = 6 * 3600          # de quanto em quanto tempo os dias atrasados são relidos (hoje e ontem, sempre)
MARGIN = 15 * 60 * 1000   # ms: a hora de chegada não é estritamente crescente entre as máquinas deles
HOUR = 3600
HOURLY = 45
SPAN = 31                 # dias já fechados num pedido só
PART = 16 * 1024 * 1024   # bytes: o tamanho de resposta que se procura ao juntar dias
PAGE = 1000
DAY = dt.timedelta(days=1)


def fetch(ctx):
    cursor = ctx.cursor = dict(ctx.cursor or {})
    if ctx.now - cursor.get("round", 0) > HOUR:  # hoje não espera mais que isso por um passado longo
        cursor["round"] = int(ctx.now)
    if "events" in ctx.tables:
        yield from _events(ctx)
    if "people" in ctx.tables and not ctx.hurry():
        yield from _people(ctx)
    if not ctx.hurry():
        del cursor["round"]
        yield {}


def test(ctx):
    """Pede um evento de ontem: prova de uma vez a senha, o projeto, a região e se o plano deixa exportar."""
    yesterday = (_today(ctx) - DAY).isoformat()
    _export(ctx, {"from_date": yesterday, "to_date": yesterday, "limit": 1})
    return {"account": f"Project {_project(ctx)}"}


# Eventos -------------------------------------------------------------------------------------------------------------------------
def _events(ctx):
    cursor, zone, today, began = ctx.cursor, _zone(ctx), _today(ctx), time.monotonic()
    first = dt.date.fromisoformat(cursor["day"]) if cursor.get("day") else min(ctx.since(FIRST).astimezone(zone).date(), today)
    marks, span = dict(cursor.get("marks") or {}), 1  # dia aberto → [maior hora de chegada vista, quando foi lido]
    while days := _due(first, marks, today, cursor["round"], span):
        now = max(int(ctx.now + time.monotonic() - began), cursor["round"])
        asked = [at for at in cursor.get("asked") or () if at > now - HOUR]
        if len(asked) >= HOURLY:
            return _wait(ctx, asked[-1] + HOUR - now)
        cursor["asked"] = [*asked, now]
        body = _export(ctx, {"from_date": days[0].isoformat(), "to_date": days[-1].isoformat(), **_chosen(ctx)})
        if body is None and len(days) > 1:
            span = 1
            continue
        if body is None:
            ctx.stop('One day of events is too large to read at once. Say which events to bring in "Only these events".')
        mark = newest = (marks.get(days[0].isoformat()) or (0, 0))[0]
        rows = []
        for row in _lines(body, zone):
            arrived = row["properties"].get("mp_processing_time_ms") or 0
            newest = max(newest, arrived)
            if arrived and arrived <= mark - MARGIN:
                continue
            rows.append(row)
            if len(rows) == PAGE:  # a posição não anda no meio: se cair aqui, estes dias são relidos inteiros
                yield {"events": rows}
                rows = []
        marks |= {day.isoformat(): [newest, now] for day in days}
        while _closed(first, marks, zone):
            del marks[first.isoformat()]
            first += DAY
        cursor |= {"day": first.isoformat(), "marks": dict(marks)}
        yield {"events": rows}
        if ctx.hurry():
            return
        span = min(span * 2, SPAN) if len(body) < PART / 2 else max(1, span // 2) if len(body) > PART else span


def _due(first, marks, today, begun, span):
    """Os próximos dias a pedir, ou nada: a volta acabou. Hoje e ontem vêm antes, para um passado longo não atrasar o presente. Um dia que ainda
    recebe evento vem sozinho, porque a marca é dele; os que já fecharam e nunca foram lidos vêm juntos, até `span`."""
    def read(day):
        return (marks.get(day.isoformat()) or (0, 0))[1]
    for day in (today, today - DAY):
        if day >= first and read(day) < begun:
            return [day]
    day = next((first + DAY * n for n in range((today - first).days - 1) if begun - read(first + DAY * n) >= AGAIN), None)
    if day is None:
        return []
    days = [day]
    while len(days) < span and days[-1] < today - DAY * (LATE + 1) and not read(day) and not read(days[-1] + DAY):
        days.append(days[-1] + DAY)
    return days


def _closed(day, marks, zone):
    """Já foi lido depois do prazo em que ainda chegava evento dele."""
    end = dt.datetime.combine(day + DAY * (LATE + 1), dt.time(), zone).timestamp()
    return (marks.get(day.isoformat()) or (0, 0))[1] > end


def _wait(ctx, seconds):
    """Ao vivo o resto vem nas próximas leituras. Uma corrida espera: sem o resto, ela entregaria um buraco como se fosse tudo."""
    said = "Mixpanel accepts 60 exports an hour from a project. There is more to read, and it comes when the hour is over."
    if ctx.run is not None:
        ctx.retry(said, seconds)
    ctx.log(said)


def _chosen(ctx):
    names = _list(ctx.config.get("events"))
    return {"event": json.dumps(names, ensure_ascii=False)} if names else {}


def _export(ctx, params):
    """Nada: a resposta não cabe na memória."""
    try:
        body = ctx.http.get(f"{_host(ctx, 0)}/api/2.0/export", params={"project_id": _project(ctx), **params}, timeout=300).body
        _whole(ctx, body)
        return body
    except HTTPError as error:
        _explain(ctx, error)
    except Unreachable as error:
        if "larger than" not in error.reason:
            raise
    return None


def _whole(ctx, body):
    """A Mixpanel responde 200 antes de ler os eventos. Quando para no meio, escreve `terminated early` no lugar do próximo."""
    end = len(body.rstrip())
    try:
        json.loads(body[body.rfind(b"\n", 0, end) + 1:end] or b"{}")
    except ValueError:
        ctx.retry("Mixpanel ended the answer before the end." if body.startswith(b"{") else
                  "Mixpanel sent no events. The project has none yet, or the data region in the connection is another one.")


def _lines(body, zone):
    """Projeto de antes de 2023 grava a hora no fuso dele como se fosse UTC: `at` é a hora de verdade."""
    for line in io.BytesIO(body):
        if not line.strip():
            continue
        row = json.loads(line)
        properties = row.setdefault("properties", {})
        at = properties.get("time")
        if at is not None and zone is not dt.timezone.utc:
            at = int(dt.datetime.fromtimestamp(at, dt.timezone.utc).replace(tzinfo=zone).timestamp())
        yield {**row, "at": at, "id": properties.get("$insert_id") or hashlib.sha256(line.strip()).hexdigest()[:32]}


# Pessoas -------------------------------------------------------------------------------------------------------------------------
def _people(ctx):
    """Todos os perfis uma vez por dia: a Mixpanel não documenta como pedir só os que mudaram."""
    today, cursor = _today(ctx).isoformat(), ctx.cursor
    place = cursor.get("people") or {}
    if place.get("day") == today:
        return
    while True:
        form = {"session_id": place["session"], "page": place["page"]} if "session" in place else {}
        try:
            answer = ctx.http.post(f"{_host(ctx, 1)}/api/query/engage", params={"project_id": _project(ctx)}, form=form, repeat=True,
                                   timeout=120).json()
        except HTTPError as error:
            if error.status == 400 and form:  # a sessão venceu enquanto esperávamos: começa de novo
                place = {}
                continue
            _explain(ctx, error)
        people = answer.get("results") or []
        last = len(people) < (answer.get("page_size") or 1000)
        place = {"day": today} if last else {"session": answer["session_id"], "page": answer["page"] + 1}
        cursor["people"] = place
        yield {"people": people}
        if last or ctx.hurry():
            return


# Conexão -------------------------------------------------------------------------------------------------------------------------
def _explain(ctx, error):
    found = error.json()
    said = found.get("error") if isinstance(found, dict) else error.body[:300].decode("utf-8", "replace")
    said = " ".join(str(said or error).split())[:200].rstrip(".")
    if error.status == 401:
        ctx.sign_in("Mixpanel did not accept this service account. It may have expired, or the data region is another one.")
    if error.status == 403:
        ctx.stop(f"This service account cannot read project {_project(ctx)}. Give it access in Project settings, Service Accounts.")
    if error.status == 400 and "to_date" in said:
        ctx.stop(f"Mixpanel says: {said}. A project created before 2023 needs its time zone in the connection.")
    if error.status in (400, 402, 404):
        ctx.stop(f"Mixpanel says: {said}.")
    raise error


def _of_connection(ctx, name):
    return str(ctx.values.get(name) or ctx.config.get(name) or "").strip()


def _host(ctx, which):
    region = _of_connection(ctx, "region").lower() or "us"
    if region not in HOSTS:
        ctx.stop(f'The data region is "{region[:20]}". Use us, eu or in.')
    return HOSTS[region][which]


def _project(ctx):
    project = _of_connection(ctx, "project")
    if not project.isdigit():
        ctx.stop("The project ID is missing. It is the number in Mixpanel, Project settings, Overview.")
    return project


def _zone(ctx):
    """O do projeto, que a Mixpanel usou para gravar a hora e corta os dias por ele. Não é escolha: o do pipeline daria a hora errada."""
    name = _of_connection(ctx, "zone")
    if name in ("", "UTC"):
        return dt.timezone.utc
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        ctx.stop(f'"{name[:40]}" is not a time zone. Use a name like America/Sao_Paulo.')


def _today(ctx):
    return dt.datetime.fromtimestamp(ctx.now, _zone(ctx)).date()


def _list(raw):
    return [str(one).strip() for one in (raw if isinstance(raw, list) else str(raw or "").split(",")) if str(one).strip()]
