"""Os cookies de um site em que a pessoa entrou: qual vai em cada pedido e o que cada resposta muda (RFC 6265).

    jar = cookies.Jar(access["cookies"], hosts)
    request.headers["cookie"] = jar.header(request.url, now)       # vazio = não manda o cabeçalho
    changed = jar.take(response.url, response.cookies, now)        # True = `jar.cookies` tem algo que vale guardar (`auth.remember`)

`cookies` é a lista do `storage_state` do Playwright: `name`, `value`, `domain` (com ponto na frente vale também para os subdomínios), `path`,
`expires` (segundos desde 1970; -1 = até o navegador fechar, e aqui até o site recusar), `httpOnly`, `secure` e `sameSite`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import urllib.parse
from collections.abc import Iterable, Mapping
from typing import Any

LONGEST = 400 * 86400  # segundos: os navegadores também não guardam nada por mais que isto
BIGGEST = 4096         # bytes de nome e valor, como nos navegadores
MOST = 40 * 1024       # bytes de todos juntos, com o que o JSON acrescenta: o cofre recusa um documento com mais de 64 KB
_PLAIN = {"value": "", "path": "/", "expires": -1, "httpOnly": False, "secure": False, "sameSite": "Lax"}
# Os países que vendem nomes abaixo de um destes. A lista inteira tem 10 mil linhas; o que ela não evita aqui fica entre os `hosts` aprovados.
_SHARED = re.compile(r"(?:ac|co|com|edu|gob|gov|gouv|mil|net|nom|org)\.[a-z]{2}|(?:go|ne|or)\.(?:id|jp|kr|th|tz)")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_ODD = re.compile(r"[\x00-\x08\x0a-\x1f\x7f;]")  # partiria o cabeçalho em dois

Cookie = dict[str, Any]


def within(url: str, hosts: Iterable[str]) -> bool:
    """O endereço está na lista? A mesma regra de `ctx.http`: sem porta na lista vale qualquer uma; `*.` vale para o que vem antes do domínio."""
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return False
    names = (host, f"{host}:{port}") if port else (host,)
    return bool(host) and any(one in names or (one.startswith("*.") and host.endswith(one[1:])) for one in hosts)


class Jar:
    """Os cookies de uma conexão durante um trabalho. Para um endereço fora de `hosts` nenhum sai e nenhum entra."""

    def __init__(self, cookies: Iterable[Mapping[str, Any]], hosts: Iterable[str]):
        self.cookies: list[Cookie] = [{**_PLAIN, **one} for one in cookies if not _ODD.search(f'{one["name"]}={one.get("value", "")}')]
        self._hosts = tuple(hosts)

    def header(self, url: str, now: float) -> str:
        """O valor do cabeçalho `Cookie`: o caminho mais longo primeiro e, entre iguais, o mais antigo."""
        if not within(url, self._hosts):
            return ""
        scheme, host, path = _parts(url)
        sent = [one for one in live(self.cookies, now) if _matches(one, host, path) and (scheme == "https" or not one["secure"])]
        sent.sort(key=lambda one: -len(one["path"]))
        text = "; ".join(f'{one["name"]}={one["value"]}' for one in sent)
        return text.encode("utf-8", "replace").decode("latin-1")  # o cliente HTTP do Python escreve cabeçalho em latin-1

    def take(self, url: str, set_cookie_lines: Iterable[str], now: float) -> bool:
        """Aplica cada `Set-Cookie` da resposta de `url`. True quando mudou algo que vale guardar."""
        if not within(url, self._hosts):
            return False
        changed = False
        scheme, host, path = _parts(url)
        for line in set_cookie_lines:
            new = _read(line, host, path, now)
            if new:
                changed = self._keep(new, scheme == "https", now) or changed
        return changed

    def _keep(self, new: Cookie, private: bool, now: float) -> bool:
        at = next((i for i, one in enumerate(self.cookies) if _key(one) == _key(new)), None)
        old = None if at is None else self.cookies[at]
        if not private and (new["secure"] or any(one["secure"] and one["name"] == new["name"] and _related(one, new) for one in self.cookies)):
            return False  # sem TLS qualquer um no caminho escreveria a resposta, também com outra pasta para passar na frente
        if not live([new], now):  # um prazo que já passou é o jeito de o site apagar
            if at is not None:
                del self.cookies[at]
            return at is not None
        if at is None or old is None:
            if _size([*self.cookies, new]) > MOST:
                return False  # há site que inventa um cookie por visita: fica o que já havia, que é onde está o login
            self.cookies.append(new)
            return True
        # Muitos sites empurram o prazo a cada resposta. Guardar todas seria uma gravação no cofre por minuto: espera andar um décimo.
        if {**old, **new, "expires": 0} == {**old, "expires": 0} and 0 <= new["expires"] - old["expires"] <= max(0, (new["expires"] - now) / 10):
            return False
        self.cookies[at] = {**old, **new}
        return True


def live(cookies: Iterable[Cookie], now: float) -> list[Cookie]:
    return [one for one in cookies if one["expires"] < 0 or one["expires"] > now]


def reaching(cookies: Iterable[Cookie], hosts: Iterable[str]) -> list[Cookie]:
    """Só os que algum destes endereços pode receber."""
    names = [host.partition(":")[0] for host in hosts]
    return [one for one in cookies if any(_reaches(one, name) for name in names)]


def merge(stored: Iterable[Cookie], before: Iterable[Cookie], after: Iterable[Cookie]) -> list[Cookie]:
    """`stored` com o que um trabalho mudou entre `before` e `after`. Um cookie que outro trabalho, ou um login novo, trocou enquanto isso fica
    como está."""
    here, old, new = ({_key(one): one for one in some} for some in (stored, before, after))
    for key in dict.fromkeys([*old, *new]):
        if old.get(key) != new.get(key) and here.get(key) == old.get(key):
            if key in new:
                here[key] = new[key]
            else:
                here.pop(key, None)
    return list(here.values())


# Por dentro -----------------------------------------------------------------------------------------------------------------------
def _parts(url: str) -> tuple[str, str, str]:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.path or "/"


def _key(one: Mapping[str, Any]) -> tuple[str, str, str]:
    return one["name"], one["domain"].lower(), one.get("path") or "/"


def _related(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Os dois podem ir no mesmo pedido, se a pasta deixar."""
    first, second = (some["domain"].lower().removeprefix(".") for some in (one, other))
    return first == second or _under(first, second) or _under(second, first)


