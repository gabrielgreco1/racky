"""O navegador de um conector de site sem API. Quem chama é `ctx.browser()`:

    with ctx.browser() as page:                     # a página síncrona do Playwright
        page.goto("https://portal.example/shipments")
        yield {"shipments": page.evaluate("...")}

Na nuvem é o Chromium da imagem do Playwright; no Mac, o de um computador do Racky, na janela dele. Abre com os cookies e o mesmo navegador
(user agent) do login que a pessoa fez, e no fim fecha tudo, dê certo ou errado.

Quem recebe o quê:
- Um endereço dos `hosts` do conector: tudo. Só para ele se navega, só ele recebe os cookies, o que a página manda e o que o código manda.
- Outro endereço: nada. O navegador nem abre a conexão, seja página, foto, formulário, `fetch`, websocket, redirecionamento ou `page.request`: o
  único caminho dele até a rede é a `_Door`, que só abre para os `hosts` e não olha quem pediu.
- A exceção é o que enfeita ou faz a página andar: um script, uma folha de estilo ou um quadro de fora, por GET, quando o endereço INTEIRO está
  escrito na página que o próprio site mandou. Um script que quisesse levar um dado para fora teria que inventar um endereço com o dado dentro, e
  esse não está escrito em lugar nenhum. Mesmo assim quem busca é o Racky, sem cookie e sem dizer de que página veio, e entrega pronto ao navegador.
  Um site que monta sozinho o endereço dos scripts dele em outro domínio precisa desse domínio nos `hosts`, onde a pessoa o aprova.

Quando dá errado, o rascunho (`ctx.scratch`) fica com `evidence/page.png`, `page.html` e `requests.json`, sem credencial, e o erro diz o que houve de
verdade: o site pediu login (`SignIn`), mostrou um captcha (`Stop`: o Racky nunca responde um), mandou para outro endereço (`Stop`) ou não
respondeu (`Retry`). O resto sai como veio, com a linha do conector: é a página que mudou.
"""

from __future__ import annotations

import contextlib
import html
import importlib
import json
import os
import re
import signal
import socket
import socketserver
import struct
import sys
import threading
import time
import urllib.parse
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from racky import http, values
from racky.connect import cookies
from racky.engine.worker import ANSWERS, HIDE, PRIVATE_NAME, Context, Retry, SignIn, Stop, execute, unsigned

NO_BROWSER = 'This step needs a browser. Set "runs": "browser" on this node.'
NO_HOSTS = 'A browser only opens the "hosts" of a connector, and this node has none.'
SHARED = Path("/ms-playwright")  # onde a imagem do Racky e a da Microsoft guardam o Chromium
MOST = 500                       # pedidos guardados de cada visita
LOOKS = 5000                     # milissegundos para olhar a página no fim: uma presa num laço não segura o erro
PAGE = 12_000                    # letras do texto da página que o agente lê em `site`: cabe a documentação de uma API pequena
PIECE = 1500                     # letras de cada JSON que o agente lê em `site`
_FROM_OUTSIDE = ("script", "stylesheet", "document")
_DATA = ("document", "xhr", "fetch")
_SIGN_IN = re.compile(r"log[-_]?in|log[-_]?on|sign[-_]?in|auth|sso|entrar|acess[oa]r?|iniciar", re.IGNORECASE)
# O que a página mostra agora, numa pergunta só. Campos escondidos e de senha saem sem valor: é onde moram os segredos de um formulário.
_LOOK = """() => {
  const shown = one => one.checkVisibility() && one.getClientRects().length > 0 && one.getBoundingClientRect().height > 1;
  const inside = [document];
  for (const frame of document.querySelectorAll('iframe')) { try { if (frame.contentDocument) inside.push(frame.contentDocument) } catch {} }
  const any = names => inside.some(one => [...one.querySelectorAll(names)].some(shown));
  const copy = document.documentElement.cloneNode(true);
  for (const one of copy.querySelectorAll('input[type=hidden], input[type=password]')) one.removeAttribute('value');
  for (const one of copy.querySelectorAll('meta[name*=csrf i], meta[name*=token i]')) one.removeAttribute('content');
  return {password: any('input[type=password]'), captcha: any(CAPTCHA), html: ('<!doctype html>\\n' + copy.outerHTML).slice(0, 3e6)};
}""".replace("CAPTCHA", json.dumps(", ".join((
    'iframe[src*="recaptcha/"]:not([src*="size=invisible"])', ".g-recaptcha:not([data-size=invisible])", 'iframe[src*="hcaptcha.com"]', ".h-captcha",
    'iframe[src*="challenges.cloudflare.com"]', ".cf-turnstile", "#challenge-form", "#challenge-running", 'iframe[src*="captcha-delivery.com"]',
    'iframe[src*="arkoselabs.com"]', 'iframe[src*="funcaptcha"]', "#px-captcha"))))


