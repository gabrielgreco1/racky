"""A resposta certa, calculada do gerador, e a comparação dela com a tabela que um pipeline montou.

O que cada coluna quer dizer:
- uma linha por pedido que existe na loja. Pedido apagado sai; envio de pedido que não é destes 40 dias não entra;
- `total` é o que a pessoa pagou, `supplier_cost` a soma de quantidade x custo de cada item na tabela mais nova que o fornecedor mandou;
- `carrier_status`, `shipped_at` e `delivered_at` são do site da transportadora (datas de São Paulo), vazios quando o pedido não tem envio;
- `is_late`: a entrega passou da data prometida, tenha chegado ou não. Se ainda não chegou, é o que o site chama de "Atrasado".

Onde duas pessoas honestas leem diferente, `compare` aceita as duas leituras, e só elas:
- `is_late` verdadeiro só no que ainda não chegou, desde que seja assim na tabela inteira;
- "hoje" pelo calendário de verdade, quando `next_day` ou a meia-noite o separaram do dia deste mundo (só muda o que ainda não chegou);
- o pedido com o total estragado pode faltar, ou ficar como estava na última vez em que estava certo.
O custo não tem duas leituras: o fornecedor escreve em cada e-mail que cobra pela última tabela, também os pedidos já feitos.
"""

from __future__ import annotations

import datetime as dt
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from tests.live.world.business import ARRIVED, LATE, MOVING, OUT, WAITING, Business

COLUMNS = ("order_id", "customer_email", "total", "ordered_at", "status", "supplier_cost", "carrier_status", "shipped_at", "delivered_at",
           "is_late")
MOST = 5  # diferenças mostradas de cada tipo: mil linhas iguais não explicam mais que cinco
Rows = Mapping[int, Mapping[str, Any]]  # pelo número do pedido
_WORDS = (  # como um pipeline em inglês costuma escrever cada situação. A ordem importa: "out for delivery" também tem "deliver"
    (OUT, ("saiu", "out for", "out to")), (ARRIVED, ("entregue", "delivered", "arrived")), (LATE, ("atras", "late", "delay", "overdue")),
    (MOVING, ("transit", "moving", " way", " route")),
    (WAITING, ("aguard", "pickup", "pick up", "collect", "wait", "label", "pending", "created")))


def expected(business: Business) -> list[dict[str, Any]]:
    """As linhas exatas, em ordem de número do pedido."""
    with business.lock:
        costs, rows = business.costs(), []
        for order in business.orders.values():
            if not order.done or order.status == "deleted":
                continue
            sent = business.shipment(order)
            rows.append({
                "order_id": order.id,
                "customer_email": order.email.strip().lower() if order.email else None,
                "total": Decimal(order.total).scaleb(-2),
                "ordered_at": dt.datetime.fromtimestamp(order.plan[0][0], dt.timezone.utc),
                "status": order.status,
                "supplier_cost": Decimal(sum(costs[product.sku] * many for product, many in order.items)).scaleb(-2) if costs else None,
                "carrier_status": sent.word if sent else None,
                "shipped_at": sent.posted if sent else None,
                "delivered_at": sent.delivered if sent else None,
                "is_late": bool(sent and (sent.delivered or business.today) > sent.promised)})
        return rows


def compare(business: Business, rows: Iterable[Mapping[str, Any]], columns: Mapping[str, str | None] | None = None,
            today: dt.date | None = None) -> list[str]:
    """O que está diferente, uma frase por linha. Lista vazia: a tabela está certa.

    `columns` diz como ESTA tabela chama cada coluna: `{"order_id": "pedido", "total": "order_total"}`. A que faltar tem o nosso nome; None
    quer dizer "esta tabela não tem esta coluna, e tudo bem". O valor pode vir como veio do banco, e a situação pode estar em inglês.
    `today` é o dia no calendário de verdade, para quem montou a tabela com ele.
    """
    rows = [{name: None if value == "" else value for name, value in row.items()} for row in rows]  # o psql em CSV escreve assim o vazio
    have = {name for row in rows for name in row}
    names = {ours: (columns or {}).get(ours, ours) for ours in COLUMNS}
    lines = [f'The table has no column "{theirs}", expected for {ours}.'
             for ours, theirs in names.items() if theirs and rows and theirs not in have]
    names = {ours: theirs for ours, theirs in names.items() if theirs in have}
    if "order_id" not in names:
        return lines or ["The table is empty." if not rows else 'Say which column has the order number: columns={"order_id": ...}.']
    key = names.pop("order_id")
    numbers = [_number(row.get(key)) for row in rows]
    lines += _some([f"Row {place} has no order number: {_say(row.get(key))}." for place, (number, row) in enumerate(zip(numbers, rows), 1)
                    if number is None], "rows have no order number")
    found = {number: row for number, row in reversed([*zip(numbers, rows)]) if number is not None}  # repetido: vale o primeiro
    with business.lock:
        right = {row["order_id"]: row for row in expected(business)}
        lines += _orders(business, right, found, Counter(numbers), names.get("status", ""))
        for ours, theirs in names.items():
            lines += _values(business, right, found, ours, theirs, today or business.today)
    return lines


