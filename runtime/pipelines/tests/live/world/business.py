"""O negócio do mundo de mentira: produtos, clientes, pedidos, envios e as tabelas de preço do fornecedor.

Tudo sai da semente. A vida inteira de um pedido (pago, enviado, entregue, devolvido, apagado) é sorteada no dia em que ele nasce; como ele
está agora é só olhar que passos o relógio já passou. Por isso andar um dia não muda o que já foi, e a resposta certa (`truth.py`) é exata.

O relógio dos dados (`today`) para à meia-noite de São Paulo: no começo já aconteceu tudo até ontem, e cada `tomorrow` acrescenta um dia.
"""

from __future__ import annotations

import datetime as dt
import random
import threading
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

T = TypeVar("T")
ZONE = dt.timezone(dt.timedelta(hours=-3))  # São Paulo: sem horário de verão desde 2019
DAYS = 40
DAY = 86400
FIRST = 4622                                # o número do primeiro pedido destes 40 dias
STEPS = ("created", "paid", "shipped", "refunded", "deleted")
WAITING, MOVING, OUT, ARRIVED, LATE = "Aguardando coleta", "Em trânsito", "Saiu para entrega", "Entregue", "Atrasado"

_HOURS = (0, 1, 7, 8, 8, 9, 9, 10, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14, 15, 15, 16, 16, 17, 18, 19, 19, 20, 20, 20, 21, 21, 22, 22, 23)
_FAMILIES = (  # prefixo, nome na loja, nome na tabela do fornecedor, variações (loja|fornecedor), preço em reais de, até, quanto vende
    ("BK", "{} mountain bike", "BICICLETA {} ARO 29", "Planalto, Serra 100, Serra 300, Serra 500", 2290, 8990, 1),
    ("CP", "{} helmet", "CAPACETE {}", "Vento S|VENTO P, Vento M, Vento L|VENTO G, Trilha M, Trilha L|TRILHA G", 149, 459, 4),
    ("PN", "{} tire", "PNEU {}", "700x28, 700x40, 27.5x2.25, 29x2.25, 29x2.40", 89, 329, 5),
    ("CM", "{} inner tube", "CAMARA DE AR {}", "700c, 27.5, 29", 24, 49, 6),
    ("FL", "{} light", "FAROL {}", "Rear|TRASEIRO, Front 400|DIANTEIRO 400LM, Front 900|DIANTEIRO 900LM", 59, 289, 3),
    ("CD", "{} lock", "CADEADO {}", "Cable|DE CABO, U-shape|EM U, Folding|DOBRAVEL", 49, 359, 2),
    ("PD", "{} pedals", "PEDAL {}", "Flat|PLATAFORMA, Trail|MISTO, Clip|DE ENCAIXE", 79, 619, 2),
    ("FR", "{} disc brakes", "KIT FREIO A DISCO {}", "Mechanical|MECANICO, Hydraulic|HIDRAULICO", 189, 890, 1),
    ("CR", "{} chain", "CORRENTE {}", "9-speed|9V, 11-speed|11V, 12-speed|12V", 69, 349, 3),
    ("LV", "{} gloves", "LUVA {}", "Trail S|TRILHA P, Trail M|TRILHA M, Trail L|TRILHA G", 59, 129, 4),
    ("GR", "{} bottle", "GARRAFA TERMICA {}", "500 ml, 750 ml", 29, 119, 5),
    ("SL", "{} saddle", "SELIM {}", "Comfort|CONFORTO, Race|SPEED", 119, 549, 1))
_EXTRAS = ("GRAXA BRANCA 500G", "OLEO LUBRIFICANTE SECO 100ML", "RAIO INOX 29 PC 72", "FITA DE GUIDAO PRETA", "CUBO TRASEIRO 32F",
           "MESA 31.8 70MM", "SUPORTE DE CELULAR", "BOMBA DE CHAO", "BOMBA DE MAO", "CANOTE 31.6 400MM", "MANOPLA ERGONOMICA",
           "DESCANSO LATERAL ARO 29")
