"""O limite de gasto do Google: quando o Cloud Run do projeto passa do valor num mês, o próprio Google o para até o mês seguinte.

É um por projeto, e vale para todos os pipelines dele: um pipeline novo pode aumentar o nosso. Se o projeto tem outro sistema no Cloud Run,
parar tudo seria pior que gastar: aí o orçamento só avisa por e-mail. O `gcloud` estável não sabe pôr o limite, então este é o único recurso
criado por HTTP. O freio que age na hora é o nosso, em `brake.py`: o do Google olha uma estimativa do gasto, com atraso.
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from racky.places.base import Item
from racky.places.gcp.api import Google, Refused
from racky.places.gcp.look import MANAGED, PIPELINE, marks, pages
from racky.places.gcp.session import Ask, Session

FILE = "spending-limit.json"  # em `Plan.files`: o pedido inteiro
_RUN = "services/152E-C115-5142"  # o Cloud Run, na tabela de preços do Google
_LEAST = 10  # dólares por mês
_RIGHTS = ("billing.resourcebudgets.read", "billing.resourcebudgets.write", "billing.resourcebudgets.configureSpendCap")
_MANY = "It counts every pipeline in this project"


@dataclass(frozen=True, slots=True)
class Limit:
    item: Item | None = None
    warning: str = ""
    ask: Ask | None = None  # o pedido que falta; None quando já está certo ou não dá
    body: str = ""


def limit(google: Google, names: Mapping[str, str], billing: str, on: Collection[str], pipeline: str, dollars: float) -> Limit:
    """`billing` é a conta que paga (billingAccounts/...) e `dollars` quanto o Cloud Run deste pipeline gasta num mês cheio."""
    given = google.call("projects", "POST", f"projects/{names['project']}:testIamPermissions", json={"permissions": list(_RIGHTS)}).json()
    money = _money(google, billing) if set(_RIGHTS) <= set(given.get("permissions", ())) else None
    if money is None:
        return Limit(warning="Racky cannot set a spending limit in Google: your sign-in does not reach the billing of this project. "
                             "What still holds is the most runs a day.")
    currency, rate = money
    pipelines, alone = _neighbors(google, names["project"], on)
    there = _there(google, names, billing, alone) if "billingbudgets" in on else None
    needed = _round(max(_LEAST, dollars) * rate * len(pipelines | {pipeline}))
    price = {"specifiedAmount": {"currencyCode": currency, "units": str(needed)}}
    if there is None:
        return Limit(_item(currency, needed, _about(alone), "create"), "", Ask("POST", f"{billing}/budgets", FILE),
                     _text(_body(names, alone) | {"amount": price}))
    amount = _amount(there)
    if amount == 0 or amount >= 0.8 * needed:  # 0 é um orçamento sem valor fixo, da pessoa. A folga é pelo câmbio, que muda todo dia
        return Limit(_item(currency, amount, _about(alone), "keep"))
    if there.get("displayName") == _title(names, alone) and not _held(there):
        return Limit(_item(currency, needed, _about(alone), "update"), "", Ask("PATCH", f"{there['name']}?updateMask=amount", FILE),
                     _text({"amount": price}))
    return Limit(_item(currency, amount, _about(alone), "keep"),
                 f"The spending limit of this project is {currency} {amount:,} a month. With this pipeline it may be too low: {needed:,} is safer.")


def apply(session: Session, google: Google, names: Mapping[str, str], billing: str, ask: Ask, body: str) -> None:
    """Se já há um, fica aquele: duas pessoas podem ter planejado ao mesmo tempo."""
    if ask.method != "POST" or _there(google, names, billing, "spendCap" in json.loads(body)) is None:
        session.send(google, ask, body)


def removal(google: Google, names: Mapping[str, str], on: Collection[str], pipeline: str) -> list[tuple[Item, str]]:
    """As linhas, com o nome do limite quando é para apagar. Ele só sai com o último pipeline do projeto."""
    if "billingbudgets" not in on:
        return []
    try:
        billing = google.call("billing", "GET", f"projects/{names['project']}/billingInfo").json().get("billingAccountName")
        every = _budgets(google, names, billing) if billing else []
    except Refused as error:
        if error.status == 403:  # quem não alcança a cobrança também não criou o limite
            return []
        raise
    ours = [one for one in every if one.get("displayName") in (_title(names, True), _title(names, False))]
    topics = pages(google, "pubsub", f"projects/{names['project']}/topics", "topics") if ours and "pubsub" in on else []
    shared = any(marks(one).get(MANAGED) == "true" and marks(one).get(PIPELINE) != pipeline for one in topics)
    found = []
    for one in ours:
        stays = "Stays: another pipeline in this project uses it" if shared else \
            "Stays: Google is holding Cloud Run because of it. Delete it in Google Cloud next month" if _held(one) else ""
        item = _item(one["amount"]["specifiedAmount"].get("currencyCode", ""), _amount(one), stays or "Google stops watching",
                     "keep" if stays else "delete")
        found.append((item, "" if stays else one["name"]))
    return found


def _item(currency: str, amount: int, text: str, change: str) -> Item:
    return Item("gcp", "Spending limit", f"{currency} {amount:,} a month", text, change=change)


def _about(stops: bool) -> str:
    if stops:
        return f"Google stops Cloud Run in this project until the next month when it passes this, and e-mails the owners at half of it. {_MANY}"
    return f"Google e-mails the owners at half of it and when it passes. It stops nothing: something else here uses Cloud Run. {_MANY}"


def _title(names: Mapping[str, str], stops: bool) -> str:
    return f"Racky {'limit' if stops else 'e-mails'} ({names['project']})"


def _body(names: Mapping[str, str], stops: bool) -> dict[str, Any]:
    only = {"projects": [f"projects/{names['number']}"], "creditTypesTreatment": "EXCLUDE_ALL_CREDITS", "calendarPeriod": "MONTH"}
    return {
        "displayName": _title(names, stops),
        "budgetFilter": {**only, "services": [_RUN]} if stops else only,
        "thresholdRules": [{"thresholdPercent": share, "spendBasis": "CURRENT_SPEND"} for share in (0.5, 0.8, 1.0)],
        "notificationsRule": {"enableProjectLevelRecipients": True},
        **({"spendCap": {"inputState": "CONFIGURED"}} if stops else {}),
    }


def _text(body: Mapping[str, Any]) -> str:
    return json.dumps(body, indent=2) + "\n"


def _there(google: Google, names: Mapping[str, str], billing: str, stops: bool) -> dict[str, Any] | None:
    """O nosso, ou um limite que a pessoa mesma pôs no Cloud Run deste projeto: vale igual."""
    found = _budgets(google, names, billing)
    ours = [one for one in found if one.get("displayName") == _title(names, stops)]
    theirs = [one for one in found if stops and one.get("spendCap") and one["budgetFilter"].get("services") == [_RUN]]
    return next(iter(ours + theirs), None)


def _budgets(google: Google, names: Mapping[str, str], billing: str) -> list[dict[str, Any]]:
    """Os que contam só este projeto."""
    found = pages(google, "budgets", f"{billing}/budgets", "budgets", scope=f"projects/{names['project']}", pageSize="100")
    return [one for one in found if one.get("budgetFilter", {}).get("projects") == [f"projects/{names['number']}"]]


def _amount(budget: Mapping[str, Any]) -> int:
    return int(budget["amount"].get("specifiedAmount", {}).get("units", 0))


def _held(budget: Mapping[str, Any]) -> bool:
    """O limite está agindo agora. Enquanto isso o Google não deixa mudar o resto dele."""
    return (budget.get("spendCap") or {}).get("outputState") == "ENFORCED"


def _money(google: Google, billing: str) -> tuple[str, float] | None:
    """A moeda da conta que paga e quanto vale um dólar nela, pela tabela do próprio Google."""
    try:
        currency = google.call("billing", "GET", billing).json()["currencyCode"]
    except Refused as error:
        if error.status == 403:
            return None
        raise
    said = google.call("billing", "GET", f"{_RUN}/skus", params={"currencyCode": currency, "pageSize": "1"}).json()
    return currency, float(said["skus"][0]["pricingInfo"][0]["currencyConversionRate"])


def _neighbors(google: Google, project: str, on: Collection[str]) -> tuple[set[str], bool]:
    """Os pipelines do Racky no Cloud Run deste projeto, em qualquer região, e se não há mais nada lá."""
    if "run" not in on:
        return set(), True
    lists = (f"v1/projects/{project}/locations/-/services", f"apis/run.googleapis.com/v1/namespaces/{project}/jobs")
    labels = [one["metadata"].get("labels") or {} for path in lists for one in google.call("run_v1", "GET", path).json().get("items", ())]
    return {one[PIPELINE] for one in labels if one.get(MANAGED) == "true"}, all(one.get(MANAGED) == "true" for one in labels)


def _round(amount: float) -> int:
    """Para cima, até um número que se lê bem: 52 vira 55 e 1.130 vira 1.500."""
    step = max(5, 10 ** math.floor(math.log10(amount)) // 2)
    return math.ceil(amount / step) * step