def _orders(business: Business, right: Rows, found: Rows, times: Counter[int | None], status: str) -> list[str]:
    """O pedido repetido, o que falta e o que sobra."""
    broken = {order.id for order in business.orders.values() if order.broken}  # segurar a linha estragada é certo
    known = {order.id for order in business.orders.values() if order.done}
    gone = [number for number in found if number not in right and number in known
            and _plain(found[number].get(status)) != "deleted"]  # a tabela que guarda o apagado e diz que é está certa
    kinds = (
        ("Order {} is in the table {} times.", [number for number in sorted(found) if times[number] > 1], "orders are repeated"),
        ("Order {} is missing.", [number for number in right if number not in found and number not in broken], "orders are missing"),
        ("Order {} was deleted in the shop and is still in the table.", sorted(gone), "orders were deleted and are still there"),
        ("Order {} is not an order of the shop.", sorted(found.keys() - known), "orders are not from the shop"))
    return [line for text, numbers, rest in kinds for line in _some([text.format(number, times[number]) for number in numbers], rest)]


def _values(business: Business, right: Rows, found: Rows, ours: str, theirs: str, today: dt.date) -> list[str]:
    """As linhas em que uma coluna tem outro valor."""
    both = [number for number in right if number in found and not _excused(business, number, ours, found[number].get(theirs), today)]
    readings = [{number: right[number][ours] for number in both}]
    if ours == "is_late":
        readings.append({number: right[number]["is_late"] and right[number]["delivered_at"] is None for number in both})
    wrong = [[number for number in both if not _READ[ours](found[number].get(theirs), values[number])] for values in readings]
    place = min(range(len(wrong)), key=lambda one: len(wrong[one]))  # a leitura que esta tabela segue é a que ela erra menos
    return _some([f"Order {number}: {theirs} is {_say(found[number].get(theirs))}, expected {_say(readings[place][number])}."
                  + _hint(business, ours, number) for number in wrong[place]], f"orders have another {theirs}")


def _excused(business: Business, number: int, ours: str, value: Any, today: dt.date) -> bool:
    """Um valor que não dá para chamar de errado, embora não seja o nosso."""
    order = business.orders[number]
    if order.broken:  # a linha segurada para no tempo: o que mudou depois também não entrou
        return ours != "total" or value is None
    if ours != "is_late" or not (sent := business.shipment(order)) or sent.delivered:
        return False
    return min(today, business.today) <= sent.promised < max(today, business.today)


def _hint(business: Business, column: str, number: int) -> str:
    """O que ajuda a entender a diferença, quando a causa não está na cara."""
    order = business.orders[number]
    if column == "total" and order.broken:
        return " The shop sent text as the price: hold the row, or keep the last good value."
    if column == "is_late" and (sent := business.shipment(order)):  # o dia é o do mundo: depois de `next_day` ele anda na frente do relógio
        end = f"arrived on {sent.delivered}" if sent.delivered else f"has not arrived by {business.today}"
        return f" It was promised for {sent.promised} and {end}."
    return ""


def _some(lines: list[str], rest: str) -> list[str]:
    return lines[:MOST] + ([f"{len(lines) - MOST} more {rest}."] if len(lines) > MOST else [])


def _say(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return "empty" if value is None else str(value).lower()
    return f'"{value}"' if isinstance(value, str) else str(value)


# Cada valor do jeito que o banco devolver ----------------------------------------------------------------------------------------
def _email(theirs: Any, ours: Any) -> bool:
    return theirs == ours  # sem tolerância: limpar o e-mail é parte do trabalho


def _money(theirs: Any, ours: Any) -> bool:
    if theirs is None or ours is None:
        return theirs is ours
    try:
        return not isinstance(theirs, bool) and Decimal(str(theirs)) == ours
    except InvalidOperation:
        return False


def _moment(value: Any) -> dt.datetime | None:
    """Uma hora; sem fuso é UTC, como um banco guarda `timestamp`."""
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    if not isinstance(value, dt.datetime):
        return None
    return value.astimezone(dt.timezone.utc) if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def _time(theirs: Any, ours: Any) -> bool:
    return _moment(theirs) == ours


def _date(theirs: Any, ours: Any) -> bool:
    """Data, ou uma hora que em UTC cai nesse dia: a meia-noite de lá e a de São Paulo caem. Um dia a mais é o erro de fuso de sempre."""
    if theirs is None or ours is None or (isinstance(theirs, dt.date) and not isinstance(theirs, dt.datetime)):
        return theirs == ours
    moment = _moment(theirs)
    return moment is not None and moment.date() == ours


def _status(theirs: Any, ours: Any) -> bool:
    return _plain(theirs) == ours


def _carrier(theirs: Any, ours: Any) -> bool:
    text = _plain(theirs)
    return next((word for word, parts in _WORDS if any(part in text for part in parts)), None) == ours


def _flag(theirs: Any, ours: Any) -> bool:
    said = _plain(theirs)
    return said in (("t", "true", "1", "yes") if ours else ("", "f", "false", "0", "no"))


def _number(value: Any) -> int | None:
    """5821, 5821.0, "#5821" e "NW-005821" são o mesmo pedido."""
    digits = "".join(filter(str.isdecimal, str(value).removesuffix(".0"))) if isinstance(value, (int, float, str, Decimal)) else ""
    return int(digits) if digits else None


def _plain(value: Any) -> str:
    """Minúsculas, sem acento, `_` e `-` como espaço."""
    text = unicodedata.normalize("NFKD", "" if value is None else str(value)).encode("ascii", "ignore").decode()
    return " ".join(text.lower().replace("_", " ").replace("-", " ").split())


_READ: dict[str, Callable[[Any, Any], bool]] = {
    "customer_email": _email, "total": _money, "ordered_at": _time, "status": _status, "supplier_cost": _money, "carrier_status": _carrier,
    "shipped_at": _date, "delivered_at": _date, "is_late": _flag}
