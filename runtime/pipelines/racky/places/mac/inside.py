"""O que roda DENTRO do sandbox antes de qualquer código de fora: `inside.py <pid do serviço> [pasta de pacotes]`. Só `sandbox.py` chama.

Prepara o canal de respostas e os limites que o processo impõe a si mesmo, e entrega o resto a `racky.engine.worker`.
"""

from __future__ import annotations

import os
import resource
import select
import signal
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

LARGEST_FILE = 2 * 1024**3  # bytes


def leave_with(service: int) -> None:
    """Sem o serviço ninguém recebe a resposta: um pedido longo não pode ficar órfão gastando o Mac."""
    select.kqueue().control([select.kevent(service, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 1)
    os._exit(1)


def timed(lines: Iterator[str]) -> Iterator[str]:
    """Cada pedido vem com os segundos que ele tem na linha de cima.

    Quem mata no prazo é o vigia do lado de fora. O alarme é para quando ele já morreu: o sinal acaba até com um passo preso numa expressão
    regular, que não deixa nenhuma outra thread andar.
    """
    for seconds in lines:
        signal.alarm(int(seconds))
        yield next(lines)
        signal.alarm(0)


def main() -> None:
    sys.path.insert(0, str(Path(__file__).parents[3]))
    sys.path += sys.argv[2:]
    from racky.engine import worker  # não com `-m`: o `worker.Stop` que um passo importa tem que ser a mesma classe que o worker espera
    threading.Thread(target=leave_with, args=(int(sys.argv[1]),), daemon=True).start()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (LARGEST_FILE, LARGEST_FILE))
    sys.stdout = os.fdopen(os.dup(1), "w", encoding="utf-8", errors="surrogatepass")
    os.dup2(2, 1)  # o `printf` de uma biblioteca em C cai no log, não no meio das respostas
    sys.stdin = timed(iter(sys.stdin))
    worker.main()


if __name__ == "__main__":
    main()
