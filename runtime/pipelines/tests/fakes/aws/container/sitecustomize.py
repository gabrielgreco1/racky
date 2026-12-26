"""Põe a AWS de mentira nos dois endereços que um contêiner do Fargate conhece de cor. O Python abre este arquivo sozinho, antes do
programa, em cada processo que nasce com esta pasta no PYTHONPATH."""

import os
import socket
import urllib.request

_HERE = ("127.0.0.1", int(os.environ["RACKY_FAKE_AWS"]))
_connect, _open = socket.create_connection, urllib.request.urlopen


def connect(address, *more, **options):
    return _connect(_HERE if address[0] == "169.254.170.2" else address, *more, **options)


def open_url(request, *more, **options):
    if not isinstance(request, str):  # o S3 pede HTTPS; o nome que foi assinado continua no pedido
        request = urllib.request.Request(f"http://127.0.0.1:{_HERE[1]}{request.selector}", headers=dict(request.header_items()))
    return _open(request, *more, **options)


socket.create_connection, urllib.request.urlopen = connect, open_url
