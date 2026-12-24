"""Câmbio do dia pela Frankfurter (código aberto, sem chave, sem cota, uso comercial livre): 133 bancos centrais num endereço só.

Sem `bank` a taxa é a média dos bancos, com linha todo dia, até no fim de semana. Com `bank` é a taxa oficial daquele banco, sem mexer, e só
nos dias em que ele publica: é a que serve para imposto e contabilidade.
"""

import datetime as dt
import re

from racky.http import HTTPError

URL = "https://api.frankfurter.dev/v2"
FIRST = 7      # dias na primeira vez, sem `start_from`: sempre pega um dia útil
OVERLAP = 5    # as últimas taxas ainda mudam por 1 ou 2 dias úteis: relê sempre
SPAN = 366     # dias por pedido


def fetch(ctx):
    base, *more = _codes(ctx, "base")
    if more:
        ctx.stop('"base" is one currency. Put the others in "currencies".')
    wanted = _codes(ctx, "currencies")
    bank = str(ctx.config.get("bank") or "").strip().lower()
    today = dt.datetime.fromtimestamp(ctx.now, dt.timezone.utc).date()
    cursor = ctx.cursor = dict(ctx.cursor or {})  # last: a última taxa que veio. next: de onde continuar um passado longo
    start, seen = _start(ctx, today), set()
    while start <= today:
        end = min(start + dt.timedelta(days=SPAN - 1), today)
        rows = _rates(ctx, bank, {"from": start.isoformat(), "to": end.isoformat(), "base": base, "quotes": ",".join(wanted)})
        seen |= {row["quote"] for row in rows}
        cursor["last"] = max([row["date"] for row in rows] + [cursor.get("last", "")])
        start = end + dt.timedelta(days=1)
        cursor["next"] = start.isoformat()
        if start > today:
            del cursor["next"]
        yield {"rates": rows}
        if start <= today and ctx.hurry():
            return
    missing = ", ".join(code for code in wanted if code not in seen)
    if missing:  # moeda que o banco não tem volta vazia, sem erro nenhum: quem pediu precisa saber
        ctx.stop(f'The bank "{bank}" has no rate for {missing}. Take it out of the list or leave the bank empty.' if bank else
                 f"No central bank has a rate for {missing} now. Take it out of the list.")


def _rates(ctx, bank, params):
    if not re.fullmatch(r"[a-z0-9_.-]{0,40}", bank):
        ctx.stop(f'"{bank[:40]}" is not the key of a central bank. The keys are in https://api.frankfurter.dev/v2/providers')
    try:
        return ctx.http.get(f"{URL}/providers/{bank}/rates" if bank else f"{URL}/rates", params=params).json() or []
    except HTTPError as error:
        if error.status == 404 and bank:
            ctx.stop(f'There is no central bank with the key "{bank}". The keys are in https://api.frankfurter.dev/v2/providers')
        if error.status == 422:  # {"status": 422, "message": "invalid currency: XXQ"}
            ctx.stop(f"The rates service did not accept this: {(error.json() or {}).get('message') or 'invalid request'}.")
        raise


def _start(ctx, today):
    if "next" in ctx.cursor:
        return dt.date.fromisoformat(ctx.cursor["next"])
    if ctx.cursor.get("last"):
        return dt.date.fromisoformat(ctx.cursor["last"]) - dt.timedelta(days=OVERLAP)
    asked = str(ctx.config.get("start_from") or "").strip()
    try:
        start = dt.date.fromisoformat(asked) if asked else today - dt.timedelta(days=FIRST)
    except ValueError:
        ctx.stop(f'"start_from" must be a date like 2026-01-01, not "{asked[:40]}".')
    if start > today:
        ctx.stop(f'"start_from" is {asked}, which has not come yet.')
    return start


def _codes(ctx, name):
    """`"BRL, EUR"` ou `["BRL", "EUR"]`."""
    raw = ctx.config.get(name) or ""
    found = [str(code).strip().upper() for code in (raw if isinstance(raw, list) else re.split(r"[,;\s]+", str(raw))) if str(code).strip()]
    bad = next((code for code in found if not re.fullmatch(r"[A-Z]{3}", code)), None)
    if bad or not found:
        ctx.stop(f'"{name}" needs currency codes of three letters, like USD.' + (f' "{bad[:20]}" is not one.' if bad else ""))
    return list(dict.fromkeys(found))