_FIRST = ("Ana Beatriz Bruno Camila Carlos Daniela Diego Eduarda Felipe Fernanda Gabriela Gustavo Helena Igor Isabela João José Júlia "
          "Larissa Leonardo Letícia Lucas Luiza Marcelo Mariana Mateus Natália Otávio Patrícia Paulo Rafael Renata Rodrigo Sofia Tatiana "
          "Thiago Vanessa Vinícius Vitória Yasmin").split()
_LAST = ("Almeida Araújo Barbosa Cardoso Carvalho Castro Conceição Costa Dias Duarte Fernandes Ferreira Freitas Gomes Gonçalves Lima "
         "Lopes Machado Martins Melo Mendes Monteiro Moreira Nascimento Nunes Oliveira Pereira Pinto Ramos Ribeiro Rocha Rodrigues "
         "Santana Santos Silva Souza Teixeira Vieira").split()
_CITIES = (  # cidade, estado, começo do CEP, DDD, dias de viagem
    ("São Paulo", "SP", "04", 11, 2), ("São Paulo", "SP", "05", 11, 2), ("São Paulo", "SP", "01", 11, 2), ("Campinas", "SP", "13", 19, 2),
    ("Santos", "SP", "11", 13, 3), ("Rio de Janeiro", "RJ", "22", 21, 3), ("Rio de Janeiro", "RJ", "20", 21, 3),
    ("Niterói", "RJ", "24", 21, 3), ("Belo Horizonte", "MG", "30", 31, 3), ("Curitiba", "PR", "80", 41, 3),
    ("Florianópolis", "SC", "88", 48, 4), ("Porto Alegre", "RS", "90", 51, 5),
    ("Brasília", "DF", "70", 61, 4), ("Goiânia", "GO", "74", 62, 5), ("Salvador", "BA", "40", 71, 6), ("Recife", "PE", "50", 81, 7),
    ("Fortaleza", "CE", "60", 85, 8), ("Manaus", "AM", "69", 92, 11))


class Dice:
    """Sorteio igual em qualquer versão do Python: a documentação só garante isso para `random()`."""

    def __init__(self, *name: Any):
        self._next = random.Random("/".join(map(str, name))).random

    def chance(self, share: float) -> bool:
        return self._next() < share

    def between(self, low: int, high: int) -> int:
        return low + int(self._next() * (high - low + 1))

    def pick(self, items: Sequence[T]) -> T:
        return items[int(self._next() * len(items))]


@dataclass(frozen=True, slots=True)
class Product:
    sku: str
    title: str
    supplier: str  # como vem na tabela do fornecedor
    price: int     # tudo em centavos: conta de dinheiro nunca passa por float
    cost: int


@dataclass(frozen=True, slots=True)
class Customer:
    id: int
    name: str
    email: str
    phone: str
    city: str
    state: str
    postal_code: str
    days: int   # viagem até lá
    since: int


@dataclass(slots=True)
class Order:
    id: int
    customer: Customer | None  # None: venda no balcão, sem nome e sem entrega
    email: str | None          # como a pessoa digitou
    items: tuple[tuple[Product, int], ...]
    discount: int
    shipping: int
    payment: str
    plan: tuple[tuple[int, str], ...] = ()  # (hora, passo), a vida inteira
    label: int | None = None           # etiqueta feita: aparece no site da transportadora
    promised: dt.date | None = None
    delivered: int | None = None
    done: dict[str, int] = field(default_factory=dict)  # passo que já aconteceu → `updated_at` que ele deu
    broken: bool = False

    @property
    def subtotal(self) -> int:
        return sum(product.price * many for product, many in self.items)

    @property
    def total(self) -> int:
        return self.subtotal - self.discount + self.shipping

    @property
    def updated(self) -> int:
        return max(self.done.values(), default=0)

    @property
    def status(self) -> str:
        return next((step for step in reversed(STEPS[1:]) if step in self.done), "pending")

    def at(self, step: str) -> int | None:
        """A hora do passo no negócio, se já aconteceu. Não é a de `done`: quem anda um dia fica sabendo das coisas depois."""
        return next((at for at, name in self.plan if name == step), None) if step in self.done else None


