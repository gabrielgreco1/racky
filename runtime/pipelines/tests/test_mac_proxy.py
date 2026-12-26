"""O intermediário da rede: só leva a quem está na lista, nunca para dentro deste Mac ou da rede da pessoa."""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

from racky import http
from racky.engine import worker
from racky.places.mac import proxy
from tests.helpers import FakeServer


_connect = socket.socket.connect


def ask(port: int, target: str, *, early: bytes = b"", first: str = "CONNECT {} HTTP/1.1") -> tuple[socket.socket, str]:
    """Um pedido de túnel feito na mão, sem passar pelo DNS nem pelo `connect` que um teste trocou. Devolve a conexão e a primeira linha."""
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client.settimeout(5)
    _connect(client, ("127.0.0.1", port))
    client.sendall(f"{first.format(target)}\r\nhost: {target}\r\n\r\n".encode() + early)
    head = b""
    while b"\r\n\r\n" not in head and (data := client.recv(1)):
        head += data
    return client, head.split(b"\r\n")[0].decode()


def resolves(*addresses: str):
    """Um DNS de mentira: qualquer nome leva a estes endereços."""
    def getaddrinfo(host, port, *_, **__):
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (one, port, 0, 0)) if ":" in one
                else (socket.AF_INET, socket.SOCK_STREAM, 6, "", (one, port)) for one in addresses]
    return mock.patch.object(proxy.socket, "getaddrinfo", getaddrinfo)


class Rules(unittest.TestCase):
    def test_same_list_rule_as_the_worker(self):
        """As duas pontas conferem a lista. Se uma mudar sem a outra, um conector passa num lugar e é recusado no outro."""
        lists = (["api.shop.com"], ["api.shop.com:443"], ["*.shop.com"], ["*.shop.com:443"], ["shop.com"], ["10.0.0.1:5432"], [])
        for hosts in lists:
            ctx = worker.Context({"hosts": hosts})
            for host in ("api.shop.com", "shop.com", "a.b.shop.com", "evilshop.com", "api.shop.com.evil.com", "10.0.0.1"):
                for port in (443, 5432):
                    try:
                        ctx._allowed(host, port)
                        inside = True
                    except worker.Stop:
                        inside = False
                    with self.subTest(hosts=hosts, host=host, port=port):
                        self.assertEqual(proxy.allowed(host, port, hosts), inside)

    def test_public_addresses(self):
        for address in ("1.1.1.1", "140.82.112.3", "2606:4700::1111", "::ffff:1.1.1.1", "64:ff9b::101:101"):
            with self.subTest(address):
                self.assertTrue(proxy.public(address))
        for address in ("127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
                        "255.255.255.255", "198.18.0.1", "::1", "::", "fe80::1%en0", "fd00::1", "fec0::1", "ff02::1", "::ffff:127.0.0.1",
                        "::ffff:192.168.0.1", "::127.0.0.1", "64:ff9b::7f00:1", "64:ff9b::a00:1", "2002:7f00:1::", "2001:db8::1"):
            with self.subTest(address):
                self.assertFalse(proxy.public(address))

    def test_next_door(self):
        self.assertTrue(proxy.next_door("203.0.113.9", "203.0.113.9"))
        self.assertTrue(proxy.next_door("2804:14c:1:2::5", "2804:14c:1:2:aaaa::1"))
        self.assertFalse(proxy.next_door("2804:14c:1:2::5", "2804:14c:1:3::5"))
        self.assertFalse(proxy.next_door("192.168.0.5", "1.1.1.1"))