@contextlib.contextmanager
def opened(ctx: Context, job: Mapping[str, Any]) -> Iterator[Any]:
    """A página, pronta para o conector."""
    with _visit(ctx, job) as visit:
        yield visit.page


def site(ctx: Context) -> dict[str, Any]:
    """O que `racky pipeline site` conta de uma página: os pedidos que trouxeram JSON, o melhor primeiro, e o que não foi aberto. A foto e o HTML
    ficam em `evidence/`. Quem chama é `control/computers.py`, dentro do computador."""
    asked, landed = ctx.config["address"], ctx.config.get("landed") or ""
    with _visit(ctx, ctx._job) as visit:
        page = visit.page
        page.goto(asked, wait_until="domcontentloaded")
        for _ in range(2):  # muitas páginas só pedem o dado um instante depois de quietas
            with contextlib.suppress(visit.kit.TimeoutError):  # há página que nunca se cala: vale o que já veio
                page.wait_for_load_state("networkidle", timeout=15_000)
            page.wait_for_timeout(700)
        visit.look()
        if visit.closed() and _same(page.url, asked) and not _same(asked, landed):  # a própria página de entrar não diz se o login vale
            visit.start = ""  # senão `why` troca este erro pelo do login que caiu
            raise Stop(f"{visit.address(page.url)} shows the sign-in form. A sign-in page shows it to everybody, so this does not mean the sign-in is over. " + (
                f"After signing in, the site took the person to {visit.address(landed)}: open that one." if landed else
                "Open a page that is only for people who are signed in."))
        found = sorted(filter(None, map(visit.told, list(visit.answers))), key=lambda one: (-one["rows"], -one["size"]))
        visit.keep()
        text = ""
        with contextlib.suppress(visit.kit.Error):  # uma página sem corpo, como um arquivo aberto direto
            text = re.sub(r"\n{3,}", "\n\n", visit.covered(page.inner_text("body")).strip())
        return {"title": visit.covered(page.title())[:200], "text": text[:PAGE], "whole": len(text) <= PAGE, "address": visit.address(page.url), "requests": found[:20], "refused": sorted(visit.refused)[:20]}


def _same(one: str, other: str) -> bool:
    here, there = (urllib.parse.urlsplit(url) for url in (one, other))
    return (here.hostname, here.path.rstrip("/")) == (there.hostname, there.path.rstrip("/"))


@contextlib.contextmanager
def _visit(ctx: Context, job: Mapping[str, Any]) -> Iterator[_Visit]:
    if not ctx._hosts:
        raise Stop(NO_HOSTS)
    kit = _kit()
    access = job.get("access") or {}
    with _Door(ctx._hosts) as door, _chromium(kit, door.port, ctx.scratch) as browser:
        with contextlib.closing(browser.new_context(user_agent=access.get("agent") or None, service_workers="block", accept_downloads=True,
                                                    viewport={"width": 1440, "height": 900}, timezone_id=ctx.zone.key)) as window:
            window.set_default_timeout(max(1.0, min(30.0, ctx.deadline - time.time())) * 1000)
            window.add_cookies(cookies.live(cookies.reaching(access.get("cookies") or (), ctx._hosts), time.time()))
            with contextlib.closing(http.Client(timeout=15, tries=2, max_body=20 * 1024 * 1024)) as plain:
                visit = _Visit(ctx, job, kit, window, plain)
                try:
                    yield visit
                except Exception as error:
                    visit.look()
                    visit.keep()
                    why = visit.why(error)
                    if why is error:
                        raise
                    raise why from error
                else:
                    visit.look()
                    if why := visit.closed():  # o código não reclamou, mas leu a tela de login: zero linhas passaria por "não há nada novo"
                        visit.keep()
                        raise why
                finally:
                    visit.leave()


