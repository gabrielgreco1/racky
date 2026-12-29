"""O intermediário: a única porta de rede de um processo preso, com a lista de endereços que ele pode alcançar.

O sandbox do macOS sabe liberar uma porta deste Mac, mas não um nome. Então o processo pede um túnel (`CONNECT`) aqui, do lado de fora, que
confere a lista e para onde o nome leva. O túnel é aberto para o MESMO endereço que foi conferido: um DNS que responde uma coisa na
conferência e outra na conexão não engana. O conteúdo passa fechado: o TLS é entre o conector e o app.
"""

from __future__ import annotations

import contextlib
import ipaddress
import re
import socket
import threading
import time
from collections.abc import Iterable

from racky.http import near, place

_REQUEST = re.compile(r"CONNECT \[?([^\s\[\]/@]{1,253}?)\]?:(\d{1,5}) HTTP/1\.[01]")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_INTERNET_6 = ipaddress.ip_network("2000::/3")  # `is_global` deixa passar redes locais antigas, que ficam fora daqui (fec0::, ::a.b.c.d)
HEAD = 8192     # bytes do pedido de túnel
PATIENCE = 8.0  # segundos por tentativa: tem que caber nos 30 s que o cliente HTTP espera
TOLD = 100      # endereços recusados que um pedido conta no log
ROOM = 64       # túneis ao mesmo tempo: cada um custa duas threads do serviço


