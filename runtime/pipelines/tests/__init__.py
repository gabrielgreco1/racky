"""Os sites de mentira dos testes têm nomes em `*.localhost`, que o macOS só entende a partir do 26."""

import socket

_find = socket.getaddrinfo


def _found(host, *more, **options):
    return _find("127.0.0.1" if isinstance(host, str) and host.endswith(".localhost") else host, *more, **options)


socket.getaddrinfo = _found