class _Visit:
    """Uma visita: a página, o que ela pediu e o que ela mostra no fim."""

    def __init__(self, ctx: Context, job: Mapping[str, Any], kit: Any, window: Any, plain: http.Client):
        self.ctx, self.kit, self.window, self._plain = ctx, kit, window, plain
        self.start = _start(job)                              # a página em que a pessoa entra; "" = este site não pede login
        self.requests: list[dict[str, Any]] = []
        self.answers: list[Any] = []                          # as respostas com dado, para `site`
        self.refused: set[str] = set()                        # os endereços de fora que não abriram
        self._hide = [one for one in (job.get("access") or {}).get("hide") or () if len(one) >= HIDE]
        self._page_sent: Any = None                           # a resposta que trouxe a página de agora
        self._written: str | None = None                      # o que está escrito nela
        self._outside: dict[str, http.Response | None] = {}
        self._going = ""                                      # o último endereço do site que a página pediu
        self._away = ""                                       # para onde o site mandou o navegador, fora dos `hosts`
        self._trouble: tuple[str, int, float | None] | None = None
        self._seen: dict[str, Any] = {}
        window.route("**/*", self._judge)
        window.on("request", self._asked)
        window.on("response", self._answered)
        window.on("requestfailed", self._failed)
        self.page = window.new_page()

    # O que entra e o que sai ------------------------------------------------------------------------------------------------------------
    def _inside(self, url: str) -> bool:
        return cookies.within(url, self.ctx._hosts)

    def _framed(self, request: Any) -> bool:
        """É de dentro de uma página, e não uma janela inteira indo para outro lugar."""
        try:
            return not request.is_navigation_request() or request.frame.parent_frame is not None
        except self.kit.Error:  # uma janela que ainda está nascendo
            return False

    def _moves(self, request: Any) -> bool:
        """É a nossa página indo para outro lugar."""
        try:
            return request.is_navigation_request() and request.frame is self.page.main_frame
        except self.kit.Error:
            return False

    def _judge(self, route: Any) -> None:
        request = route.request
        with contextlib.suppress(self.kit.Error):  # a página pode ter fechado enquanto isso
            if self._inside(request.url):
                route.continue_()
                return
            if request.method == "GET" and request.resource_type in _FROM_OUTSIDE and self._framed(request) and self._is_written(request.url):
                if found := self._fetched(request.url):
                    keep = ("content-type", "access-control-allow-origin")
                    route.fulfill(status=found.status, body=found.body, headers={name: found.headers[name] for name in keep if name in found.headers})
                    return
            route.abort("blockedbyclient")

    def _is_written(self, url: str) -> bool:
        if self._written is None:
            try:
                text = self._page_sent.text() if self._page_sent else ""  # espera a página chegar inteira
            except self.kit.Error:
                text = ""
            self._written = html.unescape(text).replace("\\/", "/")
        short = re.escape(url.partition(":")[2])  # a página pode escrever `//cdn.example/a.js`
        return re.search(rf"""(?<![\w/]){short}(?=["'\s)<>\\]|$)""", self._written) is not None

    def _fetched(self, url: str) -> http.Response | None:
        """Uma vez por endereço: nem quantas vezes ele foi pedido se conta para fora."""
        if url not in self._outside:
            self._outside[url] = None
            with contextlib.suppress(http.HTTPError, http.Unreachable, ValueError):
                self._outside[url] = self._public(url)
        return self._outside[url]

    def _public(self, url: str) -> http.Response | None:
        """Só com https, também depois de um redirecionamento: o roteador da casa, o painel de outro programa e o endereço que dá credencial numa nuvem não têm
        um certificado que valha para o nome pedido."""
        for _ in range(5):
            parts = urllib.parse.urlsplit(url)
            if parts.scheme != "https" and not http.near(parts.netloc):
                return None
            answer = self._plain.get(url, redirects=0, ok=range(200, 400))
            if answer.status < 300 or "location" not in answer.headers:
                return answer
            url = urllib.parse.urljoin(url, answer.headers["location"])
        return None

    # O que aconteceu ----------------------------------------------------------------------------------------------------------------------
    def _asked(self, request: Any) -> None:
        if self._moves(request) and request.url.startswith("http"):
            if self._inside(request.url):
                self._going = request.url
            else:
                self._away = request.url

    def _answered(self, response: Any) -> None:
        request, status = response.request, response.status
        if not self._inside(response.url):
            return
        length = response.headers.get("content-length", "")
        size = int(length) if length.isdecimal() else None
        self._add(request, status=status, size=size)
        if self._moves(request) and not 300 <= status < 400:
            self._page_sent, self._written, self._away, self._trouble = response, None, "", None
        if request.resource_type not in _DATA:
            return
        self.answers = [*self.answers[1 - MOST:], response]
        if status == 401 or status in http.RETRY:
            self._trouble = urllib.parse.urlsplit(response.url).hostname or "", status, http.retry_after(response.headers)
        if len(self.ctx.requests) < 200:  # a mesma forma de `ctx.http`: é o que a tela mostra em "de onde veio esta linha"
            self.ctx.requests.append({"method": request.method, "url": http.without_query(response.url), "status": status,
                                      "seconds": round(max(0.0, request.timing["responseStart"]) / 1000, 3), "at": time.time(), "size": size or 0})

    def _failed(self, request: Any) -> None:
        if not self._inside(request.url):
            self.refused.add(urllib.parse.urlsplit(request.url).netloc.rpartition("@")[2].lower())
        self._add(request, status=None, error=request.failure)

    def _add(self, request: Any, **more: Any) -> None:
        if len(self.requests) < MOST:
            self.requests.append({"method": request.method, "url": request.url, "type": request.resource_type, **more})

    def told(self, response: Any) -> dict[str, Any] | None:
        """Um pedido que trouxe JSON, do jeito que o agente o lê."""
        request = response.request
        try:
            body = response.body()
            data = json.loads(body)
        except (self.kit.Error, ValueError, RecursionError):
            return None
        if not isinstance(data, (dict, list)) or not response.ok:
            return None
        sent = request.post_data_buffer or b""
        own = sorted(name for name in request.headers if name.startswith("x-") or name == "authorization")
        return {"method": request.method, "address": self.address(request.url), "status": response.status, "size": len(body), "rows": _rows(data),
                "piece": self.covered(values.dumps(data))[:PIECE], "sent": self.covered(sent.decode("utf-8", "replace"))[:PIECE], "headers": own}

    # O que a página mostra no fim -----------------------------------------------------------------------------------------------------------
    def look(self) -> None:
        self._seen = {}
        with contextlib.suppress(self.kit.Error):  # fechada, ou presa num laço
            self._seen = self._now().wait_for_function(_LOOK, polling=100, timeout=LOOKS).json_value()

    def _now(self) -> Any:
        """A página em que o código estava: ele pode ter aberto outra janela."""
        return next((page for page in reversed(self.window.pages) if not page.is_closed()), self.page)

    def why(self, error: Exception) -> Exception:
        """O erro que conta o que houve. O mesmo, quando a página só está diferente do que o código esperava."""
        if isinstance(error, SignIn):
            return error
        if why := self.closed(failed=True):
            return why
        if isinstance(error, (Stop, Retry)):
            return error
        if self._away:
            host = urllib.parse.urlsplit(self._away).hostname or "another site"
            return Stop(f'{self._host()} sent the browser to {host}, which is not in the "hosts" of this connector.')
        if self._trouble:
            return Retry(f"{self._trouble[0]} answered {self._trouble[1]}.", self._trouble[2])
        said = str(error)
        if isinstance(error, self.kit.Error) and ("net::ERR_" in said or re.match(r"Page\.(goto|reload): Timeout", said)):
            return Retry(f"{self._host()} did not answer.")
        return error

    def closed(self, *, failed: bool = False) -> Exception | None:
        """O site não deixou entrar: pediu login ou mostrou um captcha."""
        if self.start:
            same = _same(self._now().url, self.start) and _SIGN_IN.search(urllib.parse.urlsplit(self.start).path)
            refused = failed and (self._trouble and self._trouble[1] == 401 or _SIGN_IN.search(http.without_query(self._away)))
            if self._seen.get("password") or same or refused:
                return SignIn(f"{self._host()} asked to sign in again.")
        sent = self._page_sent
        if sent and (sent.headers.get("cf-mitigated") == "challenge" or self._seen.get("captcha") and (failed or sent.status >= 400)):
            return Stop(f"{self._host()} asked for a captcha, and Racky never answers one. "
                        "Open the site yourself, or ask them for another way to get this data.")
        return None

    def _host(self) -> str:
        for url in (self._now().url, self._going, self.start):
            if url and url.startswith("http"):  # a página de erro do Chromium também tem endereço
                return urllib.parse.urlsplit(url).hostname or ""
        return "The site"

    def keep(self) -> None:
        """O que o conserto precisa para ver o que mudou, sem credencial."""
        if self.ctx.scratch is None:
            return
        folder = self.ctx.scratch / "evidence"
        folder.mkdir(exist_ok=True)
        with contextlib.suppress(self.kit.Error):  # não há o que fotografar numa página que já fechou
            self._now().screenshot(path=folder / "page.png", timeout=LOOKS)
        if self._seen:
            (folder / "page.html").write_text(self.covered(self._seen["html"]), "utf-8", "replace")
        asked = [{**one, "url": self.address(one["url"])} for one in self.requests]
        (folder / "requests.json").write_text(json.dumps(asked, ensure_ascii=False, indent=1), "utf-8", "replace")

    def leave(self) -> None:
        """O que o motor guarda de qualquer visita: as últimas respostas com dado e os cookies como o site os deixou."""
        for response in self.answers[-ANSWERS:]:
            with contextlib.suppress(self.kit.Error):  # o navegador já esqueceu o corpo desta
                self.ctx._answered(response.request.method, response.url, response.status, response.body(), response.request.post_data_buffer)
        with contextlib.suppress(self.kit.Error):
            self.ctx._window(self.window.cookies())

    # Sem credencial --------------------------------------------------------------------------------------------------------------------------
    def covered(self, text: str) -> str:
        mine: list[str] = []
        with contextlib.suppress(self.kit.Error):  # o navegador caiu: sobram os segredos que já se conheciam
            mine = [one["value"] for one in self.window.cookies() if one["httpOnly"] or len(one["value"]) >= 16]
        for secret in sorted({one for one in (*self._hide, *mine) if len(one) >= HIDE}, key=len, reverse=True):
            text = text.replace(secret, "••••")
        return unsigned(text)

    def address(self, url: str) -> str:
        """O endereço com a pergunta, que diz como pedir a página 2, e sem o que nela parece credencial."""
        asked = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True)
        kept = [(name, "••••" if value and (PRIVATE_NAME.fullmatch(name) or len(value) > 80) else value) for name, value in asked]
        return self.covered(http.without_query(url) + ("?" + "&".join(f"{name}={value}" for name, value in kept) if kept else ""))


