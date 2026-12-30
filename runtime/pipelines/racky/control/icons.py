"""O logo que um site publica de si mesmo: os ícones que a página dele declara, do melhor para o pior, e o `favicon.ico` virado PNG.

Contas puras: quem fala com a rede é `apps.py`.
"""

from __future__ import annotations

import html.parser
import re
import struct
import urllib.parse
import zlib

PNG = b"\x89PNG\r\n\x1a\n"
BEST = 192            # pixels: maior que isso só pesa


class _Links(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[dict[str, str]] = []
        self.base = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        about = {name: value or "" for name, value in attrs}
        if tag == "link" and about.get("href"):
            self.found.append(about)
        elif tag == "base" and not self.base:
            self.base = about.get("href", "")


def links(page: bytes, address: str) -> list[str]:
    """Os endereços dos ícones. `mask-icon` fica de fora: é uma silhueta de uma cor só."""
    reader = _Links()
    try:
        reader.feed(page.decode("utf-8", "replace"))
    except (ValueError, AssertionError):          # uma página quebrada no meio: serve o que já foi lido
        pass
    base, ranked = urllib.parse.urljoin(address, reader.base), []
    for about in reader.found:
        rel = about.get("rel", "").lower().split()
        if "icon" not in rel and not {"apple-touch-icon", "apple-touch-icon-precomposed"} & set(rel):
            continue
        size = max((int(one) for one in re.findall(r"(\d{1,4})x\d", about.get("sizes", "").lower())), default=0)
        kind = f"{about.get('type', '')} {urllib.parse.urlsplit(about['href']).path}".lower()
        if "svg" in kind or about.get("sizes", "").lower() == "any" and ".ico" not in kind:
            rank = 1000
        elif ".ico" in kind or "x-icon" in kind:
            rank = 20
        else:
            size = size or (180 if "icon" not in rel else 32)
            rank = 500 - (size - BEST) // 8 if size >= BEST else size + 100
        ranked.append((-rank, len(ranked), urllib.parse.urljoin(base, about["href"])))
    root = urllib.parse.urljoin(address, "/")
    return list(dict.fromkeys([one for _, _, one in sorted(ranked)][:6] + [f"{root}apple-touch-icon.png", f"{root}favicon.ico"]))


def from_ico(data: bytes) -> bytes | None:
    """O maior desenho de um `.ico`, como PNG. None quando não é um, ou é de um jeito antigo que ninguém usa mais."""
    if len(data) < 6 or data[:4] != b"\0\0\1\0":
        return None
    found = []
    for at in range(min(struct.unpack_from("<H", data, 4)[0], 32)):
        if len(data) < 22 + at * 16:
            break
        wide, _, _, _, _, _, size, start = struct.unpack_from("<BBBBHHII", data, 6 + at * 16)
        found.append((wide or 256, data[start:start + size]))
    for _, body in sorted(found, key=lambda one: -one[0]):
        if body.startswith(PNG):
            return body
        if made := _bitmap(body):
            return made
    return None


def fades(data: bytes) -> bool:
    """Um desenho escuro sobre transparente: some no fundo do app, que é escuro. Na dúvida, False."""
    try:
        wide, high, bits, kind, _, _, woven = struct.unpack_from(">IIBBBBB", data, 16)
        parts, at = {b"PLTE": b"", b"tRNS": b"", b"IDAT": b""}, 8
        while at + 8 <= len(data):
            size, name = struct.unpack_from(">I4s", data, at)
            if name in parts:
                parts[name] += data[at + 8:at + 8 + size]
            at += size + 12
        step = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[kind]
        if bits != 8 and not (kind == 3 and bits in (1, 2, 4)) or woven or wide * high > 1 << 20 or kind in (0, 2):
            return False                              # sem transparência não há como sumir
        line = (wide * step * bits + 7) // 8
        raw = zlib.decompressobj().decompress(parts[b"IDAT"], (line + 1) * high)
        before, dim, solid, clear = bytearray(line), 0, 0, 0
        for y in range(high):
            how, row = raw[y * (line + 1)], bytearray(raw[y * (line + 1) + 1:(y + 1) * (line + 1)])
            for x in range(line) if how else ():
                left, up, corner = row[x - step] if x >= step else 0, before[x], before[x - step] if x >= step else 0
                if how == 4:
                    near = left + up - corner
                    guess = min((left, up, corner), key=lambda one: abs(near - one))
                else:
                    guess = {1: left, 2: up, 3: (left + up) // 2}[how]
                row[x] = row[x] + guess & 255
            before = row
            for x in range(wide):
                if kind == 3:
                    n = row[x * bits // 8] >> (8 - bits - x * bits % 8) & (1 << bits) - 1
                    colors, seen = parts[b"PLTE"][n * 3:n * 3 + 3], parts[b"tRNS"][n] if n < len(parts[b"tRNS"]) else 255
                else:
                    dot = row[x * step:x * step + step]
                    colors, seen = dot[:-1], dot[-1]
                if seen < 40:
                    clear += 1
                else:
                    solid += 1
                    dim += max(colors) < 70
        return bool(solid) and clear > wide * high * 0.15 and dim > solid * 0.45
    except (struct.error, zlib.error, KeyError, IndexError, ValueError):
        return False


def _bitmap(body: bytes) -> bytes | None:
    if len(body) < 40:
        return None
    head, wide, high, _, bits, packed = struct.unpack_from("<IiiHHI", body)
    high //= 2                                     # a altura conta o desenho e a máscara
    if not (0 < wide <= 256 and 0 < high <= 256) or packed or bits not in (24, 32):
        return None
    step, line = bits // 8, (wide * bits + 31) // 32 * 4
    mask = (wide + 31) // 32 * 4
    if len(body) < head + line * high:
        return None
    clear = bits == 24 or not any(body[head + 3:head + line * high:4])     # sem transparência própria, vale a máscara
    rows = []
    for y in range(high - 1, -1, -1):              # de baixo para cima
        row, at = bytearray(b"\0"), head + y * line
        hidden = body[head + line * high + y * mask:head + line * high + (y + 1) * mask]
        for x in range(wide):
            blue, green, red = body[at + x * step:at + x * step + 3]
            seen = body[at + x * step + 3] if not clear else 0 if len(hidden) > x // 8 and hidden[x // 8] >> (7 - x % 8) & 1 else 255
            row += bytes((red, green, blue, seen))
        rows.append(bytes(row))

    def part(name: bytes, inside: bytes) -> bytes:
        return struct.pack(">I", len(inside)) + name + inside + struct.pack(">I", zlib.crc32(name + inside))
    return PNG + part(b"IHDR", struct.pack(">IIBBBBB", wide, high, 8, 6, 0, 0, 0)) + part(b"IDAT", zlib.compress(b"".join(rows))) + part(b"IEND", b"")
