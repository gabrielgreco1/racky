"""API de ações do runtime: HTTP/1.1 mínimo sobre asyncio, `POST /v1/<op>` com JSON, autenticada por token de arquivo.

Contrato `X-Racky-Runtime: 2` (07 CS-125). Erros: `{"error": <code>, "message": ..., "details": {...}}`. Só `/v1/health`
é aberto. Escritas (open, click, type, ...) são serializadas; leituras (read, screenshot, status, tabs list, cookies get,
eval) não disputam o lock (CS-193).

Navegador parado (backlog 21): com `RACKY_BROWSER_IDLE_S=<segundos>`, sem chamada do agente, sem viewer e sem controle humano
por esse tempo o Chromium é fechado e volta na próxima chamada, como no início sob demanda. As consultas de fundo do app
(miniatura, status, abas, cookies) são respondidas do que foi guardado, sem acordá-lo. DESLIGADO por padrão: medido numa VM real
(12/2026), fechar o Chromium não devolve memória ao Mac (o balão do Virtualization.framework não devolve página já usada); o
ganho é só o próximo pico da mesma VM reaproveitar o que ele ocupava (1640 MB em vez de 2038 MB num job de 1200 MB).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from typing import Any

from . import API_VERSION
from .browser import BrowserSession, OpError
from .lease import AGENT, Lease
from .vnc import Tickets, VncBridge

READS = {"read", "screenshot", "status", "eval", "frame", "selection"}
MAX_BODY = 48 * 1024 * 1024
# Consultas de fundo do app: não contam como uso do navegador (a miniatura chega a 1 por segundo).
BACKGROUND = {"frame", "status", "selection"}
# Chamadas do agente cujo resultado chega inteiro a ele: a primeira depois de um reinício leva o aviso `browser_resumed`.
NOTIFIED = {"open", "read", "click", "type", "press", "select", "scroll", "wait", "eval", "back", "forward", "reload", "upload", "tabs"}
IDLE_CLOSE_S = float(os.environ.get("RACKY_BROWSER_IDLE_S", "0") or 0)  # 0 (padrão) = nunca fecha
OPS = ("open", "read", "screenshot", "click", "type", "press", "select", "scroll", "wait", "eval", "cookies", "tabs", "back",
       "forward", "reload", "download", "upload", "status", "mode", "lease", "vnc_ticket", "frame", "selection")


class RuntimeServer:
    def __init__(self, browser: BrowserSession, token: str | None, display, idle_close_s: float = IDLE_CLOSE_S, clock=time.monotonic):
        self.browser = browser
        self.token = token
        self.display = display  # objeto com `.mode` e `set_mode(m)` (Openbox liga/desliga)
        self.lease = Lease(browser.write_lock)
        self.tickets = Tickets()
        self.bridge = VncBridge(self.lease, self.tickets)
        self._launching = asyncio.Lock()
        # O gravador de rede pergunta ao lease quem manda; ao assumir, o humano marca as páginas abertas como dele.
        browser.lease_state = lambda: self.lease.state
        self.lease.listeners.append(lambda state: browser.mark_human() if state != AGENT else None)
        self.idle_close_s = idle_close_s
        self.clock = clock
        self.last_activity = clock()
        self.inflight = 0  # chamadas de navegador em curso
        self._suspending = False
        self._kept_for: list[str] = []

    @property
    def browser_state(self) -> str:
        return "on" if self.browser.ready else ("starting" if self._launching.locked() else "off")

    async def ensure_browser(self, skip_active: bool = False) -> None:
        """Liga a tela e o Chromium quando alguém precisa deles (a primeira vez, ou depois de fechado por estar parado);
        chamadas simultâneas esperam o mesmo início, e quem chega no meio de um fechamento espera ele acabar."""
        if self.browser.ready and not self._suspending:
            return
        async with self._launching:
            if self.browser.ready:
                return
            await self.display.start_xvfb()
            await self.browser.start()
            resumed = self.browser.suspended is not None
            await self.browser.restore(skip_active=skip_active)
            self.last_activity = self.clock()  # quem acabou de ligar não fecha de novo antes de um período parado inteiro
            print(f"runtime: browser ligado sob demanda{' (estava fechado por inatividade)' if resumed else ''}", flush=True)

    # ----- navegador parado ---------------------------------------------------------------------------------------------------
    async def close_if_idle(self) -> bool:
        """Fecha o Chromium se ninguém o usa há `idle_close_s`: nenhuma chamada do agente, nenhum viewer ligado, lease com o
        agente e nenhuma página com estado que um reload perderia. Qualquer dúvida mantém o navegador."""
        now = self.clock()
        if self.idle_close_s <= 0 or not self.browser.ready or self._suspending or self.inflight or self._launching.locked():
            return False
        if self.lease.state != AGENT or self.bridge.active:
            self.last_activity = now  # com gente olhando ou no controle, o tempo parado só começa a contar quando ela sai
            return False
        idle = now - self.last_activity
        if idle < self.idle_close_s:
            return False
        blockers = self.browser.idle_blockers()
        if blockers:
            if blockers != self._kept_for:
                print(f"runtime: browser parado há {idle:.0f}s mas mantido: {'; '.join(blockers[:4])}", flush=True)
            self._kept_for = blockers
            return False
        self._suspending = True  # sem await desde as checagens: quem chegar agora espera em `ensure_browser`
        try:
            async with self._launching:
                closed = await self.browser.suspend(idle)
        finally:
            self._suspending = False
        self._kept_for = []
        if closed:
            print(f"runtime: browser fechado depois de {idle:.0f}s parado (volta na próxima chamada)", flush=True)
        return closed

    async def idle_watch(self) -> None:
        if self.idle_close_s <= 0:
            return
        while True:
            await asyncio.sleep(max(1.0, min(30.0, self.idle_close_s / 4)))
            try:
                await self.close_if_idle()
            except Exception as exc:  # nunca derruba o servidor por causa da economia de memória
                print(f"runtime: verificação de inatividade falhou: {type(exc).__name__}", flush=True)

    def passive_when_off(self, op: str, args: dict) -> dict | None:
        """Consultas de fundo do app (miniatura, status, abas, cookies, seleção) não acordam o navegador desligado."""
        if self.browser.ready:
            return None
        action = args.get("action")
        saved = self.browser.suspended
        if saved is not None:
            # Fechado por estar parado: responde do que foi guardado (as abas e os cookies continuam existindo para quem pergunta).
            active = next((t for t in saved["tabs"] if t["active"]), None) or {}
            if op == "status":
                return {"ready": False, "browser": self.browser_state, "suspended": True, "url": active.get("url"),
                        "title": active.get("title"), "tabs": len(saved["tabs"]), "lease": self.lease.state}
            if op == "frame":
                return {**saved["frame"], "suspended": True} if saved.get("frame") else {"browser": self.browser_state, "suspended": True}
            if op == "tabs" and action == "list":
                return {"tabs": self.browser.suspended_tabs(), "suspended": True}
            if op == "cookies" and action in ("get", "export"):
                cookies = saved["cookies"]
                if args.get("domain"):
                    bare = args["domain"].lstrip(".")
                    cookies = [c for c in cookies if c["domain"].lstrip(".").endswith(bare)]
                return {"cookies": cookies}
        if op == "status":
            return {"ready": False, "browser": self.browser_state}
        if op == "frame":
            return {"browser": self.browser_state}
        if op == "selection":
            return {"text": ""}
        if op == "tabs" and action == "list":
            return {"tabs": []}
        if op == "cookies" and action in ("get", "export") and not self.browser.has_saved_cookies():
            return {"cookies": []}
        return None

    def _authorized(self, headers: dict[str, str]) -> bool:
        supplied = headers.get("authorization", "")
        if not self.token or not supplied.lower().startswith("bearer "):
            return False
        return hmac.compare_digest(supplied[7:].strip().encode(), self.token.encode())

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            except Exception:
                return
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = (lines[0].split(" ") + ["", ""])[:3]
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, _, v = line.partition(":")
                    headers[k.strip().lower()] = v.strip()
            if method == "GET" and target.split("?")[0] == "/v1/vnc":
                await self.bridge.serve(reader, writer, target, headers)  # autenticado pelo ticket, não pelo token
                return
            length = int(headers.get("content-length", "0") or 0)
            if length > MAX_BODY:
                await self._send(writer, 413, {"error": "invalid_argument", "message": "body too large"})
                return
            body = await asyncio.wait_for(reader.readexactly(length), 60) if length else b""
            status, payload = await self.route(method, target.split("?")[0], headers, body)
            await self._send(writer, status, payload)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _send(self, writer, status: int, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        writer.write((f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n"
                      f"X-Racky-Runtime: {API_VERSION}\r\nConnection: close\r\n\r\n").encode() + data)
        await writer.drain()

    async def _lease(self, args: dict) -> dict:
        action = args.get("action", "status")
        if action == "status":
            return self.lease.snapshot()
        if action in ("take", "force_take"):
            return await self.lease.take(min(float(args.get("wait_s", 10)), 30.0), force=action == "force_take")
        if action == "give":
            return self.lease.give(args.get("note"))
        if action == "consume_note":
            return self.lease.consume_note()
        raise OpError("invalid_argument", "action must be status, take, force_take, give or consume_note")

    async def route(self, method: str, path: str, headers: dict[str, str], body: bytes) -> tuple[int, Any]:
        if method == "GET" and path == "/v1/health":
            # `ready`: a API responde e o navegador sobe quando pedirem. `browser` diz se ele está ligado de fato.
            return 200, {"ok": True, "ready": True, "browser": self.browser_state, "display": self.display.mode, "api": API_VERSION}
        if not self._authorized(headers):
            return 401, {"error": "unauthorized", "message": "missing or invalid token"}
        if method != "POST" or not path.startswith("/v1/"):
            return 404, {"error": "not_found", "message": "unknown route"}
        op = path[len("/v1/"):]
        if op not in OPS:
            return 404, {"error": "not_found", "message": f"unknown operation {op}"}
        try:
            args = json.loads(body) if body else {}
            if not isinstance(args, dict):
                raise ValueError("JSON object required")
        except ValueError as exc:
            return 400, {"error": "invalid_argument", "message": str(exc)}
        # Uso de verdade reinicia o tempo parado; a miniatura, o status e a conferência do lease que o app faz sozinho, não.
        background = op in BACKGROUND or (op == "lease" and args.get("action") == "status")
        if not background:
            self.last_activity = self.clock()
        self.inflight += 1
        try:
            if op == "mode":
                if args.get("display") == "desktop":
                    await self.ensure_browser()
                return 200, await self.display.set_mode(args.get("display"))
            if op == "vnc_ticket":
                await self.ensure_browser()  # quem abre a tela ao vivo quer ver (e poder assumir) o navegador
                await self.display.ensure_vnc()
                return 200, self.tickets.issue()
            if op == "lease":
                return 200, await self._lease(args)
            if self._suspending:
                # Chegou no meio de um fechamento: espera ele acabar. Uma consulta de fundo (a miniatura vem a cada segundo) é então
                # respondida do que foi guardado; sem esta espera ela reabriria o navegador que acabou de fechar.
                async with self._launching:
                    pass
            passive = self.passive_when_off(op, args)
            if passive is not None:
                return 200, passive
            await self.ensure_browser(skip_active=op == "open")
            fn = getattr(self.browser, op)
            if op in READS or (op == "tabs" and args.get("action") == "list") or (op == "cookies" and args.get("action") in ("get", "export")):
                result = await fn(args)
                if op == "status" and isinstance(result, dict):
                    result = {**result, "lease": self.lease.state}
                return 200, self._with_resume_note(op, args, result)
            return 200, self._with_resume_note(op, args, await self.lease.run_write(fn, args))
        except OpError as exc:
            return exc.status, {"error": exc.code, "message": exc.message, "details": exc.details}
        except Exception as exc:
            name = type(exc).__name__
            if "Timeout" in name:
                return 408, {"error": "timeout", "message": str(exc).split("\n")[0][:300]}
            # Playwright: seletor inválido, elemento não encontrado etc. Sem stack nem valores internos.
            return 400, {"error": "invalid_argument", "message": f"{name}: {str(exc).splitlines()[0][:300] if str(exc) else ''}"}
        finally:
            self.inflight -= 1
            if not background:
                self.last_activity = self.clock()

    def _with_resume_note(self, op: str, args: dict, result):
        """O navegador foi fechado parado e reaberto: a primeira chamada do agente que devolve o resultado inteiro leva o aviso
        (as páginas foram recarregadas; nada some em silêncio)."""
        note = self.browser.resumed
        if note is None or op not in NOTIFIED or (op == "tabs" and args.get("action") == "list") or not isinstance(result, dict):
            return result
        self.browser.resumed = None
        return {**result, "browser_resumed": note}