def _start(job: Mapping[str, Any]) -> str:
    """`auth.session.start` do conector, quando este nó usa uma conexão."""
    if not job.get("connection"):
        return ""
    about = json.loads((Path(job["folder"]) / "connector.json").read_text("utf-8"))
    return ((about.get("auth") or {}).get("session") or {}).get("start", "")


def _rows(data: Any) -> int:
    """Quantas linhas a maior lista de objetos tem, em qualquer altura."""
    most, waiting = 0, [data]
    while waiting:
        one = waiting.pop()
        if isinstance(one, list):
            most = max(most, sum(isinstance(row, dict) for row in one))
        waiting += one.values() if isinstance(one, dict) else one if isinstance(one, list) else ()
    return most


# O Chromium -------------------------------------------------------------------------------------------------------------------------------
def _kit() -> Any:
    for name in ("playwright", "patchright"):  # a imagem pequena do computador do Racky só tem o segundo, que é o mesmo com outro nome
        with contextlib.suppress(ImportError):
            return importlib.import_module(f"{name}.sync_api")
    raise Stop(NO_BROWSER)


@contextlib.contextmanager
def _chromium(kit: Any, port: int, scratch: Path | None) -> Iterator[Any]:
    try:
        play = kit.sync_playwright().start()
    except OSError:  # o sandbox do Mac não deixa abrir outro programa
        raise Stop(NO_BROWSER) from None
    try:
        browser = _launched(kit, play, port, scratch)
        try:
            yield browser
        finally:
            with contextlib.suppress(kit.Error):  # ele pode ter caído antes
                browser.close()
    finally:
        play.stop()


