"""A prova com um Claude Code ou um Codex de VERDADE (`--agent codex`): uma frase, e o pipeline no ar, sem ninguém escrever código por ele.

O mundo de mentira, o serviço de verdade e, no lugar do script de `test_whole_mac`, o Claude Code deste Mac com o que o app entrega a uma sessão de
pipeline: a habilidade, os tipos de subagente e as permissões de `PipelineInjection.swift`. A pessoa é este programa: responde o que lhe perguntam com o que
ela sabe, entra nas contas, lê e aprova. Quem diz se a tabela está certa é o mundo. Depois o site muda, e o conserto também é de um agente de verdade.

Gasta o plano de quem roda, e leva perto de uma hora: por isso não é um `test_*.py` e nada o chama sozinho.

    python3 -m tests.live.agent_run --racky <pasta do app>/Contents/Helpers/racky --log <pasta nova>

O agente não recebe os ajustes, os servidores MCP nem a memória de quem roda, e ninguém responde a um pedido de permissão: o que não está liberado
pelo Racky é negado, e aparece no fim.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.parse
from pathlib import Path
from typing import Any

from tests.live import proof
from tests.live.test_whole_mac import ASK, NAME, READS, RUNTIME, Life
from tests.live.world import World

COLUMNS = "order_id, customer_email, total, ordered_at, status, supplier_cost, carrier_status, shipped_at, delivered_at, is_late"
CLOUDS = ["Bash(aws *)", "Bash(gcloud *)", "Bash(az *)"]
# As de `PipelineInjection.claudeLock`
LOCK = ["--restricted", "--strict-mcp-config", "--disable-slash-commands", "--no-chrome", "--permission-mode", "acceptEdits", "--tools", "Read,Edit,Write,Glob,Grep"]


class Session:
    """Uma sessão do Claude Code: um processo só, uma mensagem por vez, e o que ele faz empurrado ao serviço como o app faz."""

    def __init__(self, life: Real, id: str, args: dict[str, Any]):
        self.life, self.id, self.denied, self.turns, self.cost = life, id, [], 0, 0.0
        self.log = (life.log / f"{id}-{args['mode']}.jsonl").open("w", encoding="utf-8")
        folder = Path(args["folder"])
        env = {name: os.environ[name] for name in ("HOME", "USER", "SHELL", "TMPDIR", "LANG") if name in os.environ}
        helper = str(life.helper.parent)
        env |= {"PATH": f"{helper}:{Path(life.claude).parent}:/usr/bin:/bin:/usr/sbin:/sbin", "RACKY_HOME": str(life.home / "racky"), "RACKY_PANE_ID": f"t-{id}"}
        command = [life.claude, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--setting-sources", "project,local"]
        self.process = subprocess.Popen([*command, *(LOCK if args["mode"] == "repair" else self._building(folder))], cwd=folder, env=env, text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        threading.Thread(target=self._read, daemon=True).start()
        self.say(args["prompt"])

    def _building(self, folder: Path) -> list[str]:
        here = Path(tempfile.mkdtemp(prefix="launch-", dir=self.life.home))
        skill = here / "plugin-pipelines/skills/racky-pipelines"
        shutil.copytree(RUNTIME / "agents/skill", skill)
        about = here / "plugin-pipelines/.claude-plugin/plugin.json"
        about.parent.mkdir()
        about.write_text('{"name": "racky-pipelines", "version": "1.0.0", "description": "Build and change Racky pipelines."}')
        types = {}
        for file in sorted((RUNTIME / "agents/types").glob("*.md")):
            _, head, text = file.read_text("utf-8").split("---", 2)
            said = dict(line.split(": ", 1) for line in head.strip().splitlines())
            types[said["name"]] = {"description": said["description"], "prompt": text.strip(), "disallowedTools": ["Skill", "Agent"]}
        allow = ["Bash(racky pipeline *)", f"Edit(/{folder}/**)", "WebFetch", "WebSearch", f"Read(/{here}/**)",
                 f"Read(/{self.life.repairs}/**)", f"Edit(/{self.life.repairs}/*/code/**)"]
        settings = here / "settings.json"
        settings.write_text(json.dumps({"permissions": {"allow": allow, "deny": CLOUDS}}))
        return ["--strict-mcp-config", "--permission-prompts", "none", "--settings", str(settings), "--plugin-dir", str(here / "plugin-pipelines"), "--agents", json.dumps(types)]

    def say(self, text: str) -> None:
        if self.process.poll() is not None or self.process.stdin is None or self.process.stdin.closed:
            return                                               # a prova acabou
        self.life.tell(f"→ {self.id}", text)
        self._push("working", "")
        self.process.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}) + "\n")
        self.process.stdin.flush()

    def end(self) -> None:
        with contextlib.suppress(OSError):
            self.process.stdin.close()  # type: ignore[union-attr]
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def _push(self, state: str, said: str) -> None:
        with contextlib.suppress(AssertionError, OSError):       # o serviço já fechou
            self.life.app.push(f"session/{self.id}", {"state": state, "text": "", "said": said[:19_000]})

    def _read(self) -> None:
        assert self.process.stdout
        for line in self.process.stdout:
            self.log.write(line)
            self.log.flush()
            try:
                event = json.loads(line)
            except ValueError:
                self.life.tell(self.id, line.strip())
                continue
            self._heard(event)
        self.life.tell(self.id, f"the session ended ({self.process.wait()})")
        self.log.close()
        self._push("ended", "")

    def _heard(self, event: dict[str, Any]) -> None:
        inside = "  " if event.get("parent_tool_use_id") else ""
        if event["type"] == "assistant":
            for part in event["message"]["content"]:
                if part["type"] == "text" and not inside:
                    self.life.tell(self.id, part["text"])
                elif part["type"] == "tool_use":
                    given = part["input"]
                    self.life.tell(self.id, f"{inside}[{part['name']}] {given.get('command') or given.get('file_path') or given.get('description') or given.get('url') or ''}")
        elif event["type"] == "system" and event.get("subtype") == "init":
            self._push("working", "")                            # também quando um subagente em segundo plano acaba e o acorda
        elif event["type"] == "result":
            self.turns, self.cost = self.turns + 1, event.get("total_cost_usd") or self.cost
            self.denied += [f"{one['tool_name']}: {json.dumps(one['tool_input'])[:300]}" for one in event.get("permission_denials") or ()]
            self._push("failed" if event.get("is_error") else "idle", str(event.get("result") or ""))


class Codex(Session):
    """O mesmo com o Codex: um `codex app-server`, que fica aberto como no app, com a conversa e os subagentes dela dentro."""

    # As de `PipelineInjection.codexFeaturesOff`
    OFF = ["shell_tool", "unified_exec", "code_mode", "apps", "plugins", "remote_plugin", "hooks", "multi_agent", "multi_agent_v2", "browser_use", "browser_use_external",
           "in_app_browser", "computer_use", "image_generation", "view_image", "standalone_web_search", "skill_mcp_dependency_install", "memories", "worktrees"]

    def __init__(self, life: Real, id: str, args: dict[str, Any]):
        self.life, self.id, self.denied, self.turns, self.cost = life, id, [], 0, 0.0
        self.log = (life.log / f"{id}-{args['mode']}.jsonl").open("w", encoding="utf-8")
        self.folder, self.thread, self.turn, self.last, self.waiting = Path(args["folder"]), "", "", "", [args["prompt"]]
        self.asked, self.turning, self.opening, self.models, self.lock = 0, 0, 0, 0, threading.RLock()
        self.threads = set[str]()                                # a conversa e as dos subagentes: saem do histórico de quem roda no fim
        env = {name: os.environ[name] for name in ("HOME", "USER", "SHELL", "TMPDIR", "LANG") if name in os.environ}
        env |= {"PATH": f"{life.helper.parent}:{Path(life.codex).parent}:/usr/bin:/bin:/usr/sbin:/sbin", "RACKY_HOME": str(life.home / "racky"), "RACKY_PANE_ID": f"t-{id}"}
        pairs = [*(self._locked() if args["mode"] == "repair" else self._open()), *(f"mcp_servers.{name}.enabled=false" for name in _servers())]
        self.process = subprocess.Popen([life.codex, "app-server", *(part for pair in pairs for part in ("-c", pair))], cwd=self.folder, env=env, text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        life.tell(f"→ {id}", args["prompt"])
        self._push("working", "")
        threading.Thread(target=self._read, daemon=True).start()
        self._send("initialize", {"clientInfo": {"name": "racky-proof", "title": "Racky", "version": "1"}})
        self._send("initialized", None)
        self.start = {"cwd": str(self.folder), "approvalPolicy": "never", "sandbox": "read-only" if args["mode"] == "repair" else "workspace-write"}
        self.models = self._send("model/list", {})                          # o da conta, e não o que estiver nos ajustes de quem roda

    def _open(self) -> list[str]:
        """O que `codexArguments` e `codexInstructions` dão a uma sessão que constrói."""
        here = Path(tempfile.mkdtemp(prefix="launch-", dir=self.life.home))
        pairs = ["allow_login_shell=false", "sandbox_workspace_write.network_access=true", f"projects={{{json.dumps(str(self.folder))}={{trust_level=\"trusted\"}}}}"]
        for file in sorted((RUNTIME / "agents/types").glob("*.md")):
            _, head, text = file.read_text("utf-8").split("---", 2)
            said = dict(line.split(": ", 1) for line in head.strip().splitlines())
            (here / f"{said['name']}.toml").write_text(f"developer_instructions = {_toml(text.strip())}\n", "utf-8")
            pairs += [f"agents.{said['name']}.description={_toml(said['description'])}", f"agents.{said['name']}.config_file={_toml(str(here / (said['name'] + '.toml')))}"]
        return [*pairs, "developer_instructions=" + _toml((RUNTIME / "agents/skill/SKILL.md").read_text("utf-8").split("---", 2)[2].strip())]

    def _locked(self) -> list[str]:
        files = f'{{command={_toml(str(self.life.helper))},args=["files","--folder",{_toml(str(self.folder))}],enabled=true,default_tools_approval_mode="approve"}}'
        return ["allow_login_shell=false", *(f"features.{name}=false" for name in self.OFF), 'web_search="disabled"', f"mcp_servers.racky-files={files}",
                f"projects={{{json.dumps(str(self.folder))}={{trust_level=\"untrusted\"}}}}"]

    def _send(self, method: str, params: Any) -> int:
        with self.lock:
            self.asked += 1
            line = {"method": method} | ({"id": self.asked, "params": params} if params is not None else {})
            with contextlib.suppress(OSError, ValueError):
                self.process.stdin.write(json.dumps(line) + "\n")  # type: ignore[union-attr]
                self.process.stdin.flush()  # type: ignore[union-attr]
            return self.asked

    def say(self, text: str) -> None:
        self.life.tell(f"→ {self.id}", text)
        self._push("working", "")
        with self.lock:
            self.waiting.append(text)
            self._next()

    def _next(self) -> None:
        """No terminal, o que chega no meio da vez entra nela."""
        with self.lock:
            if not self.waiting or not self.thread or (self.turning and not self.turn):
                return
            given = {"threadId": self.thread, "input": [{"type": "text", "text": "\n\n".join(self.waiting)}]}
            self.waiting = []
            if self.turn:
                self._send("turn/steer", given | {"expectedTurnId": self.turn})
            else:
                self.turning = self._send("turn/start", given)

    def _heard(self, event: dict[str, Any]) -> None:
        method, params = event.get("method"), event.get("params") or {}
        if "id" in event and method:                             # um pedido de permissão: ninguém responde que sim
            self.denied.append(f"{method}: {json.dumps(params)[:200]}")
            answer = {"decision": "decline"} if method.startswith("item/") else {"decision": "denied"}
            self.process.stdin.write(json.dumps({"id": event["id"], "result": answer}) + "\n")  # type: ignore[union-attr]
            self.process.stdin.flush()  # type: ignore[union-attr]
            return
        if "id" in event:
            if event.get("error"):
                self.life.tell(self.id, f"refused: {json.dumps(event['error'])[:400]}")
            elif event["id"] == self.models:
                self.opening = self._send("thread/start", self.start | {"model": next(one["id"] for one in event["result"]["data"] if one.get("isDefault"))})
            elif event["id"] == self.opening:
                self.thread = event["result"]["thread"]["id"]
                self._next()
            return
        mine, item = params.get("threadId") in (self.thread, None), params.get("item") or {}
        self.threads |= {params["threadId"]} if params.get("threadId") else set()
        if method == "turn/started" and mine:
            with self.lock:
                self.turn, self.turning = params["turn"]["id"], 0
                self._push("working", "")
                self._next()
        elif method == "turn/completed" and mine:
            with self.lock:
                self.turn, self.turning, self.turns = "", 0, self.turns + 1
                error = (params["turn"].get("error") or {}).get("message")
                if error:
                    self.life.tell(self.id, f"the turn failed: {error[:500]}")
                if not self.waiting:
                    self._push("failed" if error else "idle", error or self.last)
                self._next()
        elif method == "thread/status/changed" and not mine:
            self.life.tell(self.id, f"  a subagent is {params['status'].get('type')}")
        elif method == "item/completed":
            self._item(item, "" if mine else "  ")

    def end(self) -> None:
        for thread in sorted(self.threads - {self.thread}) + [self.thread] * bool(self.thread):
            self._send("thread/delete", {"threadId": thread})
        time.sleep(3)
        super().end()

    def _item(self, item: dict[str, Any], inside: str) -> None:
        kind = item.get("type")
        if kind == "agentMessage":
            self.last = self.last if inside else item.get("text") or ""
            self.life.tell(self.id, f"{inside}{item.get('text')}"[: 300 if inside else None])
        elif kind not in ("reasoning", "userMessage"):
            about = item.get("command") or [one.get("path") for one in item.get("changes") or ()] or f"{item.get('tool') or item.get('query') or ''} {item.get('prompt') or ''}"
            self.life.tell(self.id, f"{inside}[{kind}] {about}"[:500] + (f" → {item['exitCode']}" if item.get("exitCode") else ""))
            if item.get("status") in ("failed", "declined") and kind != "commandExecution":
                self.denied.append(f"{kind}: {str(about)[:200]}")


def _servers() -> list[str]:
    """Só os nomes dos servidores MCP de quem roda, para desligar cada um."""
    config = Path.home() / ".codex/config.toml"
    return sorted(tomllib.loads(config.read_text("utf-8")).get("mcp_servers", {})) if config.is_file() else []


def _toml(text: str) -> str:
    """Um texto TOML entre aspas: as de JSON servem, menos o DEL, que aqui não aparece."""
    return json.dumps(text, ensure_ascii=False)


class Real(Life):
    """O `Life` de `test_whole_mac`, com o agente e a pessoa de verdade no lugar do script."""

    def __init__(self, test: unittest.TestCase, folder: Path, world: World, helper: Path, log: Path):
        self.told = 0     # perguntas abertas que a pessoa já respondeu
        self.codex = shutil.which("codex") or ""
        self.helper, self.log, self.claude, self.sessions, self.closed = helper, log, shutil.which("claude") or "", {}, False
        self.began, self._line, self._said = time.monotonic(), threading.Lock(), (log / "story.txt").open("w", encoding="utf-8")
        super().__init__(test, folder, world)

    def tell(self, who: str, text: str) -> None:
        with self._line:
            self._said.write(f"{time.monotonic() - self.began:6.0f} s  {who}: {text}\n")
            self._said.flush()

    def _session(self, args: dict[str, Any]) -> dict[str, Any]:
        id = f"s-{len(self.sessions) + 1}"
        self.sessions[id] = (Codex if args["provider"] == "codex" else Session)(self, id, args)
        return {"session": id, "terminal": f"t-{id}", "state": "working", "text": None}

    def _told(self, args: dict[str, Any]) -> dict[str, Any]:
        self.sessions[args["session"].removeprefix("t-")].say(args["text"])
        return {"how": "typed"}

    def _window(self, args: dict[str, Any]) -> dict[str, Any]:
        """A janela abre onde o agente mandou, que pode ser a capa do site: a pessoa acha a área do cliente."""
        browser, carrier = proof.Browser(), self.about["carrier"]
        if urllib.parse.urlsplit(args["address"]).netloc != urllib.parse.urlsplit(carrier["url"]).netloc:
            self.closed = True   # um site em que ela não tem senha: fecha a janela, e espera o agente dizer melhor o que é
            return {"state": "closed"}
        browser.go(args["address"])
        if "usuario" not in browser.form.fields:
            browser.go(urllib.parse.urljoin(args["address"], "/entrar"))
        browser.fill(usuario=carrier["user"], senha=carrier["password"])
        return {"cookies": browser.cookies(), "agent": "Mozilla/5.0 (Macintosh) Racky", "at": browser.address}

    # A pessoa ---------------------------------------------------------------------------------------------------------------------------
    def facts(self) -> str:
        """O que a dona da loja sabe. Vai inteiro em cada resposta: ela não sabe a que pergunta o agente dá mais valor."""
        shop, mail, carrier = self.about["shop"], self.about["mail"], self.about["carrier"]
        return (f"The shop is Northwind Bikes, {shop['url']} . Its API is documented at {shop['docs']} (it only opens on this Mac). "
                f"The price lists come to my mailbox {mail['user']}, on our own mail server (IMAP, not Gmail or Outlook), attached to e-mails of our supplier Rolamar, tabela@rolamar.example. The newest list is worth for "
                f"every order, also the old ones. The carrier is Andorim, {carrier['url']} , I enter with a user and a password. The table is called orders and goes "
                f"to our own Postgres, with one row per order and these columns: {COLUMNS}. customer_email in small letters without spaces, supplier_cost is the sum "
                "of quantity times cost of the items, status as the shop writes it, carrier_status as the carrier writes it, orders without a delivery have these "
                "empty, and orders deleted in the shop leave the table. An order is late (is_late) when the date the carrier promised passed and it did not arrive, "
                "or it arrived after it. Tell me here, on this Mac. I want everything as fresh as possible: ask every minute.")

    def life(self) -> list[str]:
        """Uma olhada da pessoa na tela: responde, entra e aprova o que houver. Devolve o que fez."""
        did = []
        for one in self.ask("GET", f"/api/agent/{NAME}")["questions"]:
            if one["answer"] is None:
                options = one["options"]
                if options:           # o banco é Postgres, e a caixa não é do Gmail nem do Outlook
                    answer = next((option for true in ("postgres", "imap", "other") for option in options if true in re.findall(r"\w+", option.lower())), options[0])
                else:                 # quem já contou tudo não conta de novo
                    self.told += 1
                    answer = self.facts() if self.told <= 4 else "I told you all I know. Do what you think is best and say on the screen what you did."
                self.tell("question", f"{one['text']} {one['options'] or ''}")
                self.click("answer", question=one["id"], text=answer)
                did.append("answer")
        for need in self.ask("GET", "/api/home")["needs"]:
            kind, given = need["id"].partition(":")[2], need["action"].get("args") or {}
            if need["pipeline"] != NAME or kind == "question":
                continue
            if kind.startswith("sign-in"):
                self.tell("person", f"signs in to {given['node']}: {need['text']}")
                self.enter(given["node"])
            elif kind == "plan" and need["text"] in ("Plan ready", "New code ready"):
                time.sleep(READS)
                self.approve(f"where/{given['node']}/plan", "plan.approve", 20)
                self.tell("person", "approved the plan")
            elif kind.startswith("fix"):
                self.approve(f"steps/{given['node']}/fix", "fix.approve", 20)
                self.tell("person", f"approved the fix of {given['node']}")
            else:
                self.tell("screen", f"{kind}: {need['text']}")
                continue
            did.append(kind)
        return did

    def enter(self, node: str) -> None:
        mail, shop, base = self.about["mail"], self.about["shop"], self.about["postgres"]
        id = self.click("sign_in", node=node)["open"].removeprefix("sign-in/")

        def done() -> bool:
            if self.closed:
                self.closed = False
                self.tell("person", f"closed the window of {node}: there is no password for it")
                return True
            sheet = self.ask("GET", f"/api/sign-in/{id}")
            asked = {field["id"] for field in sheet["fields"] or ()}
            known = {**base, "port": str(base["port"])} if "database" in asked else {**mail, "host": f"{mail['host']}:{mail['tls_port']}"} if "host" in asked else shop
            if sheet["state"] == "failed":
                self.tell("sheet", json.dumps(sheet, ensure_ascii=False))
                self.test.fail(f"the sign-in of {node}: {sheet['text']}")
            button = next((one for one in sheet["actions"] if one["style"] == "primary"), None)
            if sheet["state"] in ("app", "key", "window", "confirm") and button:
                self.ask("POST", f"/api/sign-ins/{id}", {"id": button["id"], "args": button.get("args") or {}, "values": {name: str(known[name]) for name in asked & known.keys()}})
            return sheet["state"] == "done"
        self.until(done, 60, f"the sign-in of {node}", every=0.5)

    @property
    def repairs(self) -> Path:
        return self.home / f"racky/pipelines/{NAME}/repairs"

    def _wrong(self) -> list[str]:
        """Aqui a tabela tem os nomes que a pessoa pediu, e não os de `reference/`."""
        try:
            return self.world.compare(proof.table(self.world)) + self.world.failures
        except Exception as error:  # noqa: BLE001  antes da primeira gravação não há tabela
            return [str(error)]

    def _still(self) -> list[str]:
        """`is_late` está certa hoje. E amanhã, sem nada novo dos apps? Só se o passo marcou com `ctx.again` o dia de cada pedido que ainda não chegou."""
        today = time.strftime("%Y-%m-%d")
        coming = [order for order in self.world.business.orders.values() if (sent := self.world.business.shipment(order)) and not sent.delivered and str(sent.promised) >= today]
        with contextlib.closing(sqlite3.connect(f"file:{self.home}/racky/pipelines/{NAME}/state.sqlite3?mode=ro", uri=True)) as state:
            [[marked]] = state.execute("select count(*) from docs where part like 'when:%'")
        return [f"is_late will not change by itself: {len(coming)} orders are on their way, and the step marked no date"] if coming and not marked else []

    def follow(self, over: Any, minutes: float, what: str) -> None:
        """A pessoa olha de tempos em tempos até a tabela estar certa."""
        end, last = time.monotonic() + minutes * 60, ""
        while not over():
            self.life()
            now = self.ask("GET", f"/api/agent/{NAME}")["state"]["text"] + " | " + "; ".join(self._wrong()[:3] or self._still())
            if now != last:
                self.tell("table", now)
                last = now
            if self.failed:
                self.test.fail(f"{what}: {self.failed}")
            if time.monotonic() > end:
                self.test.fail(f"{what}: not in {minutes:g} min. {self._why()}")
            time.sleep(4)
        self.tell("RIGHT", f"{what}, after {(time.monotonic() - self.began) / 60:.1f} min")


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("--racky", type=Path, required=True, help="o `racky` de um app montado")
    ask.add_argument("--log", type=Path, required=True, help="uma pasta nova: a história, as sessões e o que o agente escreveu")
    ask.add_argument("--agent", choices=("claude", "codex"), default="claude")
    ask.add_argument("--minutes", type=float, default=60)
    given = ask.parse_args()
    given.log.mkdir(parents=True)
    test, life = unittest.TestCase(), None
    with tempfile.TemporaryDirectory(prefix="racky-agent-") as temp:
        folder = Path(temp).resolve()
        with World(folder / "world", seed=7) as world:
            try:
                life = Real(test, folder, world, given.racky.resolve(), given.log.resolve())
                life.ask("POST", "/api/pipelines", {"ask": ASK, "place": "mac", "client": "Northwind", "name": NAME, "agent": given.agent})
                life.follow(lambda: life._wrong() == [] and life._still() == [], given.minutes, "from one sentence to the right table")
                world.next_day(shuffle=True)
                world.price_list()
                life.follow(lambda: life._wrong() == [], 10, "the next day, with a new price list")
                world.carrier.change_layout()
                world.next_day()
                life.follow(lambda: life._wrong() == [] and not life.broken(), 25, "the site changed, and an agent repaired it")
                print(f"OK in {(time.monotonic() - life.began) / 60:.0f} min")
                return 0
            except AssertionError as error:
                print("NOT YET:", " ".join(str(error).split())[:3000])
                return 1
            finally:
                if life:
                    for id, session in life.sessions.items():
                        print(f"{id}: {session.turns} turns, {session.cost:.2f} USD if it were paid by use; denied: {session.denied or 'nothing'}")
                        session.end()
                    for name, left in (("folder", life.home / f"user/Racky/pipelines/{NAME}"), ("service", life.home / f"racky/pipelines/{NAME}")):
                        with contextlib.suppress(OSError, shutil.Error):
                            shutil.copytree(left, given.log / name, ignore=shutil.ignore_patterns(".git", "*.sock"))
                test.doCleanups()


if __name__ == "__main__":
    sys.exit(main())
