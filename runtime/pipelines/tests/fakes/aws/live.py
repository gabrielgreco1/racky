"""Ferramentas de fora para os testes de `tests/live/`: moto, botocore, cfn-lint e a `aws` oficial, de pastas temporárias e pelo `uvx`.

Nada aqui conhece a conta da pessoa: a casa, a configuração e as credenciais são pastas vazias, e o endereço é sempre 127.0.0.1.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

HOME = Path(tempfile.gettempdir()) / "racky-live-tools"
CACHE = Path(os.environ.get("UV_CACHE_DIR") or HOME / "uv-cache")
MOTO, BOTOCORE, CFN_LINT = "moto[server]==5.2.7", "botocore==1.45.8", "cfn-lint==1.64.0"
CLI = "awscli @ https://awscli.amazonaws.com/awscli-2.44.8.tar.gz"  # no PyPI só existe a versão 1; este é o pacote da própria AWS
KEY = "testing-only"
_BY_PROFILE = ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "DEFAULT_REGION")
# O moto não conhece estes comandos. A própria `aws` confere o pedido e devolve uma resposta de exemplo, sem ligar para ninguém.
AWS = f"""#!/bin/sh
case "$1 $2" in "lambda get-account-settings" | "freetier get-account-plan-state") set -- "$@" --generate-cli-skeleton output ;; esac
exec uvx --python 3.12 --from "{CLI}" aws "$@"
"""


def missing() -> str:
    """O que falta para rodar; vazio quando dá."""
    return "" if shutil.which("uvx") else "uvx is not installed"


def clean_env(folder: Path, **more: str) -> dict[str, str]:
    """O ambiente de um programa de fora: sem a casa da pessoa e com credencial de mentira."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config").touch()
    (folder / "credentials").touch()
    return {"PATH": os.environ["PATH"], "HOME": str(folder), "TMPDIR": tempfile.gettempdir(), "UV_CACHE_DIR": str(CACHE),
            **{name: os.environ[name] for name in ("UV_OFFLINE",) if name in os.environ},
            "AWS_CONFIG_FILE": str(folder / "config"), "AWS_SHARED_CREDENTIALS_FILE": str(folder / "credentials"), "AWS_PAGER": "",
            "AWS_ACCESS_KEY_ID": KEY, "AWS_SECRET_ACCESS_KEY": KEY, "AWS_DEFAULT_REGION": "us-east-1", "AWS_EC2_METADATA_DISABLED": "true",
            **more}


def signed_in(folder: Path, url: str) -> dict[str, str]:
    """O ambiente de um Mac que tem a `aws` e um perfil só, `acme`, que fala com o moto em `url`."""
    env = {name: value for name, value in clean_env(folder, AWS_ENDPOINT_URL=url).items() if name[4:] not in _BY_PROFILE}
    (folder / "config").write_text("[profile acme]\nregion = us-east-1\n")
    (folder / "credentials").write_text(f"[acme]\naws_access_key_id = {KEY}\naws_secret_access_key = {KEY}\n")
    program = folder / "bin/aws"
    program.parent.mkdir()
    program.write_text(AWS)
    program.chmod(0o755)
    return {**env, "PATH": f"{program.parent}:{env['PATH']}"}


def python(script: str, given: str, *packages: str) -> str:
    """Roda um script num Python separado que tem os pacotes. A entrada vai por stdin."""
    tools = [word for package in packages for word in ("--with", package)]
    with tempfile.TemporaryDirectory() as folder:
        done = subprocess.run(["uvx", "--python", "3.12", *tools, "python", "-I", "-c", script], input=given, capture_output=True,
                              text=True, timeout=300, env=clean_env(Path(folder)))
    if done.returncode:
        raise AssertionError(done.stderr[-4000:])
    return done.stdout


@contextlib.contextmanager
def moto() -> Iterator[str]:
    """O endereço de um moto novo e vazio."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with tempfile.TemporaryDirectory() as folder, open(Path(folder) / "log", "w+b") as log:
        program = str(Path(__file__).with_name("moto_server.py"))
        server = subprocess.Popen(["uvx", "--python", "3.12", "--with", MOTO, "python", "-I", program, "-H", "127.0.0.1", "-p", str(port)],
                                  stdout=log, stderr=log, env=clean_env(Path(folder) / "home"))
        address = f"http://127.0.0.1:{port}"
        try:
            for _ in range(600):
                if server.poll() is not None:
                    log.seek(0)
                    raise AssertionError(log.read().decode()[-4000:])
                with contextlib.suppress(OSError):
                    urllib.request.urlopen(f"{address}/moto-api/data.json", timeout=2).close()
                    break
                time.sleep(0.2)
            yield address
        finally:
            server.terminate()
            server.wait(20)