def _size(cookies: Iterable[Mapping[str, Any]]) -> int:
    return sum(len(json.dumps(one)) for one in cookies)


def _under(host: str, domain: str) -> bool:
    """`host` é um subdomínio de `domain`. Um número de IP não tem subdomínio."""
    return host.endswith(f".{domain}") and not host.rpartition(".")[2].isdigit()


def _matches(one: Cookie, host: str, path: str) -> bool:
    domain, root = one["domain"].lower(), one["path"]
    if host != domain.removeprefix(".") and not (domain.startswith(".") and _under(host, domain[1:])):
        return False
    return path == root or (path.startswith(root) and (root.endswith("/") or path[len(root)] == "/"))


def _reaches(one: Cookie, host: str) -> bool:
    if not host.startswith("*."):
        return _matches({**one, "path": "/"}, host, "/")
    base, domain = host[2:], one["domain"].lower()
    return _under(domain.removeprefix("."), base) or (domain.startswith(".") and (base == domain[1:] or _under(base, domain[1:])))


def _read(line: str, host: str, path: str, now: float) -> Cookie | None:
    """Um `Set-Cookie` como vem na resposta, ou None quando não vale para este endereço."""
    with contextlib.suppress(UnicodeError):  # o cliente HTTP do Python lê cabeçalho em latin-1, e quase todo site escreve em UTF-8
        line = line.encode("latin-1").decode("utf-8")
    pair, *rest = line.split(";")
    name, equals, value = pair.partition("=")
    name, value = name.strip(" \t"), value.strip(" \t")
    if not equals or not name or _ODD.search(pair) or len(name.encode("utf-8", "replace") + value.encode("utf-8", "replace")) > BIGGEST:
        return None
    said = {key.strip().lower(): text.strip() for key, _, text in (one.partition("=") for one in rest)}
    domain = said.get("domain", "").lower().removeprefix(".")
    if domain and domain != host and ("." not in domain or _SHARED.fullmatch(domain) or not _under(host, domain)):
        return None  # um site não escreve cookie de outro
    root = said.get("path", "")
    return {"name": name, "value": value, "domain": f".{domain}" if domain else host,
            "path": root if root.startswith("/") else path.rpartition("/")[0] or "/", "expires": _until(said, now),
            "httpOnly": "httponly" in said, "secure": "secure" in said,
            "sameSite": {"strict": "Strict", "none": "None"}.get(said.get("samesite", "").lower(), "Lax")}


def _until(said: Mapping[str, str], now: float) -> float:
    """`Max-Age` vale mais que `Expires`. Nunca negativo: -1 quer dizer sem prazo."""
    age = re.fullmatch(r"-?[0-9]{1,18}", said.get("max-age", ""))
    if age:
        return min(now + int(age[0]), now + LONGEST) if int(age[0]) > 0 else 0
    ends = _date(said.get("expires", ""))
    return -1 if ends is None else min(max(0, ends), now + LONGEST)


def _date(text: str) -> float | None:
    """Uma data como os navegadores a leem (RFC 6265, 5.1.1): em qualquer ordem, e sem olhar o fuso. O leitor de datas de e-mail do Python recusa a
    que não diz o fuso, e um cookie apagado com ela continuaria valendo."""
    clock = day = month = year = None
    for piece in re.split(r"[\t -/;-@\[-`{-~]+", text[:200].lower()):
        if clock is None and (found := re.match(r"([0-9]{1,2}):([0-9]{1,2}):([0-9]{1,2})(?![0-9])", piece)):
            clock = found.groups()
        elif day is None and (found := re.match(r"([0-9]{1,2})(?![0-9])", piece)):
            day = int(found[1])
        elif month is None and piece[:3] in _MONTHS:
            month = _MONTHS.index(piece[:3]) + 1
        elif year is None and (found := re.match(r"([0-9]{2,4})(?![0-9])", piece)):
            year = int(found[1]) + (0 if int(found[1]) > 99 else 1900 if int(found[1]) > 69 else 2000)
    if clock is None or day is None or month is None or year is None:
        return None
    with contextlib.suppress(ValueError):  # 30 de fevereiro
        return dt.datetime(year, month, day, *map(int, clock), tzinfo=dt.timezone.utc).timestamp()
    return None
