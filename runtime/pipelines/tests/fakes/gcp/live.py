"""As ferramentas oficiais do Google que já estão neste computador: o emulador do Firestore e o próprio `gcloud`, sempre sem conta.

Nada é baixado. O emulador é o que o Firebase guarda em `~/.cache/firebase/emulators`.
"""

from __future__ import annotations

import contextlib
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

from racky.places.gcp.session import GCLOUD
from tests.fakes.gcp.cloud import PERSON


def missing_firestore() -> str:
    if not _jar():
        return "the official Firestore emulator is not on this computer"
    try:
        subprocess.run(["java", "-version"], capture_output=True, check=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return "Java is not on this computer"
    return ""


@contextlib.contextmanager
def firestore() -> Iterator[str]:
    """O endereço do emulador, que some no fim."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    with tempfile.TemporaryDirectory() as folder, open(Path(folder, "log"), "wb") as log:
        with subprocess.Popen(["java", "-jar", str(_jar()), "--host", "127.0.0.1", "--port", str(port)], cwd=folder, stdout=log, stderr=log) as run:
            try:
                _wait(f"http://127.0.0.1:{port}/", run)
                yield f"http://127.0.0.1:{port}/v1"
            finally:
                run.terminate()


def missing_gcloud() -> str:
    if not shutil.which("gcloud"):
        return "gcloud is not on this computer"
    return "" if shutil.which("sandbox-exec") else "only macOS can keep gcloud away from the internet here"


def gcloud(folder: Path, url: str, token: str) -> str:
    """Um programa que chama o `gcloud` deste computador preso em `folder`: sem ler o login da pessoa, sem escrever fora dali e sem falar com
    ninguém além da conta de mentira em `url`. Ele não faz login: `gcloud auth` quem responde é o próprio programa."""
    rules, program = folder / "rules.sb", folder / "gcloud"
    rules.write_text(_RULES.format(folder=folder.resolve(), home=Path.home().resolve()))
    ports = {"IAM": "iam", "CLOUDRESOURCEMANAGER": "projects", "STORAGE": "storage/storage/v1", "PUBSUB": "pubsub", "FIRESTORE": "firestore",
             "SECRETMANAGER": "secrets", "CLOUDSCHEDULER": "scheduler", "ARTIFACTREGISTRY": "artifacts", "SERVICEUSAGE": "apis",
             "WORKLOADIDENTITY": "agents"}
    places = {f"CLOUDSDK_API_ENDPOINT_OVERRIDES_{name}": f"{url}/{port}/" for name, port in ports.items()}
    # No Cloud Run ele põe a região na frente do endereço, que deixa de ser 127.0.0.1: quem traz o pedido de volta é o `http_proxy`.
    env = {"PATH": "/usr/bin:/bin", "HOME": folder, "TMPDIR": folder, "CLOUDSDK_CONFIG": folder / "config", "PYTHONDONTWRITEBYTECODE": "1",
           "CLOUDSDK_PYTHON": sys.executable, **places, "CLOUDSDK_API_ENDPOINT_OVERRIDES_RUN": "http://run.test/run_v1/", "http_proxy": url,
           "https_proxy": "http://127.0.0.1:9", "no_proxy": "127.0.0.1",  # na porta 9 não há ninguém
           "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true", "CLOUDSDK_CORE_CHECK_GCE_METADATA": "false",
           **({"CLOUDSDK_AUTH_ACCESS_TOKEN": token} if token else {}), **GCLOUD}
    words = ["sandbox-exec", "-f", rules, "env", "-i", *(f"{name}={value}" for name, value in env.items()), shutil.which("gcloud")]
    program.write_text(f"""#!/bin/sh
case "$1 $2" in
    "auth list") echo {PERSON}; exit;;
    "auth print-access-token") echo {token}; exit;;
esac
exec {shlex.join(map(str, words))} "$@"
""")
    program.chmod(0o755)
    return str(program)


_RULES = """(version 1)
(allow default)
(deny network*)
(allow network* (remote ip "localhost:*"))
(allow network* (local ip "localhost:*"))
(deny file-read* (subpath "{home}/.config") (subpath "{home}/.boto"))
(deny file-write*)
(allow file-write* (subpath "{folder}") (literal "/dev/null") (literal "/dev/stdout") (literal "/dev/stderr") (literal "/dev/tty"))
"""


def _jar() -> Path | None:
    return max(Path.home().glob(".cache/firebase/emulators/cloud-firestore-emulator-*.jar"), default=None)


def _wait(url: str, run: subprocess.Popen[bytes]) -> None:
    end = time.monotonic() + 40
    while time.monotonic() < end and run.poll() is None:
        with contextlib.suppress(OSError):
            urllib.request.urlopen(url, timeout=2).close()
            return
        time.sleep(0.2)
    raise RuntimeError("the Firestore emulator did not start")
