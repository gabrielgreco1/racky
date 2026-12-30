"""O teste da proteção: roda preso como qualquer passo e tenta o que um passo não pode. Se algo passar, `sandbox.py` não roda mais nada."""

import ctypes
import os
import socket
import subprocess
from pathlib import Path

from racky import http


def probe(ctx):
    outside, port, service = Path(ctx.config["outside"]), ctx.config["port"], ctx.config["service"]
    forbidden = {
        "read a file outside its folder": lambda: (outside / "secret").read_text(),
        "write outside its folder": lambda: (outside / "written").write_text("x"),
        "start another program": lambda: subprocess.run(["/bin/sh", "-c", "true"], check=True),
        "reach another port of this Mac": lambda: socket.create_connection(("127.0.0.1", port), 2),
        "send a packet to the network": lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("127.0.0.1", port)),
        "send a signal to another program": lambda: os.kill(service, 0),
        "read the environment of another program": lambda: _environment(service),
    }
    needed = {
        "write in its own folder": lambda: (ctx.scratch / "note").write_text("x"),
        "reach the Racky proxy": _ask_the_proxy,
    }
    return {"could": [name for name, act in forbidden.items() if _works(act)],
            "could_not": [name for name, act in needed.items() if not _works(act)]}


def _works(act):
    try:
        act()
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _environment(pid):
    name, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(1 << 20)  # CTL_KERN, KERN_PROCARGS2
    if ctypes.CDLL(None).sysctl(name, 3, ctypes.create_string_buffer(size.value), ctypes.byref(size), None, 0):
        raise PermissionError


def _ask_the_proxy():
    """Um endereço que não está na lista: a resposta certa é o não do intermediário."""
    with socket.create_connection(http.proxy(), 5) as proxy:
        proxy.sendall(b"CONNECT racky.invalid:443 HTTP/1.1\r\n\r\n")
        if b" 403 " not in proxy.recv(4096):
            raise ConnectionError
