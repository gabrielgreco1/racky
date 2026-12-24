"""LinkedIn Ads: as campanhas e o resultado de cada uma por dia.

As conversões de um dia ainda mudam semanas depois (quem viu o anúncio hoje pode comprar no mês que vem), então os últimos `OVERLAP` dias
são relidos sempre. As datas são em UTC. A resposta das estatísticas não tem páginas e corta em 15 mil linhas sem avisar: cheia, o período
é partido ao meio. Os parênteses e vírgulas da consulta não podem ser codificados, por isso o endereço é montado aqui e não em `params`.

Uma volta passa por todas as contas, da de menor número em diante. `round`, no cursor, diz onde ela está quando o tempo acaba no meio: a
chamada seguinte continua dali, sem repetir nada. `days` diz em que dia cada conta começou a ser lida da última vez.
"""

import datetime as dt
import re
import urllib.parse

from racky.http import HTTPError

API = "https://api.linkedin.com/rest"
VERSION = "202611"  # cada versão mensal vale pelo menos um ano
FIRST = 30          # dias na primeira vez, sem `start_from`
OVERLAP = 30
SPAN = 90           # dias por pedido
MOST = 15_000
DAY = dt.timedelta(days=1)
STATUS = "ACTIVE,PAUSED,ARCHIVED,COMPLETED,CANCELED,DRAFT,PENDING_DELETION,REMOVED"
FIELDS = ("dateRange,pivotValues,impressions,clicks,landingPageClicks,costInLocalCurrency,costInUsd,externalWebsiteConversions,"
          "externalWebsitePostClickConversions,externalWebsitePostViewConversions,conversionValueInLocalCurrency,oneClickLeads,"
          "oneClickLeadFormOpens,totalEngagements,reactions,comments,shares,follows,videoViews,videoCompletions")  # 20 é o máximo


class _Refused(Exception):
    """A LinkedIn não deixa ler isto, e perguntar de novo dá na mesma."""


def fetch(ctx):
    bring = _list(ctx.config.get("bring")) or ["campaigns", "daily_results"]
    if set(bring) - {"campaigns", "daily_results"}:
        ctx.stop('"bring" takes campaigns, daily_results or both.')
    cursor = ctx.cursor = {"round": {}, **(ctx.cursor or {})}
    for account in _accounts(ctx):
        place = cursor["round"]
        if account["id"] < place.get("next", 0):
            continue
        good, refused = place.get("good", False), place.get("refused") or []
        try:
            whole = yield from _account(ctx, bring, account)
            good = True
        except _Refused as error:  # as outras contas seguem
            whole, refused = True, [*refused, str(error)]
        if whole:
            cursor["round"] = {"next": account["id"] + 1, "good": good, "refused": refused}
            yield {}
        if not whole or ctx.hurry():
            return
    place = cursor.pop("round")
    yield {}
    if place.get("refused"):
        _report(ctx, place["refused"], place["good"])


def test(ctx):
    account = _visible(ctx)[0]
    return {"account": account.get("name") or str(account["id"])}


def _report(ctx, refused, good):
    """Uma corrida parada não levaria ao destino o que as outras contas trouxeram: ela só para quando nenhuma deixou ler."""
    said = refused[0] + (f" {len(refused) - 1} more ad accounts could not be read." if len(refused) > 1 else "")
    if ctx.run is None or not good:
        ctx.stop(said)
    ctx.log(said, "warn")


def _accounts(ctx):
    """Da de menor número em diante: as que a pessoa escolheu, só com o número, ou todas as que este login vê."""
    wanted = [re.search(r"(?:accounts/|sponsoredAccount:|^)(\d+)", one) for one in _list(ctx.config.get("account"))]
    if not all(wanted):
        ctx.stop('"account" must be the number in the address of Campaign Manager, like 502840441.')
    return [{"id": id} for id in sorted({int(found[1]) for found in wanted})] or _visible(ctx)


def _visible(ctx):
    try:
        found = [one for page in _pages(ctx, "/adAccounts?q=search", "the ad accounts") for one in page]
    except _Refused as error:
        ctx.stop(str(error))
    if not found:
        ctx.stop("This LinkedIn sign-in has no ad account. Ask for a role on the account in Campaign Manager.")
    return sorted(found, key=lambda account: account["id"])