def _launched(kit: Any, play: Any, port: int, scratch: Path | None) -> Any:
    screen = re.fullmatch(r":(\d+)(\.\d+)?", os.environ.get("DISPLAY", ""))
    seen = screen is not None and Path(f"/tmp/.X11-unix/X{screen[1]}").exists()
    whole = Path(play.chromium.executable_path)
    if not whole.exists():  # o patchright do computador procura o Chromium de outra versão
        whole = max(SHARED.glob("chromium-*/chrome-linux*/chrome"), default=whole)
    for path in (whole,) if seen else (None, whole):  # sem janela, o Chromium pequeno, que só a imagem do Playwright tem
        try:
            return play.chromium.launch(headless=not seen, executable_path=path, proxy={"server": f"socks5://127.0.0.1:{port}"},
                                        downloads_path=scratch and scratch / "downloads",
                                        args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp",  # uma chamada de vídeo não passa pelo intermediário
                                              "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"])  # nem perguntar o nome: o nome pode ser o dado
        except kit.Error as error:
            if "Executable doesn't exist" not in str(error):
                raise Retry(f"The browser did not open. {str(error).splitlines()[0][:300]}") from None
    raise Stop(NO_BROWSER)


class _Door(socketserver.ThreadingTCPServer):
    """O único caminho do Chromium até a rede (SOCKS5). O nome do endereço chega inteiro aqui, sem passar pelo DNS; quem abre a conexão é `http.dial`,
    que no Mac passa pelo intermediário do computador."""

    daemon_threads = True

    def __init__(self, hosts: list[str]):
        super().__init__(("127.0.0.1", 0), _Knock)
        self.hosts, self.port = hosts, self.server_address[1]
        self.live: set[socket.socket] = set()
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True, name="racky-door").start()

    def __exit__(self, *_: object) -> None:
        self.shutdown()
        self.server_close()
        for one in list(self.live):
            _hang_up(one)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """O Chromium desiste de conexões o tempo todo."""


