"""O site da transportadora: login com formulário, sessão em cookie e uma lista que o navegador desenha a partir de um pedido JSON.

Não há API pública nem documentação, como em quase toda transportadora: quem constrói o pipeline abre o site, entra e descobre de onde os
dados vêm. `change_layout` troca o site pelo portal novo: outras classes, outros nomes de campo, outro endereço e uma coluna a mais.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
from dataclasses import dataclass, field

from tests.live.world.business import Business, Shipment
from tests.live.world.site import Answer, Ask, Bucket, Site, asset, go, page, route

SIZES = (25, 50, 100)


@dataclass(slots=True)
class Visit:
    form: str = field(default_factory=lambda: secrets.token_hex(20))
    signed_in: bool = False


class Carrier(Site):
    name, host, software = "carrier", "portal.andorim.localhost", "Apache"
    burst, per_second = 20, 5

    def __init__(self, business: Business, port: int = 0):
        super().__init__(port)
        self.business, self.layout = business, 1
        self.user, self.password = "northwindbikes", secrets.token_urlsafe(9)
        self._visits: dict[str, Visit] = {}
        self._bucket = Bucket(self.burst, self.per_second)

    def change_layout(self, layout: int = 2) -> None:
        if layout not in (1, 2):
            raise ValueError("layout is 1 or 2.")
        self.layout = layout

    def expire_sessions(self) -> None:
        self._visits.clear()

    def answer(self, ask: Ask) -> Answer:
        if not ask.path.startswith(("/static/", "/assets/")) and (wait := self._bucket.take()):
            text, seconds = "Muitas consultas em pouco tempo. Aguarde alguns segundos e tente de novo.", str(int(wait) + 1)
            if "/api/" in ask.path:
                return Answer(429, {"erro": "muitas_consultas", "mensagem": text}, retry_after=seconds)
            return Answer(429, page("carrier/message.html", title="Aguarde um instante", text=text), retry_after=seconds)
        return super().answer(ask)

    def missing(self, ask: Ask, allowed: list[str]) -> Answer:
        if "/api/" in ask.path:
            return Answer(404, {"erro": "nao_encontrado", "mensagem": "Endereço não encontrado."})
        text = "O endereço mudou ou não existe mais."
        return Answer(405 if allowed else 404, page("carrier/message.html", title="Página não encontrada", text=text))

    # Páginas
    @route("GET", "/")
    def home(self, ask: Ask) -> Answer:
        return Answer(200, page("carrier/home.html"))

    @route("GET", r"/robots\.txt")
    def robots(self, ask: Ask) -> Answer:
        return Answer(200, "User-agent: *\nDisallow: /cotacao/\nDisallow: /cadastro/\nCrawl-delay: 1\n")

    @route("GET", "/entrar")
    def login(self, ask: Ask, wrong: str = "") -> Answer:
        visit, cookie = self._visit(ask)
        body = page("carrier/login.html", form=visit.form, wrong=wrong, user=ask.form().get("usuario", ""))
        return Answer(401 if wrong else 200, body, cache_control="no-store", **cookie)

    @route("POST", "/entrar")
    def sign_in(self, ask: Ask) -> Answer:
        visit, _ = self._visit(ask)
        said = ask.form()
        if not hmac.compare_digest(said.get("_token", "").encode(), visit.form.encode()):
            return self.login(ask, "Esta página expirou. Tente de novo.")
        right = hmac.compare_digest(said.get("senha", "").encode(), self.password.encode())
        if said.get("usuario", "").strip().lower() != self.user or not right:
            return self.login(ask, "Usuário ou senha incorretos.")
        name = secrets.token_hex(16)  # entrar troca a sessão: o número de antes do login não serve depois
        self._visits[name] = Visit(signed_in=True)
        return go("/envios", set_cookie=f"andorim_sessao={name}; Path=/; HttpOnly; SameSite=Lax")

    @route("GET", "/sair")
    def sign_out(self, ask: Ask) -> Answer:
        self._visits.pop(ask.cookies.get("andorim_sessao", ""), None)
        return go("/entrar", set_cookie="andorim_sessao=; Path=/; Max-Age=0")

    @route("GET", "/envios")
    def show_shipments(self, ask: Ask) -> Answer:
        if not self._signed_in(ask):
            return go("/entrar")
        return Answer(200, page(f"carrier/v{self.layout}.html", user=self.user), cache_control="no-store")

    @route("GET", r"/static/(portal|envios|logo)\.(css|js|svg)")
    def static(self, ask: Ask, name: str, kind: str) -> Answer:
        return asset("carrier/logo.svg" if kind == "svg" else f"carrier/v1.{kind}")

    @route("GET", r"/assets/app-7c41f0\.(css|js)")
    def static_2(self, ask: Ask, kind: str) -> Answer:
        return asset(f"carrier/v2.{kind}")

    # Os dados que a página pede
    @route("GET", "/portal/api/envios")
    def data(self, ask: Ask) -> Answer:
        here, count, number, size = self._found(ask, 1, "pagina", "por_pagina", "situacao", "busca")
        return Answer(200, {"pagina": number, "por_pagina": size, "total": count, "paginas": -(-count // size), "envios": [{
            "codigo": _code(one), "pedido": f"NW-{one.order:06d}", "destinatario": one.customer.name,
            "cidade": f"{one.customer.city}/{one.customer.state}", "postagem": _day(one.posted), "previsao": _day(one.promised),
            "entrega": _day(one.delivered), "situacao": one.word} for one in here]})

    @route("GET", "/api/v2/remessas")
    def data_2(self, ask: Ask) -> Answer:
        here, count, number, size = self._found(ask, 2, "page", "size", "status", "q")
        return Answer(200, {"meta": {"page": number, "size": size, "pages": -(-count // size), "count": count}, "items": [{
            "rastreio": _code(one), "referencia": f"NW-{one.order:06d}",
            "cliente": {"nome": one.customer.name, "destino": f"{one.customer.city} - {one.customer.state}"},
            "coletado_em": _day(one.posted), "prazo": _day(one.promised), "entregue_em": _day(one.delivered), "status": one.word,
            "peso": f"{one.grams / 1000:.1f} kg".replace(".", ",")} for one in here]})

    def _found(self, ask: Ask, layout: int, page_name: str, size_name: str, word_name: str,
               text_name: str) -> tuple[list[Shipment], int, int, int]:
        """Os envios da página pedida, quantos há ao todo, o número da página e o tamanho dela."""
        if layout != self.layout:
            raise self.missing(ask, [])
        if not self._signed_in(ask):
            raise Answer(401, {"erro": "sessao_expirada", "mensagem": "Sua sessão expirou. Entre de novo."})
        number, size = ask.query.get(page_name, "1"), ask.query.get(size_name, "25")
        if not number.isdecimal() or int(number) < 1 or not size.isdecimal() or int(size) not in SIZES:
            raise Answer(400, {"erro": "parametro_invalido", "mensagem": f"{size_name} pode ser 25, 50 ou 100, e {page_name} começa em 1."})
        word, text = ask.query.get(word_name, ""), ask.query.get(text_name, "").strip().lower()
        with self.business.lock:
            found = [one for one in self.business.shipments() if word in ("", one.word)]
        if text:
            found = [one for one in found if text in f"nw-{one.order:06d} {one.customer.name} {_code(one)}".lower()]
        return found[(int(number) - 1) * int(size):int(number) * int(size)], len(found), int(number), int(size)

    def _visit(self, ask: Ask) -> tuple[Visit, dict[str, str]]:
        name = ask.cookies.get("andorim_sessao", "")
        if name in self._visits:
            return self._visits[name], {}
        name = secrets.token_hex(16)
        self._visits[name] = Visit()
        return self._visits[name], {"set_cookie": f"andorim_sessao={name}; Path=/; HttpOnly; SameSite=Lax"}

    def _signed_in(self, ask: Ask) -> bool:
        visit = self._visits.get(ask.cookies.get("andorim_sessao", ""))
        return visit is not None and visit.signed_in


def _day(date: dt.date | None) -> str | None:
    return date and date.strftime("%d/%m/%y")


def _code(one: Shipment) -> str:
    return f"AND{int.from_bytes(hashlib.sha256(b'%d' % one.order).digest()[:6]) % 10 ** 9:09d}"
