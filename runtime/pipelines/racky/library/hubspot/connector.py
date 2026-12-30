"""HubSpot: contatos, empresas e negócios.

A busca não passa de 10.000 registros. Por isso ela anda pelos ids: cada página é uma busca nova, do último id visto em diante. O que foi
apagado some dela e fica 90 dias numa lista à parte. O webhook só diz qual registro mudou: quem diz como ele ficou é uma leitura.
"""

import hashlib
import re
from decimal import Decimal

from racky import clean
from racky.http import HTTPError

API = "https://api.hubapi.com"
VERSION = "2026-09"
PAGE = 200     # o máximo da busca
READ = 100     # o máximo das outras leituras
OVERLAP = 300  # segundos: a busca demora um pouco para mostrar o que mudou, então os últimos minutos são relidos na próxima vez
PROPERTIES = {
    "contacts": "email firstname lastname phone mobilephone company jobtitle lifecyclestage hs_lead_status hs_analytics_source "
                "city state country hubspot_owner_id createdate lastmodifieddate hs_merged_object_ids".split(),
    "companies": "name domain phone industry numberofemployees annualrevenue lifecyclestage city state country hs_parent_company_id "
                 "hubspot_owner_id createdate hs_lastmodifieddate hs_merged_object_ids".split(),
    "deals": "dealname amount deal_currency_code amount_in_home_currency pipeline dealstage hs_deal_stage_probability dealtype "
             "closedate hs_is_closed hs_is_closed_won closed_lost_reason hubspot_owner_id createdate hs_lastmodifieddate "
             "hs_merged_object_ids".split(),
}
CHANGED = {"contacts": "lastmodifieddate", "companies": "hs_lastmodifieddate", "deals": "hs_lastmodifieddate"}
NUMBERS = ("amount", "amount_in_home_currency", "hs_deal_stage_probability")
COMPANY = {"contacts": 1, "deals": 5}  # o código da ligação de cada um com a empresa principal
TABLES = {"contact": "contacts", "0-1": "contacts", "company": "companies", "0-2": "companies", "deal": "deals", "0-3": "deals"}
IDS = ("objectId", "fromObjectId", "primaryObjectId", "newObjectId")  # onde um aviso pode trazer o id de um registro
GONE = ("deletion", "privacyDeletion", "merge")  # depois de um destes o id pode não existir mais


def fetch(ctx):
    ctx.cursor = dict(ctx.cursor or {})
    tables = [table for table in PROPERTIES if table in ctx.tables]
    names = _names(ctx) if "deals" in tables else {}
    mark = hashlib.sha256(repr(names).encode()).hexdigest()
    if ctx.cursor.get("names") != mark:  # uma etapa mudou de nome: os negócios já lidos também têm de mudar
        ctx.cursor = {**ctx.cursor, "names": mark, "deals": None}
    for table in tables:
        yield from _changed(ctx, table, names)
    for table in tables:
        yield from _archived(ctx, table)


def _changed(ctx, table, names):
    """Uma volta por tudo que mudou, do menor id ao maior. O que mudar no meio dela entra na próxima, que conta de quando esta começou."""
    place, more = {"id": "0", "next": int(ctx.now - OVERLAP) * 1000, **(ctx.cursor.get(table) or {"since": _since(ctx)})}, True
    while more and not ctx.hurry():
        filters = [{"propertyName": "hs_object_id", "operator": "GT", "value": place["id"]}]
        if place["since"]:
            filters.append({"propertyName": CHANGED[table], "operator": "GTE", "value": str(place["since"])})
        page = _ask(ctx, "POST", f"/crm/objects/{VERSION}/{table}/search", json={
            "filterGroups": [{"filters": filters}], "sorts": [{"propertyName": "hs_object_id", "direction": "ASCENDING"}],
            "properties": PROPERTIES[table], "limit": PAGE})
        found, more = page["results"], "paging" in page
        place = {**place, "id": found[-1]["id"]} if more else {"since": place["next"]}
        ctx.cursor = {**ctx.cursor, table: place}
        yield {table: _whole(ctx, table, found, names)}