class _Knock(socketserver.StreamRequestHandler):
    server: _Door

    def handle(self) -> None:
        with contextlib.suppress(OSError, struct.error, ValueError):
            _, ways = struct.unpack("BB", self.rfile.read(2))
            self.rfile.read(ways)
            self.wfile.write(b"\5\0")
            _, what, _, kind = struct.unpack("4B", self.rfile.read(4))
            raw = self.rfile.read({1: 4, 4: 16}.get(kind) or self.rfile.read(1)[0])
            host = raw.decode("ascii").lower() if kind == 3 else socket.inet_ntop(socket.AF_INET if kind == 1 else socket.AF_INET6, raw)
            port = struct.unpack(">H", self.rfile.read(2))[0]
            if what != 1 or not cookies.within(f"https://{f'[{host}]' if ':' in host else host}:{port}", self.server.hosts):
                self._say(2)
                return
            try:
                there = http.dial(host, port, 20)
            except OSError:
                self._say(5)
                return
            with there:
                there.settimeout(None)
                self.server.live |= {there, self.connection}
                try:
                    self._say(0)
                    back = threading.Thread(target=_pour, args=(there, self.connection), daemon=True)
                    back.start()
                    _pour(self.connection, there)
                    back.join()
                finally:
                    self.server.live -= {there, self.connection}

    def _say(self, code: int) -> None:
        self.wfile.write(bytes((5, code, 0, 1)) + bytes(6))


# Num computador do Racky ------------------------------------------------------------------------------------------------------------------
SECRET = "RACKY_JOB_"  # o que é segredo do pedido vem no ambiente, em pedaços: um valor do Linux não passa de 128 KB
QUIET = 60.0           # segundos sem sinal do serviço até este processo sair sozinho


def main() -> None:
    """Um pedido só, dentro de um computador: quem o prepara e lê o que sai é `control/computers.py`. A pasta dele é o primeiro argumento, e tem
    `job.json` (com as pastas escritas a partir dela), `alive` (o serviço muda o que está nele enquanto espera) e `messages.jsonl`."""
    work = Path(sys.argv[1])
    job = json.loads((work / "job.json").read_text("utf-8"))
    job |= json.loads("".join(os.environ.pop(name) for name in sorted(os.environ) if name.startswith(SECRET)) or "{}")
    for name in ("folder", "scratch", "packages"):
        if job.get(name):
            job[name] = str(work / job[name])
    job["keep"] = {source: str(work / file) for source, file in (job.get("keep") or {}).items()}
    threading.Thread(target=_leave_with, args=(work / "alive",), daemon=True).start()
    signal.alarm(max(1, int(job["deadline"] - time.time())) + 15)  # quem mata no prazo é o serviço: isto é para quando ele já morreu
    with (work / "messages.jsonl").open("a", encoding="utf-8", errors="surrogatepass") as out:
        for message in execute(job):
            out.write(values.dumps(message) + "\n")
            out.flush()


def _leave_with(alive: Path) -> None:
    """Sem o serviço ninguém lê a resposta. A hora do computador e a do Mac podem não ser a mesma: o que conta é o arquivo mudar."""
    last, since = None, time.monotonic()
    while True:
        try:
            now = alive.read_text()
        except OSError:  # ele já apagou a pasta
            break
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since > QUIET:
            break
        time.sleep(1)
    os._exit(1)  # o Playwright percebe e fecha o Chromium


def _pour(source: socket.socket, target: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while part := source.recv(65536):
            target.sendall(part)
    _hang_up(source)
    _hang_up(target)


def _hang_up(one: socket.socket) -> None:
    with contextlib.suppress(OSError):
        one.shutdown(socket.SHUT_RDWR)