@dataclass(frozen=True, slots=True)
class Shipment:
    """Um envio como a transportadora mostra hoje."""

    order: int
    customer: Customer
    word: str
    posted: dt.date | None
    promised: dt.date
    delivered: dt.date | None
    grams: int


class Business:
    def __init__(self, seed: int = 7, today: dt.date | None = None):
        self.seed = seed
        self.today = today or dt.datetime.now(ZONE).date()
        self.lock = threading.RLock()  # um dia novo entra inteiro: ninguém lê o pedido novo com o envio velho
        self.orders: dict[int, Order] = {}
        self.lists = 0                 # tabelas de preço que já chegaram na caixa de e-mail
        self.start = self.today - dt.timedelta(days=DAYS)  # o dia do primeiro pedido que a loja tem
        self._days = 0
        self.products = tuple(_catalog(seed))
        self.extras = tuple(_product(Dice(seed, "extras", text), 60 + place, "DV", "", text, 19, 199) for place, text in enumerate(_EXTRAS))
        often = {prefix: many for prefix, *_, many in _FAMILIES}
        self._shelf = [product for product in self.products for _ in range(often[product.sku[:2]])]
        self.customers = tuple(self._people())
        self.old = tuple(self._old())
        for _ in range(DAYS):
            self._new_day()
        for _ in self.happen():
            pass

    # O tempo ---------------------------------------------------------------------------------------------------------------------
    def tomorrow(self) -> None:
        """O relógio anda um dia. O que aconteceu nele sai de `happen`."""
        self.today += dt.timedelta(days=1)
        self._new_day()

    def now(self, real: int) -> int:
        """A hora em que a loja marca uma mudança feita agora: `real`, ou um segundo depois da última mudança de qualquer pedido.

        Um dia a mais deixa a loja na frente do relógio de verdade. Uma mudança marcada para trás dela sumiria para quem faz o que a
        documentação manda: guardar o `updated_at` mais novo e pedir dali em diante.
        """
        return max(real, 1 + max(order.updated for order in self.orders.values()))

    def happen(self, known: int = 0) -> Iterator[tuple[Order, str]]:
        """Cada passo que o relógio já alcançou, em ordem. `known`: a hora em que a loja ficou sabendo (ver `now`).

        `updated_at` nunca fica antes dela, e cresce a cada passo do mesmo pedido, senão ninguém saberia qual de dois avisos é o mais novo.
        """
        until = midnight(self.today)
        due = sorted((at, order.id, step) for order in self.orders.values() for at, step in order.plan
                     if at < until and step not in order.done)
        for at, number, step in due:
            order = self.orders[number]
            order.done[step] = max(at, known, order.updated + 1)
            yield order, step

    def _new_day(self) -> None:
        date = self.start + dt.timedelta(days=self._days)
        dice = Dice(self.seed, "orders", self._days)
        many = {5: 36, 6: 20}.get(date.weekday(), 32) + dice.between(-4, 4)
        for at in sorted(midnight(date) + dice.pick(_HOURS) * 3600 + dice.between(0, 3599) for _ in range(many)):
            order = self._order(FIRST + len(self.orders), at, dice)
            self.orders[order.id] = order
        self._days += 1

    # Sorteios --------------------------------------------------------------------------------------------------------------------
    def _people(self) -> Iterator[Customer]:
        dice = Dice(self.seed, "customers")
        names = [(first, last) for first in _FIRST for last in _LAST]
        for number in range(620):
            first, last = names.pop(dice.between(0, len(names) - 1))
            city, state, postal, area, days = dice.pick(_CITIES)
            gap, year = dice.pick((".", ".", "_", "")), str(dice.between(70, 99))
            email = f"{_plain(first)}{gap}{_plain(last)}{dice.pick(('', '', '', year))}".lower()
            yield Customer(1001 + number, f"{first} {last}", f"{email}@example.{dice.pick(('com', 'com', 'org', 'net'))}",
                           f"({area}) 90000-{dice.between(1000, 9999)}",  # 90000: prefixo que nenhuma operadora usa
                           city, state, f"{postal}{dice.between(100, 999)}-{dice.between(100, 999)}", days,
                           midnight(self.start) - dice.between(1, 700 * DAY))

    def _order(self, number: int, at: int, dice: Dice) -> Order:
        customer = None if dice.chance(0.03) else dice.pick(self.customers)
        items = {dice.pick(self._shelf): dice.pick((1, 1, 1, 1, 2, 2, 3)) for _ in range(dice.pick((1, 1, 1, 2, 2, 3, 4)))}
        subtotal = sum(product.price * many for product, many in items.items())
        payment = dice.pick(("card",) * 7 + ("pix",) * 2 + ("boleto",)) if customer else "card"
        order = Order(number, customer, _typed(customer.email, dice) if customer else None, tuple(items.items()),
                      discount=subtotal * dice.pick((5, 10, 15)) // 100 if dice.chance(0.15) else 0,
                      shipping=dice.between(14, 49) * 100 + 90 if customer and subtotal < 400_00 else 0, payment=payment)
        paid = at + {"card": dice.between(20, 900), "pix": dice.between(60, 3000), "boleto": DAY + dice.between(0, 2 * DAY)}[payment]
        plan = {"created": at, "paid": paid}
        if customer is None:
            pass
        elif dice.chance(0.05):    # nunca pagou: a loja apaga depois de uns dias
            plan = {"created": at, "deleted": at + dice.between(4 * DAY, 6 * DAY)}
        elif dice.chance(0.005):   # pedido de teste do lojista, apagado em seguida
            plan["deleted"] = paid + dice.between(600, 5400)
        elif dice.chance(0.02):    # desistiu antes do envio
            plan["refunded"] = paid + dice.between(1800, 9 * 3600)
        else:
            order.label, plan["shipped"], order.promised, order.delivered = _trip(paid, customer.days, dice)
            if dice.chance(0.03):  # recebeu e devolveu
                plan["refunded"] = order.delivered + dice.between(DAY, 6 * DAY)
        order.plan = tuple(sorted((when, step) for step, when in plan.items()))
        return order

    def _old(self) -> Iterator[Shipment]:
        """Envios de antes destes 40 dias: estão no site da transportadora e não na loja. Quem junta pelo lado errado traz linha a mais."""
        dice = Dice(self.seed, "old")
        for number in range(14):
            posted = self.start - dt.timedelta(days=dice.between(6, 20))
            customer = dice.pick(self.customers)
            promised = posted + dt.timedelta(days=customer.days + 2)
            delivered = promised - dt.timedelta(days=dice.between(0, 1))
            yield Shipment(FIRST - 1 - number * 3, customer, ARRIVED, posted, promised, delivered, dice.between(300, 9000))

    # O que se vê hoje ------------------------------------------------------------------------------------------------------------
    def shipment(self, order: Order) -> Shipment | None:
        """O envio de um pedido, ou None enquanto a etiqueta não existe."""
        if order.customer is None or order.promised is None or order.label is None or order.label >= midnight(self.today):
            return None
        posted, arrives = order.at("shipped"), day(order.delivered)
        delivered = arrives if arrives and arrives < self.today else None
        if delivered:
            word = ARRIVED
        elif order.promised < self.today:
            word = LATE
        elif posted is None:
            word = WAITING
        else:
            word = OUT if arrives == self.today else MOVING
        grams = 180 + sum(many * max(120, min(14_000, product.cost // 20)) for product, many in order.items)
        return Shipment(order.id, order.customer, word, day(posted), order.promised, delivered, grams)

    def shipments(self) -> list[Shipment]:
        """Como o site lista: o mais novo primeiro."""
        found = [sent for order in self.orders.values() if (sent := self.shipment(order))]
        return sorted([*found, *self.old], key=lambda sent: -sent.order)

    # O fornecedor ----------------------------------------------------------------------------------------------------------------
    def prices(self, number: int) -> list[tuple[str, str, int]]:
        """As linhas da tabela `number`: código, descrição, custo. Um código corrigido aparece de novo no fim, com o preço que vale."""
        dice = Dice(self.seed, "prices", number)
        lines = [(one.sku, one.supplier, one.cost * (1000 + dice.between(-30, 60)) // 1000) for one in (*self.products, *self.extras)]
        fixed = {dice.between(0, len(self.products) - 1) for _ in range(3)}
        for place in sorted(fixed):
            sku, text, cost = lines[place]
            lines[place] = sku, text, cost * dice.between(108, 125) // 100
            lines.append((sku, text, cost))
        return lines

    def costs(self) -> dict[str, int]:
        """O custo de cada código na tabela mais nova. Código repetido: vale a última linha, como o fornecedor diz no e-mail."""
        return {sku: cost for sku, _, cost in self.prices(self.lists - 1)} if self.lists else {}


def midnight(date: dt.date) -> int:
    return int(dt.datetime(date.year, date.month, date.day, tzinfo=ZONE).timestamp())


def day(at: int | None) -> dt.date | None:
    """O dia em São Paulo."""
    return None if at is None else _date(at)


def _date(at: int) -> dt.date:
    return dt.datetime.fromtimestamp(at, ZONE).date()


def _plain(text: str) -> str:
    """Sem acento."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _catalog(seed: int) -> Iterator[Product]:
    """Os produtos da loja. O preço sobe de um modelo para o outro, e o tamanho (S, M, L) não muda o preço."""
    number = 0
    for prefix, title, supplier, kinds, low, high, _ in _FAMILIES:
        pairs = [(shop, text or shop) for shop, _, text in (kind.partition("|") for kind in kinds.split(", "))]
        models = list(dict.fromkeys(shop.removesuffix(" S").removesuffix(" M").removesuffix(" L") for shop, _ in pairs))
        for shop, text in pairs:
            place = next(n for n, model in enumerate(models) if shop.startswith(model))
            step = (high - low) // len(models)
            yield _product(Dice(seed, "product", prefix, models[place]), number, prefix, title.format(shop), supplier.format(text),
                           low + step * place, low + step * (place + 1))
            number += 1


def _product(dice: Dice, number: int, prefix: str, title: str, supplier: str, low: int, high: int) -> Product:
    price, code = dice.between(low, high) * 100 - 10, 1010 + number * 10 + dice.between(0, 9)
    return Product(f"{prefix}-{code}", title, supplier.upper(), price, price * dice.between(52, 68) // 100)


def _typed(email: str, dice: Dice) -> str:
    """O e-mail como as pessoas digitam: maiúscula do teclado do telefone, espaço que veio junto."""
    name, _, domain = email.partition("@")
    ways = (f"{name.title()}@{domain}", f"{name.title()}@{domain.title()}", email.upper(), f"{email} ", f" {email}")
    return dice.pick((*[email] * 6, *ways))


def _trip(paid: int, days: int, dice: Dice) -> tuple[int, int, dt.date, int]:
    """Etiqueta, coleta, data prometida e entrega. A maioria chega no prazo; uns atrasam pouco e uns somem por semanas."""
    label = _workday(paid) + dice.between(13 * 3600, 18 * 3600)
    posted = _workday(label) + dice.between(9 * 3600, 16 * 3600)
    sent = _date(posted)
    room = days + dice.between(1, 3)
    luck = dice.between(1, 100)
    took = dice.between(max(1, days - 1), room) if luck <= 82 else room + dice.between(1, 4) if luck <= 94 else room + dice.between(9, 22)
    arrives = sent + dt.timedelta(days=took)
    if arrives.weekday() == 6:
        arrives += dt.timedelta(days=1)
    return label, posted, sent + dt.timedelta(days=room), midnight(arrives) + dice.between(9 * 3600, 18 * 3600)


def _workday(at: int) -> int:
    """A meia-noite do próximo dia de semana depois de `at`."""
    date = _date(at + DAY)
    while date.weekday() > 4:
        date += dt.timedelta(days=1)
    return midnight(date)