def _archived(ctx, table):
    """A lista do que foi apagado não tem ordem nem filtro: é lida inteira, uma vez por dia."""
    today, key = int(ctx.now // 86400), f"archived {table}"
    place = ctx.cursor.get(key) or {}
    while place.get("day") != today and not ctx.hurry():
        page = _ask(ctx, "GET", f"/crm/objects/{VERSION}/{table}", params={"archived": "true", "limit": READ, "after": place.get("after")})
        after = clean.pick(page, "paging.next.after")
        place = {"after": after} if after else {"day": today}
        ctx.cursor = {**ctx.cursor, key: place}
        yield {table: [{"id": one["id"], "_deleted": True} for one in page["results"]]}


def rows(ctx, event):
    """Os avisos repetem e chegam fora de ordem, então cada registro é lido como está agora. Só sai o que o HubSpot não acha mais."""
    asked, gone = {}, set()
    for one in event.body:
        kind, _, what = clean.pick(one, "subscriptionType | eventType", "").partition(".")
        table = TABLES.get(clean.pick(one, "objectTypeId | fromObjectTypeId", kind))
        if table in ctx.tables:
            ids = {str(id) for id in (*map(one.get, IDS), *(one.get("mergedObjectIds") or ())) if id}
            asked.setdefault(table, set()).update(ids)
            gone |= {(table, id) for id in ids if what in GONE}
    names = _names(ctx) if "deals" in asked else {}
    made = {}
    for table, ids in asked.items():
        found = _read(ctx, table, sorted(ids))
        lost = ids - {one["id"] for one in found}  # pedir um id que foi juntado a outro traz o registro que ficou, com o id dele
        made[table] = _whole(ctx, table, found, names) + [{"id": id, "_deleted": True} for id in sorted(lost) if (table, id) in gone]
    return made


def test(ctx):
    """Nem toda chave pode ler o nome da conta, mas até a recusa prova que ela vale."""
    said = ctx.http.get(f"{API}/account-info/{VERSION}/details", ok=(200, 403)).json()
    return {"account": clean.pick(said, "portalName") or f"HubSpot {said.get('portalId', '')}".strip()}


# Peças ---------------------------------------------------------------------------------------------------------------------------


def _read(ctx, table, ids):
    found = {}
    for at in range(0, len(ids), READ):
        asked = {"properties": PROPERTIES[table], "inputs": [{"id": id} for id in ids[at:at + READ]]}
        found |= {one["id"]: one for one in _ask(ctx, "POST", f"/crm/objects/{VERSION}/{table}/batch/read", json=asked)["results"]}
    return list(found.values())


def _whole(ctx, table, found, names):
    """Os registros, com o que o HubSpot guarda fora deles, e a saída de cada um que foi juntado a outro."""
    merged = [{"id": id, "_deleted": True} for one in found
              for id in re.findall(r"\d+", one["properties"].get("hs_merged_object_ids") or "") if id != one["id"]]
    if table in COMPANY and found:
        company = _company(ctx, table, found)
        found = [{**one, "company_id": company.get(one["id"])} for one in found]
    if table == "deals":
        found = [_deal(one, names) for one in found]
    return found + merged


def _company(ctx, table, found):
    """A empresa de um contato ou de um negócio não é um campo dele: é uma ligação, e pode haver várias. Vale a principal."""
    asked = {"inputs": [{"id": one["id"]} for one in found]}
    links = _ask(ctx, "POST", f"/crm/associations/{VERSION}/{table}/companies/batch/read", json=asked)["results"]
    return {link["from"]["id"]: to["toObjectId"] for link in links for to in link["to"] for kind in to["associationTypes"]
            if kind["category"] == "HUBSPOT_DEFINED" and kind["typeId"] == COMPANY[table]}


def _deal(one, names):
    """O negócio só traz o código do funil e o da etapa. E 30% chega como 0.299999999999999988897769753748434595763683319091796875, que não
    cabe em banco nenhum: é o rastro das contas que o HubSpot faz."""
    own = one["properties"]
    short = {name: str(round(Decimal(own[name]), 6)) for name in NUMBERS if own.get(name)}
    return {**one, "properties": {**own, **short}, "names": {what: known.get(own.get(what)) for what, known in names.items()}}


def _names(ctx):
    found = _ask(ctx, "GET", f"/crm/pipelines/{VERSION}/deals")["results"]
    return {"pipeline": {one["id"]: one["label"] for one in found},
            "dealstage": {step["id"]: step["label"] for one in found for step in one["stages"]}}


def _ask(ctx, method, path, **more):
    """Tudo aqui só lê, então toda pergunta pode ser repetida."""
    try:
        return ctx.http.request(method, API + path, repeat=True, **more).json()
    except HTTPError as error:
        said = error.json() or {}
        if said.get("policyName") == "DAILY":
            ctx.retry("HubSpot's daily limit is used up.", after=3600)
        if error.status in (423, 477):  # coisa demais em pouco tempo; ou a conta está mudando de lugar, e ele diz quanto falta
            ctx.retry("HubSpot is busy with this account.", after=error.retry_after)
        if error.status in (400, 403, 404):
            ctx.stop(f"HubSpot refused: {said.get('message') or error}{_needs(ctx) if error.status == 403 else ''}")
        raise


def _needs(ctx):
    """A empresa principal de um contato ou de um negócio também pede o acesso às empresas."""
    *some, last = [f"crm.objects.{table}.read" for table in PROPERTIES if table in ctx.tables or table == "companies"]
    return f" The key needs {', '.join(some)}{' and ' if some else ''}{last}."


def _since(ctx):
    since = ctx.since()
    return int(since.timestamp()) * 1000 if since else None
