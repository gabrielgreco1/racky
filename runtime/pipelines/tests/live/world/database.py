"""Um Postgres só deste mundo: pasta própria, porta livre, só em 127.0.0.1, com usuário e senha feitos agora.

Usa os programas que já estão no computador e não encosta em servidor nenhum que exista: não olha serviços nem pastas de dados dos outros.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

from tests.live.world.site import listen

_NEEDS = ("initdb", "postgres", "psql")
_PLACES = ("/opt/homebrew/opt/postgresql*/bin", "/usr/local/opt/postgresql*/bin", "/Applications/Postgres.app/Contents/Versions/*/bin",
           "/Library/PostgreSQL/*/bin", "/usr/lib/postgresql/*/bin", "/usr/pgsql-*/bin", "/opt/local/lib/postgresql*/bin")
# Se este processo morrer de repente, o cano da entrada fecha, o `read` volta e o Postgres recebe o sinal: servidor órfão não existe.
_WATCH = 'exec 3<&0; "$@" 3<&- & child=$!; { read -r _ <&3; kill -INT $child; } 2>/dev/null & exec 3<&-; wait $child'


def programs() -> Path | None:
    """A pasta com os programas do Postgres: a do PATH, ou a versão mais nova dos lugares de costume."""
    def places() -> Iterator[Path]:
        if found := shutil.which("postgres"):
            yield Path(found).parent
        yield from sorted((one for pattern in _PLACES for one in Path("/").glob(pattern[1:])), key=_version, reverse=True)
    return next((place for place in places() if all((place / name).is_file() for name in _NEEDS)), None)


def _version(place: Path) -> int:
    return max((int(digits) for part in place.parts if (digits := "".join(filter(str.isdigit, part.partition(".")[0])))), default=0)


class Database:
    def __init__(self, folder: Path, bin: Path, port: int = 0):
        self.bin, self.data, self.log = bin, folder / "data", folder / "postgres.log"
        self.port = _free(port)
        self.user, self.password, self.name = "northwind", secrets.token_urlsafe(18), "northwind"
        self._process: subprocess.Popen[bytes] | None = None
        self._env = {"PATH": "/usr/bin:/bin", "HOME": str(folder), "LC_ALL": "C", "PGPASSFILE": str(folder / "none")}
        folder.mkdir(mode=0o700)
        self._run("initdb", "-D", str(self.data), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C", "-N")
        # Daqui em diante só entra quem tem senha, e o `postgres` não tem: ninguém é administrador, como num banco alugado.
        (self.data / "pg_hba.conf").write_text("host all all 127.0.0.1/32 scram-sha-256\n")
        self._run("postgres", "--single", "-j", "-D", str(self.data), "postgres", said=(  # a senha vai pela entrada, nunca num argumento
            f"CREATE ROLE {self.user} LOGIN PASSWORD '{self.password}';\n\nCREATE DATABASE {self.name} OWNER {self.user};\n\n"))

    @property
    def url(self) -> str:
        return f"postgresql://{self.user}:{self.password}@127.0.0.1:{self.port}/{self.name}"

    def up(self) -> None:
        if self._process:
            return
        _free(self.port)
        state = self.data / "postmaster.pid"
        state.unlink(missing_ok=True)
        with self.log.open("ab") as log:
            self._process = subprocess.Popen(
                ["/bin/sh", "-c", _WATCH, "postgres", str(self.bin / "postgres"), "-D", str(self.data), "-p", str(self.port),
                 "-c", "listen_addresses=127.0.0.1", "-c", "unix_socket_directories=", "-c", "fsync=off", "-c", "max_connections=40"],
                stdin=subprocess.PIPE, stdout=log, stderr=log, env=self._env, start_new_session=True)
        until = time.monotonic() + 20
        # O servidor escreve na pasta dele como está (8ª linha): perguntar pela porta podia dar com o Postgres de outra pessoa.
        while not state.is_file() or state.read_text().splitlines()[7:8] != ["ready   "]:
            if self._process.poll() is not None or time.monotonic() > until:
                self.down()
                raise RuntimeError(f"Postgres did not start: {self.log.read_text('utf-8', 'replace')[-600:]}")
            time.sleep(0.03)

    def down(self) -> None:
        process, self._process = self._process, None
        if not process:
            return
        assert process.stdin
        process.stdin.close()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

    def psql(self, sql: str) -> str:
        """Roda um comando como o usuário do pipeline e devolve o que ele escreveu, sem enfeite."""
        return self._run("psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", str(self.port), "-U", self.user,
                         "-d", self.name, "-f", "-", said=sql, PGPASSWORD=self.password)

    def rows(self, sql: str) -> list[dict[str, Any]]:
        """As linhas de uma consulta. Dinheiro volta como Decimal, data e hora como texto ISO."""
        text = self.psql(f"SELECT coalesce(json_agg(line), '[]') FROM ({sql.rstrip().rstrip(';')}) AS line;")
        return json.loads(text, parse_float=Decimal)

    def _run(self, name: str, *words: str, said: str = "", **env: str) -> str:
        done = subprocess.run([self.bin / name, *words], input=said, env=self._env | env, capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise RuntimeError(f"{name}: {done.stderr.strip()[-600:]}")
        return done.stdout


def _free(port: int) -> int:
    """`port` se ninguém a usa, ou uma livre quando é 0."""
    with listen(port) as door:
        return door.getsockname()[1]