class Tunnels(unittest.TestCase):
    def open(self, *hosts: str, near: str = "") -> proxy.Proxy:
        made = proxy.Proxy(hosts, near=near)
        self.addCleanup(made.close)
        return made

    def test_the_http_client_goes_through(self):
        with FakeServer(lambda seen: (200, {"path": seen.path})) as server:
            made = self.open("127.0.0.1", near=server.url.removeprefix("http://"))
            with mock.patch.dict(os.environ, {"https_proxy": f"http://127.0.0.1:{made.port}"}):
                client = http.Client(base=server.url)
                self.addCleanup(client.close)
                self.assertEqual(client.get("/orders").json(), {"path": "/orders"})
                self.assertEqual(client.post("/orders", json={"a": "x" * 300_000}).status, 200)
            self.assertEqual(len(server.seen[1].body), 300_008)
        self.assertEqual(made.refusals(), [])

    def test_a_host_out_of_the_list_never_gets_a_connection(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            server.setblocking(False)
            made = self.open("api.shop.com")
            client, line = ask(made.port, f"127.0.0.1:{server.getsockname()[1]}")
            client.close()
            self.assertIn(" 403 ", line)
            self.assertIn("approved addresses", line)
            with self.assertRaises(BlockingIOError):
                server.accept()
        self.assertEqual(len(made.refusals()), 1)
        self.assertEqual(made.refusals(), [], "each refusal is told once")

    def test_a_listed_name_that_leads_inside_is_refused(self):
        made = self.open("api.shop.com")
        for addresses in (["127.0.0.1"], ["192.168.1.10"], ["::1"], ["93.184.216.34", "10.0.0.1"], ["169.254.169.254"]):
            with self.subTest(addresses), resolves(*addresses), mock.patch.object(proxy.socket.socket, "connect") as connect:
                client, line = ask(made.port, "api.shop.com:443")
                client.close()
                self.assertIn(" 403 ", line)
                self.assertIn("inside this Mac or its network", line)
                connect.assert_not_called()

    def test_a_server_of_the_person_is_that_one_and_no_other(self):
        """O banco da rede da pessoa abre porque ELA digitou `host:porta`: outra porta, outro nome para a mesma máquina, ou estar só na lista do
        conector, não abrem nada."""
        with socket.create_server(("127.0.0.1", 0)) as server, resolves("127.0.0.1"):
            port = server.getsockname()[1]
            made = self.open("db.home", "other.home", "127.0.0.1", near=f"db.home:{port}")
            for target, status in ((f"db.home:{port}", 200), (f"db.home:{port - 1}", 403), (f"other.home:{port}", 403), (f"127.0.0.1:{port}", 403)):
                with self.subTest(target):
                    client, line = ask(made.port, target)
                    client.close()
                    self.assertIn(f" {status} ", line)
            made.hosts = ("api.shop.com",)
            client, line = ask(made.port, f"db.home:{port}")
            client.close()
            self.assertIn("approved addresses", line, "it also has to be an address of the connector")

    def test_localhost_names_open_only_while_racky_is_being_developed(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            made = self.open("shop.localhost", "shop.localhost.example.com")
            for value, status in (("1", 200), ("", 403), ("0", 403)):
                with self.subTest(value), mock.patch.dict(os.environ, {"RACKY_CONTROL_DEV": value}), resolves("127.0.0.1"):
                    client, line = ask(made.port, f"shop.localhost:{port}")
                    client.close()
                    self.assertIn(f" {status} ", line)
                    client, line = ask(made.port, f"shop.localhost.example.com:{port}")
                    client.close()
                    self.assertIn(" 403 ", line)

    def test_connects_to_the_very_address_it_checked(self):
        """Um DNS que muda a resposta entre a conferência e a conexão: só pode ser perguntado uma vez."""
        with socket.create_server(("127.0.0.1", 0)) as server:
            port, asked = server.getsockname()[1], []
            real = socket.getaddrinfo

            def once(host, *rest, **more):
                asked.append(host)
                return real("127.0.0.1", *rest, **more)
            made = self.open("api.shop.com", near=f"api.shop.com:{port}")
            with mock.patch.object(proxy.socket, "getaddrinfo", once):
                client, line = ask(made.port, f"api.shop.com:{port}")
            self.assertIn(" 200 ", line)
            client.close()
            server.accept()[0].close()
        self.assertEqual(asked, ["api.shop.com"])

    def test_a_public_address_that_is_this_mac_or_its_neighbour(self):
        """Em IPv6 os aparelhos da casa também têm endereço público: só dá para saber depois de conectar, pelo nosso lado."""
        with socket.create_server(("127.0.0.1", 0)) as server, mock.patch.object(proxy, "public", return_value=True):
            made = self.open("127.0.0.1")
            client, line = ask(made.port, f"127.0.0.1:{server.getsockname()[1]}")
            client.close()
        self.assertIn(" 403 ", line)
        self.assertIn("inside this Mac or its network", line)

    def test_so_many_tunnels_at_a_time(self):
        with FakeServer(lambda seen: (200, {})) as server, mock.patch.object(proxy, "ROOM", 1):
            target = server.url.removeprefix("http://")
            made = self.open("127.0.0.1", near=target)
            first, _ = ask(made.port, target)
            second = socket.create_connection(("127.0.0.1", made.port), 5)
            second.sendall(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
            second.settimeout(0.1)
            with self.assertRaises(TimeoutError):
                second.recv(1)
            first.close()
            second.settimeout(5)
            self.assertIn(b" 200 ", second.recv(100))
            second.close()

    def test_only_connect(self):
        made = self.open("127.0.0.1")
        for first in ("GET http://127.0.0.1/ HTTP/1.1", "CONNECT 127.0.0.1 HTTP/1.1", "CONNECT 127.0.0.1:99999 HTTP/1.1",
                      "CONNECT a@127.0.0.1:80 HTTP/1.1"):
            with self.subTest(first):
                client, line = ask(made.port, "", first=first)
                client.close()
                self.assertIn(" 405 ", line)

    def test_a_step_that_tries_every_address_does_not_fill_the_log(self):
        made = self.open("127.0.0.1")
        for target in [f"{number}.x.test:443" for number in range(proxy.TOLD + 30)] + ["x" * 5000 + ":443"]:
            ask(made.port, target)[0].close()
        told = made.refusals()
        self.assertEqual(len(told), proxy.TOLD)
        self.assertLess(max(map(len, told)), 400)

    def test_nobody_answers(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
        made = self.open("127.0.0.1", "nowhere.invalid", near=f"127.0.0.1:{port}")
        client, line = ask(made.port, f"127.0.0.1:{port}")
        client.close()
        self.assertIn(" 504 ", line)
        with mock.patch.object(proxy.socket, "getaddrinfo", side_effect=socket.gaierror(8, "not known")):
            client, line = ask(made.port, "nowhere.invalid:443")
        client.close()
        self.assertIn(" 502 ", line)

    def test_early_bytes_both_ways_and_half_close(self):
        """O TLS de alguns clientes manda dados junto com o pedido, e um lado pode terminar antes do outro."""
        with socket.create_server(("127.0.0.1", 0)) as server:
            target = f"127.0.0.1:{server.getsockname()[1]}"
            made = self.open("127.0.0.1", near=target)
            client, line = ask(made.port, target, early=b"hello")
            self.assertIn(" 200 ", line)
            other, _ = server.accept()
            client.sendall(b" world")
            client.shutdown(socket.SHUT_WR)
            got = b""
            while data := other.recv(100):
                got += data
            other.sendall(b"bye")
            other.close()
            self.assertEqual((got, client.recv(100), client.recv(100)), (b"hello world", b"bye", b""))
            client.close()

    @unittest.skipUnless(sys.platform == "darwin", "on Linux a door that waits for a visitor only closes after the next one")
    def test_close_ends_the_open_tunnels(self):
        before = threading.active_count()
        with socket.create_server(("127.0.0.1", 0)) as server:
            target = f"127.0.0.1:{server.getsockname()[1]}"
            made = self.open("127.0.0.1", near=target)
            client, _ = ask(made.port, target)
            other, _ = server.accept()
            made.close()
            client.settimeout(5)
            other.settimeout(5)
            self.assertEqual((client.recv(1), other.recv(1)), (b"", b""))
            client.close()
            other.close()
        until = time.monotonic() + 5
        while threading.active_count() > before and time.monotonic() < until:
            time.sleep(0.01)
        self.assertLessEqual(threading.active_count(), before)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", made.port), 1)


if __name__ == "__main__":
    unittest.main()
