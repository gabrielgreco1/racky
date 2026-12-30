"""Roda código escrito pelo modelo num processo filho, sem ambiente e sem rede. É o `Code` do juiz, com as mesmas mensagens do `worker`.

É a segunda parede, e fica dentro do próprio processo: não é um sandbox do sistema. A que vale é o papel do juiz na nuvem, que não alcança nada além dos
arquivos deste conserto; e antes desta há as travas (`uses.py`), que recusam sem rodar o que está fora da lista. Aqui o Python avisa antes de cada coisa que
faz com o mundo (`sys.addaudithook`), e só passa o que uma prova honesta precisa: ler a pasta dela, o Python e o Racky, escrever no rascunho e importar o que
só faz contas. Qualquer outro aviso acaba o processo na hora, sem lançar: um erro mostraria a quem o pegasse o quadro de quem vigia. Do que o Python não
avisa (escrever num arquivo já aberto, perguntar o tamanho de um) esta parede não sabe, nem do que faz um pacote com código nativo. Tudo que o filho escreve é dado.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from racky import values
from racky.repair import uses

LINE, WHOLE = 64 * 1024 * 1024, 256 * 1024 * 1024   # bytes de uma mensagem, e de um pedido inteiro
MEMORY = 768 * 1024 * 1024    # de cada um dos dois lados: cabem com o juiz nos 2 GiB do contêiner. Só o Linux obedece: o macOS não limita isto
_START = "import sys; sys.path.insert(0, {root!r}); from racky.repair import cage; cage.main()"
_ROOT = str(Path(__file__).resolve().parents[2])
# Os avisos que uma prova honesta dá, medidos no Python 3.11, 3.12 e 3.14 (`tests/test_repair_cage.py`). Os de arquivo e de `import` ainda são conferidos um a um
_FINE = frozenset(("compile", "exec", "builtins.id", "time.sleep", "sys._getframe", "sys._getframemodulename", "function.__new__"))
_FILES = frozenset(("open", "os.listdir", "os.scandir"))
_INSIDE = {"object.__getattr__": frozenset(("__code__", "__defaults__", "__kwdefaults__", "f_code", "tb_frame")),       # `inspect.signature`, e onde um erro aconteceu
           "object.__setattr__": frozenset(("__bases__", "__defaults__", "__doc__", "__module__", "__qualname__"))}     # `namedtuple` e `dataclass`
_CHANGES = frozenset(("os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.utime"))
# Do Python, o que ainda pode ser aberto depois da trava. O resto do que o motor usa já está aberto antes dela
_CALM = frozenset({*(name.partition(".")[0] for name in uses.MODULES), *uses.KNOWN, "encodings", "unicodedata"} - {"os", "racky"})
_AHEAD = ("_strptime", "encodings.idna", "encodings.latin_1", "encodings.cp1252", "encodings.utf_16", "encodings.utf_8_sig", "encodings.ascii", "encodings.punycode", "encodings.raw_unicode_escape",
          "encodings.unicode_escape", "linecache", "tokenize", "traceback", "html.entities", "xml.etree.ElementTree", "stringprep", "racky.connect.auth", "racky.connect.mcp", "racky.connect.pg",
          "racky.repair.replay", "racky.engine.browser")
# O que chama uma função nossa sem aviso, no meio de quem vigia, ou mexe em outro processo
_SHUT = ("gc", "signal", "_signal", "_posixsubprocess", "subprocess", "resource", "_socket", "socket")
# Criam um arquivo em qualquer lugar, ou uma thread que continua depois do pedido, e o Python (o 3.11, no caso da thread) não avisa
_SILENT = {"os": ("mkfifo", "mknod"), "posix": ("mkfifo", "mknod"), "_thread": ("start_new_thread", "start_new", "start_joinable_thread"),
           "threading": ("_start_new_thread", "_start_joinable_thread")}


class Cage:
    """Um processo para um lado da prova: o código velho e o novo nunca dividem um. `room`: a pasta que ele lê; só escreve em `room/scratch`."""

    def __init__(self, room: Path):
        self._room, self.scratch = room, room / "scratch"
        self.scratch.mkdir(parents=True, exist_ok=True)
        self._process: subprocess.Popen[bytes] | None = None

    def run(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        """Um pedido. Quem estoura o tempo ou derruba o processo recebe um erro como outro qualquer."""
        process = self._process = self._process if self._process and self._process.poll() is None else self._begun()
        assert process.stdin and process.stdout
        late = threading.Event()

        def stop() -> None:
            late.set()
            process.kill()
        timer = threading.Timer(max(0.1, float(job["deadline"]) - time.time()), stop)
        timer.daemon = True
        timer.start()
        ended = False
        try:
            with contextlib.suppress(BrokenPipeError):
                process.stdin.write(values.dumps({**job, "scratch": str(self.scratch)}).encode() + b"\n")
                process.stdin.flush()
            left = WHOLE
            while (line := process.stdout.readline(LINE)).endswith(b"\n") and (left := left - len(line)) > 0:
                message = _message(line)
                if "end" in message:
                    ended = True
                    return
                yield message
                if "refused" in message:       # quem vigia acabou com ele
                    return
            text = "This did not finish in time." if late.is_set() else "The program stopped in the middle of this."
            yield {"error": {"kind": "bug", "text": text, "after": None}}
        finally:
            timer.cancel()
            if not ended:          # parou no meio: o que ele ainda ia escrever seria lido como a resposta do próximo pedido
                self.close()

    def close(self) -> None:
        process, self._process = self._process, None
        if process:
            process.kill()
            for pipe in (process.stdin, process.stdout):
                with contextlib.suppress(OSError):
                    pipe.close() if pipe else None
            process.wait()

    def _begun(self) -> subprocess.Popen[bytes]:
        """Na Lambda o Python só abre com a pasta das bibliotecas dele em `LD_LIBRARY_PATH`. É a única variável, e não vem do nosso ambiente."""
        return subprocess.Popen([sys.executable, "-I", "-B", "-c", _START.format(root=_ROOT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, cwd=self._room, env={"LD_LIBRARY_PATH": f"{sys.base_prefix}/lib"}, close_fds=True)


def _message(line: bytes) -> dict[str, Any]:
    """Uma mensagem, só com as formas que quem lê espera."""
    broken = {"error": {"kind": "bug", "text": "The program wrote something that is not an answer.", "after": None}}
    try:
        found = json.loads(line)
    except (ValueError, RecursionError):
        return broken
    if not isinstance(found, dict) or not all(isinstance(found.get(name, {}), dict) for name in ("page", "error", "done")):
        return broken
    page = found.get("page")
    if page is not None and not (isinstance(page.get("tables"), dict) and all(_batch(one) for one in page["tables"].values())):
        return broken
    value = found.get("value")
    if value is not None and not (_batch(value) or isinstance(value, dict) and all(map(_batch, value.values()))):
        return broken
    return broken if "error" in found and not isinstance(found["error"].get("text"), str) else found


def _batch(one: Any) -> bool:
    return isinstance(one, dict) and isinstance(one.get("types") or {}, dict) and isinstance(one.get("rows"), list) and all(isinstance(row, dict) for row in one["rows"])


# Dentro do processo filho ----------------------------------------------------------------------------------------------------------------
def main() -> None:
    import gc
    import importlib
    import resource
    import sysconfig
    import tempfile
    import zoneinfo

    from racky.engine import worker
    for name in (*_AHEAD, *uses.MODULES, *sorted(uses.KNOWN)):
        importlib.import_module(name)
    for limit, most in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, 64 * 1024 * 1024), (resource.RLIMIT_NOFILE, 128), (resource.RLIMIT_NPROC, 0),
                        (resource.RLIMIT_CPU, 900), (resource.RLIMIT_DATA, MEMORY)):
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(limit, (most, most))
    room = os.getcwd()
    tempfile.tempdir = f"{room}/scratch"
    os.environ.clear()
    folders = [path for path in {*(sysconfig.get_path(name) for name in ("stdlib", "platstdlib")), *zoneinfo.TZPATH, f"{_ROOT}/racky"} if path]
    folders = sorted({*folders, *map(os.path.realpath, folders)})
    inside = tuple(f"{path}/" for path in folders)
    sys.path[:] = [path for path in sys.path if path == _ROOT or f"{path}/".startswith(inside) and "site-packages" not in path]
    sys.implementation.cache_tag = None      # o Python volta a ler o texto de cada módulo: um `.pyc` pode ter instruções que nenhum texto dá
    gc.disable()                             # senão um `__del__` de outro rodaria no meio de quem vigia
    for name in _SHUT:
        if module := sys.modules.pop(name, None):
            vars(module).clear()
    for where, names in _SILENT.items():
        for name in names:
            vars(sys.modules[where]).pop(name, None)
    _locked(room, inside, frozenset({*folders, *sys.path}))
    worker.main()


def _locked(room: str, python: tuple[str, ...], listed: frozenset[str]) -> None:
    """Fecha a porta deste processo, e ela não abre mais: o Python não tem como tirar um aviso destes. Aqui dentro só se usa o que é do próprio Python em C:
    uma função escrita em Python o código de fora poderia trocar por outra."""
    import posix
    fine, files, changes, inside, calm, theirs = _FINE, _FILES, _CHANGES, tuple(_INSIDE.items()), _CALM, frozenset(sys.stdlib_module_names)
    writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND      # `O_RDONLY | O_TRUNC` esvazia o arquivo
    home, scratch, exact = f"{room}/", f"{room}/scratch/", frozenset({room, "/dev/null", "/etc/localtime"})
    kind, text, raw, number, length, every, lstat, write, leave, missing, failed = \
        type, str, bytes, int, len, all, posix.lstat, posix.write, posix._exit, OSError, BaseException

    def end(why: str) -> None:
        write(1, b'{"error":{"kind":"bug","text":"' + why.encode() + b'","after":null},"refused":true}\n')
        leave(1)

    def within(path: Any, changing: bool, listing: bool) -> bool:
        """Só texto de verdade: um objeto que se diz caminho poderia dizer um aqui e outro ao Python. Um atalho dentro da pasta leva para fora dela."""
        if kind(path) is raw:
            path = path.decode("utf-8", "surrogateescape")
        if kind(path) is not text:
            return kind(path) is number and not listing          # um arquivo que já está aberto
        path = path if path[:1] == "/" else home + path
        if "/../" in path + "/":
            return False
        if not path.startswith(scratch if changing else home):
            return not changing and (path in exact or path.startswith(python) or listing and path in listed)
        at = length(home) - 1
        while at >= 0:
            at = path.find("/", at + 1)
            try:
                if lstat(path if at < 0 else path[:at]).st_mode & 0o170000 == 0o120000:
                    return False
            except missing:
                return True
        return True

    def watch(event: str, given: tuple[Any, ...]) -> None:
        try:
            if event in fine:
                return
            if event == "import":
                name, file = given[0], given[1]
                root = name.partition(".")[0] if kind(name) is text else "?"
                if root == "?" or root in theirs and root not in calm or file is not None and not within(file, False, False):
                    end("A test imports only what counts and reads text.")
            elif event in files:
                mode, flags = (given[1], given[2]) if event == "open" else (None, 0)
                changing = kind(mode) is text and mode.strip("rbtU") != "" or kind(flags) is number and flags & writes != 0
                if not within("." if given[0] is None else given[0], changing, event != "open"):
                    end("A test reads only its own folder.")
            elif event in changes:
                if not every([within(one, True, False) for one in given[:2] if kind(one) in (text, raw)]) or kind(given[0]) not in (text, raw):
                    end("A test writes only in its own scratch folder.")
            elif not [1 for one, names in inside if one == event and given[1] in names]:
                end("A test has no network, starts no program and stays inside its own code.")
        except failed:                   # sem pilha ou sem memória aqui dentro: um erro que saísse daqui levaria este quadro junto
            leave(1)
    sys.addaudithook(watch)