class Refused(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status


def allowed(host: str, port: int, hosts: Iterable[str]) -> bool:
    """A mesma regra de `ctx.http` (`worker.Context`): sem porta na lista vale qualquer porta; `*.` vale para o que vem antes do domínio."""
    return any(one in (host, f"{host}:{port}") or (one.startswith("*.") and host.endswith(one[1:])) for one in hosts)


def public(text: str) -> bool:
    """Um endereço da internet: nem este Mac, nem a rede da casa ou do escritório. Se um IPv6 traz um IPv4 dentro, vale o de dentro."""
    address = ipaddress.ip_address(text)
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            address = address.ipv4_mapped
        elif address in _NAT64:
            address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        elif address not in _INTERNET_6:
            return False
    return address.is_global and not address.is_multicast


def next_door(mine: str, other: str) -> bool:
    """O outro lado é este Mac ou está na rede dele: em IPv6 os aparelhos da casa também têm endereço público."""
    one, two = ipaddress.ip_address(mine), ipaddress.ip_address(other)
    return one == two or (one.version == two.version == 6 and int(one) >> 64 == int(two) >> 64)


class Proxy:
    """Uma porta em 127.0.0.1 com uma lista. `hosts` e `near` podem mudar entre um pedido e outro do mesmo processo.

    `near`: o "10.0.0.5:5432" que a PESSOA digitou numa conexão de banco ou de e-mail, o único que pode ficar neste Mac ou na rede dele. Também
    tem que estar em `hosts`. Em desenvolvimento (`RACKY_CONTROL_DEV=1`), `*.localhost` também pode.
    """

    def __init__(self, hosts: Iterable[str] = (), *, near: str = ""):
        self.hosts, self.near = tuple(hosts), near
        self._refusals: dict[str, None] = {}  # em ordem e sem repetir: um passo que insiste não enche o log
        self._open: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._room = threading.Semaphore(ROOM)
        self._door = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._door.getsockname()[1]
        threading.Thread(target=self._listen, name="racky-proxy", daemon=True).start()

    def refusals(self) -> list[str]:
        """O que foi recusado desde a última vez, para o log do passo dizer o motivo."""
        with self._lock:
            taken, self._refusals = self._refusals, {}
        return list(taken)

    def close(self) -> None:
        self._door.close()
        with self._lock:
            for one in self._open:  # solta quem está lendo; cada túnel fecha as próprias conexões
                _hang_up(one)

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _listen(self) -> None:
        while True:
            self._room.acquire()
            try:
                client, _ = self._door.accept()
            except OSError:
                self._room.release()
                if self._door.fileno() < 0:
                    return
                time.sleep(0.05)  # o cliente desistiu na fila, ou faltou descritor: a porta continua valendo
                continue
            threading.Thread(target=self._serve, args=(client,), name="racky-tunnel", daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        try:
            with client, contextlib.suppress(OSError):  # um lado que cai no meio é o fim normal de um túnel
                client.settimeout(PATIENCE)
                try:
                    host, port, early = _read(client)
                    server = self._reach(host, port)
                except Refused as no:
                    with self._lock:
                        if len(self._refusals) < TOLD:
                            self._refusals[str(no)] = None
                    answer = f"HTTP/1.1 {no.status} {no}\r\ncontent-length: 0\r\nconnection: close\r\n\r\n"
                    client.sendall(answer.encode("latin-1", "replace"))
                    return
                with server:
                    self._tunnel(client, server, early)
        finally:
            self._room.release()

    def _reach(self, host: str, port: int) -> socket.socket:
        if not allowed(host, port, self.hosts):
            raise Refused(403, f"{host}:{port} is not one of the approved addresses of this connector.")
        try:
            found = socket.getaddrinfo(place(host), port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            raise Refused(502, f"The address {host} was not found.") from None
        inside = f"{host}:{port}" == self.near or near(host)
        for *_, address in found:
            if not inside and not public(address[0]):
                raise Refused(403, _too_close(host, address[0]))
        for family, kind, protocol, _, address in found:
            server = socket.socket(family, kind, protocol)
            try:
                server.settimeout(PATIENCE)
                server.connect(address)
            except OSError:
                server.close()
                continue
            if not inside and next_door(server.getsockname()[0], address[0]):
                server.close()
                raise Refused(403, _too_close(host, address[0]))
            return server
        raise Refused(504, f"{host}:{port} did not answer.")

    def _tunnel(self, client: socket.socket, server: socket.socket, early: bytes) -> None:
        with self._lock:
            if self._door.fileno() < 0:
                return
            self._open |= {client, server}
        try:
            for one in (client, server):
                one.settimeout(None)
                one.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            client.sendall(b"HTTP/1.1 200 Connected\r\n\r\n")
            server.sendall(early)
            back = threading.Thread(target=_carry, args=(server, client), name="racky-tunnel", daemon=True)
            back.start()
            _carry(client, server)
            back.join()
        finally:
            with self._lock:
                self._open -= {client, server}


def _too_close(host: str, address: str) -> str:
    return (f"{host} leads to {address}, which is inside this Mac or its network. A pipeline only reaches the internet, "
            "and the database or mail server you typed when you signed in.")


def _read(client: socket.socket) -> tuple[str, int, bytes]:
    """Host, porta e o que já veio depois do pedido (há cliente que não espera a resposta)."""
    head = b""
    while b"\r\n\r\n" not in head:
        data = client.recv(4096)
        if not data or len(head) > HEAD:
            raise ConnectionError("this is not a request")
        head += data
    head, _, early = head.partition(b"\r\n\r\n")
    found = _REQUEST.fullmatch(head.split(b"\r\n", 1)[0].decode("latin-1"))
    if not found or not 0 < int(found[2]) < 65536:
        raise Refused(405, "Only a tunnel (CONNECT host:port) can leave this step. Use ctx.http or ctx.dial.")
    return found[1].lower(), int(found[2]), early


def _carry(source: socket.socket, target: socket.socket) -> None:
    """Leva os bytes até um lado terminar e avisa o outro. Se um cai, derruba os dois."""
    try:
        while data := source.recv(65536):
            target.sendall(data)
        target.shutdown(socket.SHUT_WR)
    except OSError:
        _hang_up(source)
        _hang_up(target)


def _hang_up(one: socket.socket) -> None:
    with contextlib.suppress(OSError):  # já tinha caído
        one.shutdown(socket.SHUT_RDWR)