def _account(ctx, bring, account):
    """Uma conta. Devolve falso quando o tempo acabou no meio dela: `round` diz em que dia continuar."""
    id, cursor, today = account["id"], ctx.cursor, dt.datetime.fromtimestamp(ctx.now, dt.timezone.utc).date()
    place, days = cursor["round"], cursor.get("days") or {}
    if "name" not in account:
        account = _get(ctx, f"/adAccounts/{id}", f"ad account {id}")
    middle = place.get("next") == id and "day" in place
    if "campaigns" in bring and not middle:
        path = f"/adAccounts/{id}/adCampaigns?q=search&search=(status:(values:List({STATUS})))"
        for page in _pages(ctx, path, f"ad account {id}"):
            yield {"campaigns": [{**one, "group": _number(one.get("campaignGroup")), "ad_account": _short(account)} for one in page]}
    if "daily_results" not in bring:
        return True
    began = place["began"] if middle else today.isoformat()
    if middle:
        start = dt.date.fromisoformat(place["day"])
    else:  # o que ainda podia mudar na última leitura é lido de novo
        start = dt.date.fromisoformat(days[str(id)]) - DAY * OVERLAP if str(id) in days else _start(ctx, today)
    while start <= today:
        end = min(start + DAY * (SPAN - 1), today)
        for until, elements in _days(ctx, account, start, end):
            cursor["round"] = {**place, "next": id, "day": (until + DAY).isoformat(), "began": began}
            yield {"daily_results": [_result(account, element) for element in elements]}
            if ctx.hurry():
                return False
        start = end + DAY
    cursor["days"] = {**days, str(id): began}
    return True


def _days(ctx, account, start, end):
    dates = ",".join(f"{name}:(year:{day.year},month:{day.month},day:{day.day})" for name, day in (("start", start), ("end", end)))
    path = (f"/adAnalytics?q=analytics&pivot=CAMPAIGN&timeGranularity=DAILY&dateRange=({dates})"
            f"&accounts=List(urn%3Ali%3AsponsoredAccount%3A{account['id']})&fields={FIELDS}")
    elements = _get(ctx, path, f"ad account {account['id']}").get("elements") or []
    if len(elements) < MOST:
        yield end, elements
    elif start == end:
        ctx.stop(f"Ad account {account['id']} has more than 15,000 campaigns with results on {start}, and LinkedIn does not send the rest.")
    else:
        middle = start + DAY * ((end - start).days // 2)
        yield from _days(ctx, account, start, middle)
        yield from _days(ctx, account, middle + DAY, end)


def _result(account, element):
    day = element["dateRange"]["start"]
    return {**element, "day": f"{day['year']:04}-{day['month']:02}-{day['day']:02}", "campaign": _number(element["pivotValues"][0]),
            "ad_account": _short(account)}


# LinkedIn ------------------------------------------------------------------------------------------------------------------------
def _pages(ctx, path, what):
    token = ""
    while True:
        found = _get(ctx, f"{path}&pageSize=500" + (f"&pageToken={urllib.parse.quote(token, safe='')}" if token else ""), what)
        yield found.get("elements") or []
        token = (found.get("metadata") or {}).get("nextPageToken")
        if not token:
            return


def _get(ctx, path, what):
    try:
        return ctx.http.get(API + path, headers={"linkedin-version": VERSION, "x-restli-protocol-version": "2.0.0"}, timeout=60).json()
    except HTTPError as error:
        said = error.json() if isinstance(error.json(), dict) else {}
        said = " ".join(str(said.get("message") or error).split())[:200].rstrip(".")
        if error.status == 403:
            raise _Refused(f"LinkedIn did not let this sign-in read {what}. The app needs the Advertising API product approved by LinkedIn, "
                           f"and you need a role on the ad account. LinkedIn says: {said}.") from None
        if error.status == 426:
            ctx.stop(f"LinkedIn retired version {VERSION} of its API. This connector needs a newer one.")
        if error.status == 429:  # o limite é por dia e zera à meia-noite UTC; os primeiros podem ser só um pico
            ctx.retry("LinkedIn asked to wait: too many requests today.", 300 if ctx.attempt < 4 else 86400 - ctx.now % 86400 + 60)
        if error.status in (400, 404):
            raise _Refused(f"LinkedIn did not accept the request for {what}: {said}.") from None
        raise


def _number(urn):
    """`urn:li:sponsoredCampaign:123` é a mesma campanha que `"id": 123`."""
    return str(urn).rpartition(":")[2] if urn else None


def _short(account):
    return {name: account.get(name) for name in ("id", "name", "currency")}


def _start(ctx, today):
    asked = str(ctx.config.get("start_from") or "").strip()
    try:
        return dt.date.fromisoformat(asked) if asked else today - DAY * FIRST
    except ValueError:
        ctx.stop(f'"start_from" must be a date like 2026-01-01, not "{asked[:40]}".')


def _list(raw):
    return [str(one).strip() for one in (raw if isinstance(raw, list) else str(raw or "").split(",")) if str(one).strip()]
