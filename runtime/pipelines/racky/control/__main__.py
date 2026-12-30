"""O processo do serviço: uma linha entra, uma linha sai, e ele vive enquanto a entrada estiver aberta (`06-servico.md`, "Partida").

A linha que entra tem a chave do app: nunca vem por argumento nem por variável de ambiente. A entrada fechar é o único aviso de que o app acabou, e
vale também quando ele cai.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import logging.handlers
import os
import re
import secrets
import signal
import sys
import threading
import time
from pathlib import Path
from typing import IO, Any

from racky.control.parts import Dev
from racky.control.server import Problem, Server
from racky.control.service import assemble
from racky.control.store import save

LINE = 64 * 1024          # bytes da linha do app
WAIT = 10.0               # segundos que o serviço antigo tem para sair
END = 4.5                 # segundos para fechar tudo: o app dá 5
LOG = 5 * 1024 * 1024
WEB = Path(__file__).resolve().parents[2] / "web"
KEY = re.compile(r"[A-Za-z0-9_-]{43}")
log = logging.getLogger("racky.control")


class Cannot(Exception):
    """Não dá para ligar. O texto vai para a tela."""


def main() -> None:
    ask = argparse.ArgumentParser(prog="start.py")
    ask.add_argument("--home", required=True, type=Path)
    home = ask.parse_args().home.expanduser().resolve() / "pipelines"
    os.umask(0o077)
    life, out = _pipes()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, _stop)
    code = 1
    try:
        code = _run(home, life, out)
    except Cannot as error:
        _say(out, {"ready": False, "error": str(error)})
    except SystemExit:
        code = 0
    except Exception as error:
        log.exception("Pipelines could not start")
        text = error.text if isinstance(error, Problem) else f"Pipelines could not start ({type(error).__name__}). The details are in service.log."
        _say(out, {"ready": False, "error": text})
    logging.shutdown()
    os._exit(code)            # uma thread presa na rede não segura a saída: o que importava já fechou


def _run(home: Path, life: IO[bytes], out: IO[str]) -> int:
    line = life.readline(LINE)
    if not line:              # o app morreu antes de falar
        return 0
    app_key, version, automation = _asked(line)
    try:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = open(home / "service.lock", "ab")          # a trava é do processo: solta sozinha quando ele acaba, seja como for
    except OSError as error:
        raise Cannot(f"Racky cannot write in {home}: {error.strerror}.") from None
    _alone(lock)
    token = secrets.token_urlsafe(32)
    _log_to(home / "service.log", (app_key, token))
    about = home / "service.json"
    port = _port(about)
    control = os.environ.get("RACKY_CONTROL_DEV") == "1"
    programs = os.environ.get("RACKY_CONTROL_PROGRAMS") if control else None
    service = assemble(home, Path.home() / "Racky" / "pipelines", version=version, dev=Dev(automation, control, Path(programs) if programs else None), log=log)
    server = Server(service, WEB, port=port, app_key=app_key, agent_token=token, log=log.info)
    service.parts.gate = server.gate
    try:
        service.open()
        server.start()
        save(about, json.dumps({"pid": os.getpid(), "port": server.port, "agent_token": token, "version": version}).encode())
        log.info("ready: version %s, port %d", version, server.port)
        _say(out, {"ready": True, "port": server.port})
        while life.read1(LINE):                           # nada mais vem por aqui: só o fim
            pass
    finally:
        _close(about, server, service, version)
    return 0


def _pipes() -> tuple[IO[bytes], IO[str]]:
    """A entrada e a saída ficam só com a gente. Um programa filho recebe as duas vazias: um que as usasse estaria falando com o app."""
    life, out = os.fdopen(os.dup(0), "rb"), os.fdopen(os.dup(1), "w", encoding="ascii")
    empty = os.open(os.devnull, os.O_RDWR)
    os.dup2(empty, 0)
    os.dup2(empty, 1)
    os.close(empty)
    return life, out


def _say(out: IO[str], what: dict[str, Any]) -> None:
    try:
        out.write(json.dumps(what) + "\n")
        out.flush()
    except OSError:           # o app já foi embora: a entrada diz o mesmo
        pass


def _stop(*_: Any) -> None:
    raise SystemExit(0)


def _asked(line: bytes) -> tuple[str, str, bool]:
    try:
        said = json.loads(line)
        app_key, version, automation = said["app_key"], said["version"], said.get("automation", False)
        if not line.endswith(b"\n") or not KEY.fullmatch(app_key) or not isinstance(version, str) or not isinstance(automation, bool):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Cannot("Racky and its pipelines do not understand each other. Update Racky, then try again.") from None
    return app_key, version, automation


def _alone(lock: IO[bytes]) -> None:
    until = time.monotonic() + WAIT
    while True:
        try:
            return fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= until:
                raise Cannot("Another Racky is already running pipelines on this Mac. Quit it, then try again.") from None
            time.sleep(0.1)


def _port(about: Path) -> int:
    """A de ontem: assim um endereço salvo no navegador continua valendo. 0 = sorteia."""
    try:
        port = json.loads(about.read_bytes())["port"]
        return port if isinstance(port, int) and 1024 <= port < 65536 else 0
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _close(about: Path, server: Server, service: Any, version: str) -> None:
    """Primeiro ninguém mais entra; depois cada peça guarda o que tem. O que não couber no prazo volta na próxima partida."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    end = threading.Timer(END, os._exit, (0,))
    end.daemon = True
    end.start()
    try:
        save(about, json.dumps({"port": server.port, "version": version}).encode())
    except (OSError, Problem):
        log.exception("service.json was not cleaned")
    shut = threading.Thread(target=server.stop, daemon=True)      # espera a volta de cada porta: junto com o resto, não antes
    shut.start()
    service.close()
    shut.join(1.5)
    log.info("closed")


class _Clean(logging.Formatter):
    """As chaves desta partida nunca entram no registro, venham de onde vierem."""

    def __init__(self, keys: tuple[str, ...]):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self._keys = keys

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for key in self._keys:
            text = text.replace(key, "***")
        return text


def _log_to(file: Path, keys: tuple[str, ...]) -> None:
    logging.raiseExceptions = False       # disco cheio não pode virar texto na saída de erro
    keep = logging.handlers.RotatingFileHandler(file, maxBytes=LOG, backupCount=1, encoding="utf-8", errors="replace")
    file.chmod(0o600)
    keep.setFormatter(_Clean(keys))
    logging.basicConfig(level=logging.INFO, handlers=[keep], force=True)

    def stopped(what: threading.ExceptHookArgs) -> None:
        log.error("A thread stopped: %s", what.thread.name if what.thread else "", exc_info=what.exc_value)
    threading.excepthook = stopped


if __name__ == "__main__":
    main()
