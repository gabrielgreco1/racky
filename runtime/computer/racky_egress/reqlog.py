"""Reqlog append-only do egress (07 CS-147, CS-149, CS-151, CS-608).

- `requests.jsonl`: uma linha por registro, com `prev_sha256` (hash da linha anterior, em bytes) encadeando o arquivo.
- `bodies/<id>.bin`: corpos limitados (requisição 64 KiB, resposta 2 MiB), só de conteúdo textual; quota por computador.
- Redação ANTES de gravar: headers sensíveis, parâmetros de query sensíveis, padrões de token e os valores secretos
  configurados (senha do proxy etc.). O log nunca contém o valor.
- Corpos de requisição: valores de chaves com cara de senha (`sensitive_key`) em JSON (aninhado, sem depender de maiúsculas), em
  formulário (`a=b&c=d`, inclusive o PRIMEIRO campo), multipart, GraphQL e XML, e números de cartão. É a regra do app
  (SensitiveBody.swift), que relê os corpos ao mostrá-los; este lado nunca é mais frouxo que ela (ver `KEY_*` abaixo).
- Com um humano no controle do navegador (Take Over) nenhum corpo chega aqui: quem grava manda só a marca e o tamanho.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import unquote_plus

REQUEST_BODY_LIMIT = 64 * 1024
RESPONSE_BODY_LIMIT = 2 * 1024 * 1024
DEFAULT_BODY_QUOTA = 500 * 1024 * 1024
REDACTED = "[redacted]"
GENESIS = "0" * 64

SENSITIVE_HEADERS = {
    "authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key", "x-auth-token",
    "x-csrf-token", "x-xsrf-token", "x-amz-security-token", "x-goog-api-key", "api-key", "apikey",
}
# Nomes de parâmetro sensíveis em URL e formulário (por pedaço do nome). `#` também abre a lista: o fragmento do OAuth implícito
# (`#access_token=...`) tem a mesma forma de uma query.
QUERY_NAME = r"token|secret|password|passwd|pwd|api[_-]?key|apikey|access[_-]?key|signature|sig|auth|session|key"
SENSITIVE_QUERY = re.compile(r"(?i)([?&;#](?:[a-z0-9_.\-]*(?:" + QUERY_NAME + r")[a-z0-9_.\-]*)=)([^&#\s]*)")
QUERY_NAME_RE = re.compile("(?i)" + QUERY_NAME)

# ----- Chaves sensíveis em corpos de requisição -------------------------------------------------------------------------------
# A regra é a do app (Packages/RackyKit/Sources/RackyCore/Computers/Traffic/SensitiveBody.swift, `fragments` e `words`), que relê
# os corpos antes de mostrá-los, mais os nomes de KEY_FRAGMENTS_EXTRA/KEY_WORDS_EXTRA, que só este lado tem. Este lado nunca pode
# ser MAIS FROUXO que o app: mudou lá, muda aqui (tests/test_reqlog.py repete os casos de SensitiveBodyTests.swift).
# Do nome da chave, só letras ASCII e dígitos contam:
#   compact = tudo em minúsculas, sem separadores                          ("card_number", "cardNumber" -> "cardnumber")
#   parts   = pedaços separados por não alfanumérico e por minúscula/dígito seguido de maiúscula ("userPIN" -> user, pin)
# A chave é sensível se `compact` CONTÉM um fragmento ou se ALGUM pedaço é uma das palavras ("pin", "pass_rate", "auth_url" sim;
# "shipping", "author", "design" não). Só aqui: o pedaço também vale sem os dígitos do fim ("pin2") e uma sigla seguida de
# palavra é separada ("OTPCode" -> otp, code). O valor some qualquer que seja o tipo (texto, número, true/false, objeto, lista).
KEY_FRAGMENTS = (
    "password", "passwd", "passphrase", "passcode", "pwd", "secret", "token", "apikey", "accesskey", "secretkey", "privatekey", "authkey",
    "credential", "cardnumber", "cardnum", "cardno", "ccnumber", "ccnum", "creditcard", "debitcard", "securitycode", "cvv", "cvc",
    "signature", "authorization", "sessionid", "sessid", "onetimecode", "verificationcode", "smscode", "authcode", "mfacode", "factorcode")
KEY_WORDS = frozenset({"pass", "pw", "pswd", "psw", "otp", "totp", "mfa", "pin", "csc", "pan", "ssn", "sig", "auth", "session", "cookie",
                       "jwt", "bearer"})
# "contrasea": `contraseña` sem o ñ (só ASCII conta).
KEY_FRAGMENTS_EXTRA = ("otpcode", "pincode", "twofactor", "totp", "senha", "contrasena", "contrasea", "passwort", "kennwort")
KEY_WORDS_EXTRA = frozenset({"2fa", "cvn", "clave"})
_FRAGMENTS = KEY_FRAGMENTS + KEY_FRAGMENTS_EXTRA
_WORDS = KEY_WORDS | KEY_WORDS_EXTRA
_KEY_PARTS = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|[^A-Za-z0-9]+")
_KEY_ACRONYM = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])")
_KEY_SQUASH = re.compile(r"[^a-z0-9]")


def _sensitive_key(name: str) -> bool:
    compact = _KEY_SQUASH.sub("", name.lower())
    if any(item in compact for item in _FRAGMENTS):
        return True
    for part in _KEY_PARTS.split(name):
        if not part:
            continue
        for piece in (part, *_KEY_ACRONYM.split(part)):
            piece = piece.lower()
            if piece in _WORDS or piece.rstrip("0123456789") in _WORDS:
                return True
    return False


_sensitive_key_cached = lru_cache(maxsize=8192)(_sensitive_key)


def sensitive_key(name: str) -> bool:
    """A chave (campo JSON, de formulário, de parte multipart, tag XML) guarda um segredo?"""
    return _sensitive_key_cached(name) if len(name) <= 256 else _sensitive_key(name)


def sensitive_field(name: str) -> bool:
    """Nome de campo de formulário, de multipart ou de query: a regra das chaves OU a lista antiga da query (por pedaço do nome:
    `key`, `sig`, `auth` e `session` em qualquer posição, mais larga que a do app)."""
    return sensitive_key(name) or QUERY_NAME_RE.search(name) is not None


# Uma string JSON inteira (ou aberta até o fim do texto, quando o corpo foi cortado nela). Sempre casa de uma vez: tempo linear.
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\[\s\S]|\\\Z)*(?:"|\Z)')
_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\[\s\S]|\\\Z)*(?:"|\Z)|[{}\[\]]')
_JSON_COLON = re.compile(r"\s*:\s*")
_JSON_LITERAL = re.compile(r"[^\s,}\]]+")
# JSON dentro de uma string JSON, com as aspas escapadas uma vez: \"chave\": \"valor\".
_ESCAPED_KEY = re.compile(r'\\"([^"\\]{1,128})\\"\s*:\s*')
_ESCAPED_LITERAL = re.compile(r'[^\s,}\]\\"]+')


def _container_end(text: str, start: int) -> int:
    """Índice depois do `}`/`]` que fecha o objeto/lista aberto em `start`; o fim do texto se foi cortado."""
    depth = 0
    for match in _JSON_TOKEN.finditer(text, start):
        token = match.group()
        if token in ("{", "["):
            depth += 1
        elif token in ("}", "]"):
            depth -= 1
            if depth <= 0:
                return match.end()
    return len(text)


def _escaped_string_end(text: str, start: int) -> int:
    """Índice depois do `\\"` que fecha a string escapada cujo conteúdo começa em `start`; o fim do texto se ela foi cortada."""
    i = start
    while True:
        i = text.find('"', i)
        if i < 0:
            return len(text)
        slashes = 0
        while i - slashes - 1 >= start and text[i - slashes - 1] == "\\":
            slashes += 1
        if slashes % 4 == 1:  # \" fecha; \\\" é uma aspa um nível mais fundo
            return i + 1
        i += 1


def redact_json_keys(text: str) -> str:
    """Esconde o valor de toda chave sensível escrita como JSON (`"chave": valor`), em qualquer profundidade e em qualquer texto:
    corpo JSON inteiro, JSON cortado no limite, JSON dentro de outro texto. Toda string seguida de `:` é uma chave, como no app.
    Não reescreve o resto (o corpo segue igual ao original)."""
    if '"' not in text:
        return text
    out: list[str] = []
    position = 0
    search = 0
    while True:
        key = _JSON_STRING.search(text, search)
        if key is None:
            break
        search = key.end()
        colon = _JSON_COLON.match(text, search)
        if colon is None or not sensitive_key(key.group()[1:-1]):
            continue
        start = colon.end()
        opener = text[start:start + 1]
        if opener == '"':
            end = _JSON_STRING.match(text, start).end()
        elif opener in ("{", "["):
            end = _container_end(text, start)
        else:
            literal = _JSON_LITERAL.match(text, start)  # número, true/false/null ou o que houver até a vírgula
            if literal is None:
                continue
            end = literal.end()
        out.append(text[position:start])
        out.append('"' + REDACTED + '"')
        position = search = end
    if out:
        out.append(text[position:])
        text = "".join(out)
    if '\\"' not in text:
        return text
    out, position, search = [], 0, 0
    while True:
        key = _ESCAPED_KEY.search(text, search)
        if key is None:
            break
        start = search = key.end()
        if not sensitive_key(key.group(1)):
            continue
        if text.startswith('\\"', start):
            end = _escaped_string_end(text, start + 2)
        else:
            literal = _ESCAPED_LITERAL.match(text, start)
            if literal is None:
                continue
            end = literal.end()
        out.append(text[position:start])
        out.append('\\"' + REDACTED + '\\"')
        position = search = end
    if out:
        out.append(text[position:])
        text = "".join(out)
    return text


_FORM_SHAPE = re.compile(r"[^\s=&]+=[^\s&]*(?:&[^\s=&]*(?:=[^\s&]*)?)*\Z")


def redact_pairs(text: str) -> str:
    """`a=b&c=d`: troca o valor dos campos sensíveis (o primeiro inclusive). Um valor que é JSON com chave sensível some inteiro."""
    pieces = text.split("&")
    for index, piece in enumerate(pieces):
        name, sep, value = piece.partition("=")
        if not sep or not value or value == REDACTED:
            continue
        if sensitive_field(unquote_plus(name)):
            pieces[index] = name + sep + REDACTED
        elif value[:1] in "{[" or value[:3].upper() in ("%7B", "%5B"):
            decoded = unquote_plus(value)
            if redact_json_keys(decoded) != decoded:
                pieces[index] = name + sep + REDACTED
    return "&".join(pieces)


def redact_form(text: str) -> str | None:
    """Corpo `application/x-www-form-urlencoded` (reconhecido pela forma, sem depender do Content-Type); None se não é um."""
    body = text.strip()
    if not body or body[0] in "{[<\"" or _FORM_SHAPE.match(body) is None:
        return None
    return text.replace(body, redact_pairs(body), 1)


_MULTIPART_START = re.compile(r"\A(?:\r?\n)?--([^\r\n]{1,200})\r?\n")
_MULTIPART_NAME = re.compile(r'(?i)content-disposition:[^\r\n]*?\bname="([^"]*)"')
# A regra do app: vale em qualquer ponto do texto (preâmbulo antes do primeiro limite, corpo sem a primeira linha). Aqui com no
# máximo 16 linhas de cabeçalho por parte: sem esse teto um corpo montado de propósito custa tempo quadrático.
_MULTIPART_PART = re.compile(
    r'(?is)Content-Disposition:[ \t]*form-data;[^\r\n]*?\bname="([^"\r\n]*)"[^\r\n]*\r?\n(?:[^\r\n]+\r?\n){0,16}\r?\n(.*?)(?=\r?\n--|\Z)')


def _replace_values(pattern: re.Pattern, text: str, sensitive, decode: bool = False) -> str:
    """Troca o grupo 2 (o valor) por `[redacted]` onde o grupo 1 (a chave) é sensível e o valor não é vazio."""
    def swap(match: re.Match) -> str:
        name = match.group(1)
        if not match.group(2) or not sensitive(unquote_plus(name) if decode else name):
            return match.group(0)
        whole, offset = match.group(0), match.start(0)
        return whole[:match.start(2) - offset] + REDACTED + whole[match.end(2) - offset:]
    return pattern.sub(swap, text)


def redact_multipart(text: str) -> str:
    """Corpo `multipart/form-data` (reconhecido pela forma): troca o conteúdo das partes de nome sensível."""
    if "form-data" not in text.lower():
        return text
    start = _MULTIPART_START.match(text)
    if start is not None:
        # Com o limite da primeira linha em mãos, a parte vai até o PRÓXIMO limite (um valor com "\n--" dentro some inteiro).
        delimiter = "--" + start.group(1)
        parts = text.split(delimiter)
        for index in range(1, len(parts)):
            part = parts[index]
            head, sep, value = part.partition("\r\n\r\n")
            if not sep:
                head, sep, value = part.partition("\n\n")
            name = _MULTIPART_NAME.search(head) if sep else None
            if name is None or not sensitive_field(name.group(1)):
                continue
            tail = "\r\n" if value.endswith("\r\n") else ("\n" if value.endswith("\n") else "")
            if value[:len(value) - len(tail)]:
                parts[index] = head + sep + REDACTED + tail
        text = delimiter.join(parts)
    return _replace_values(_MULTIPART_PART, text, sensitive_field)


# As regras soltas do app (`looseRules`), na mesma ordem.
_LOOSE_RULES = (
    # GraphQL e afins com a chave sem aspas: password: "hunter2", password: 'x' e, dentro de uma string JSON, password: \"x\"
    (re.compile(r"""(?<![\w"'\\])([A-Za-z_][\w.\-]{0,127})\s*:\s*"((?:[^"\\]|\\.)*)\""""), sensitive_key, False),
    (re.compile(r"""(?<![\w"'\\])([A-Za-z_][\w.\-]{0,127})\s*:\s*'((?:[^'\\]|\\.)*)'"""), sensitive_key, False),
    (re.compile(r"""(?<![\w"'\\])([A-Za-z_][\w.\-]{0,127})\s*:\s*\\"((?:[^\\]|\\\\.)*?)\\\""""), sensitive_key, False),
    # application/x-www-form-urlencoded e text/plain em qualquer ponto do texto, COM o primeiro campo; também a query de uma URL
    # citada no corpo.
    (re.compile(r"""(?:^|[?&;\n])([^=&\s"'{}<>,:]{1,200})=([^&#\s"'<>\\]*)"""), sensitive_field, True),
    # XML/SOAP: <password>hunter2</password>
    (re.compile(r"<((?:[\w.\-]+:)?[\w.\-]{1,128})(?:\s[^<>]*)?>([^<]+)</\1>"), sensitive_key, False),
)

_CARD = re.compile(r"(?<![A-Za-z0-9_.])(?:[0-9](?:[ \-]|%20|\+)?){12,18}[0-9](?![A-Za-z0-9_.])")


def is_card_number(digits: list[int]) -> bool:
    """Prefixo e tamanho de bandeira conhecida + Luhn (a mesma conta do app): ids numéricos comuns não passam nos três juntos."""
    count = len(digits)
    if not 13 <= count <= 19:
        return False
    two, four = digits[0] * 10 + digits[1], digits[0] * 1000 + digits[1] * 100 + digits[2] * 10 + digits[3]
    first = digits[0]
    if first == 4:
        brand = count in (13, 16, 19)  # Visa
    elif first == 5:
        brand = count == 16 and 51 <= two <= 55  # Mastercard
    elif first == 2:
        brand = count == 16 and 2221 <= four <= 2720  # Mastercard (faixa 2)
    elif first == 3:
        brand = count == 15 and two in (34, 37)  # Amex
    elif first == 6:
        brand = count == 16 and (four == 6011 or two == 65)  # Discover
    else:
        brand = False
    if not brand:
        return False
    total = 0
    for offset, digit in enumerate(reversed(digits)):
        if offset % 2 == 1:
            digit = digit * 2 - 9 if digit * 2 > 9 else digit * 2
        total += digit
    return total % 10 == 0


def redact_card_numbers(text: str) -> str:
    """Número de cartão de verdade sob QUALQUER chave (`{"card":{"number":"4242 4242 4242 4242"}}`)."""
    def swap(match: re.Match) -> str:
        digits = [int(c) for c in match.group(0).replace("%20", "") if c in "0123456789"]
        return REDACTED if is_card_number(digits) else match.group(0)
    return _CARD.sub(swap, text)


def redact_request_body(text: str) -> str:
    """Tudo o que um corpo de REQUISIÇÃO pode levar digitado por alguém: multipart, formulário, JSON (inteiro, cortado, escapado),
    GraphQL, XML e número de cartão. As respostas não passam por aqui (como no app): só pela redação de sempre (`Redactor.text`)."""
    text = redact_multipart(text)
    form = redact_form(text)
    if form is not None:
        text = form
    text = redact_json_keys(text)
    for pattern, sensitive, decode in _LOOSE_RULES:
        text = _replace_values(pattern, text, sensitive, decode)
    return redact_card_numbers(text)


TOKEN_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    # Bearer só com dígito ou 24+ caracteres: evita apagar prosa ("Bearer authentication"). Basic só vale em header (por nome).
    re.compile(r"(?i)\bBearer\s+(?:(?=[A-Za-z0-9._~+/=\-]*[0-9])[A-Za-z0-9._~+/=\-]{8,}|[A-Za-z0-9._~+/=\-]{24,})"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
]
TEXTUAL = ("text/", "application/json", "application/xml", "application/javascript", "application/x-www-form-urlencoded",
           "application/graphql", "application/ld+json", "application/xhtml", "+json", "+xml")

_ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_ulid(now_ms: int | None = None, rand: bytes | None = None) -> str:
    """ULID: 48 bits de tempo + 80 bits aleatórios, 26 caracteres Crockford."""
    ts = int(time.time() * 1000) if now_ms is None else now_ms
    value = (ts << 80) | int.from_bytes(rand if rand is not None else os.urandom(10), "big")
    out = []
    for _ in range(26):
        out.append(_ULID_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(out))


class Redactor:
    def __init__(self, secrets: Iterable[str] = (), extra_headers: Iterable[str] = ()):
        # valores curtos demais gerariam falso positivo em tudo
        self._secrets = sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True)
        self._headers = SENSITIVE_HEADERS | {h.lower() for h in extra_headers}

    def text(self, value: str) -> str:
        for secret in self._secrets:
            value = value.replace(secret, REDACTED)
        value = SENSITIVE_QUERY.sub(lambda m: m.group(1) + REDACTED, value)
        for pattern in TOKEN_PATTERNS:
            value = pattern.sub(REDACTED, value)
        return value

    def url(self, value: str) -> str:
        if "@" in value.split("?", 1)[0].split("//", 1)[-1].split("/", 1)[0]:  # user:pass@host
            scheme, sep, rest = value.partition("://")
            if sep:
                authority, slash, tail = rest.partition("/")
                value = f"{scheme}://{REDACTED}@{authority.rsplit('@', 1)[-1]}{slash}{tail}"
        # Query e fragmento: a regra dos campos de formulário (pega `?pin=`, `?otp=`, `?pass=`, que a lista antiga não tinha).
        base, mark, fragment = value.partition("#")
        path, question, query = base.partition("?")
        if query:
            base = path + question + redact_pairs(query)
        if "=" in fragment:
            fragment = redact_pairs(fragment)
        return self.text(base + mark + fragment)

    def headers(self, items: Iterable[tuple[str, str]]) -> list[list[str]]:
        out = []
        for name, value in items:
            out.append([name, REDACTED if name.lower() in self._headers else self.text(value)])
        return out

    def body(self, data: bytes, kind: str = "request") -> bytes:
        try:
            decoded = data.decode("utf-8")
        except UnicodeDecodeError:
            decoded = data.decode("latin-1")
        if kind == "request":
            decoded = redact_request_body(decoded)
        return self.text(decoded).encode("utf-8")


def is_textual(content_type: str | None) -> bool:
    if not content_type:
        return False
    ct = content_type.lower().split(";", 1)[0].strip()
    return any(ct.startswith(t) if t.endswith("/") else (t in ct) for t in TEXTUAL)


def sniff_text(data: bytes) -> bool:
    """Sem Content-Type: trata como texto se parece texto (UTF-8 válido, sem NUL, quase sem controle)."""
    sample = data[:4096]
    if not sample or b"\x00" in sample:
        return False
    try:
        text = sample.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exc.start < len(sample) - 4:  # corte no meio de um caractere multibyte no fim da amostra é normal
            return False
        text = sample[: exc.start].decode("utf-8")
    controls = sum(1 for c in text if ord(c) < 32 and c not in "\r\n\t")
    return controls <= len(text) // 50


class ReqLog:
    """Escritor append-only. Uma instância por computador; thread-safe (o egress também grava de threads)."""

    def __init__(self, directory: Path, redactor: Redactor, body_quota: int = DEFAULT_BODY_QUOTA, clock=time.time):
        self.directory = Path(directory)
        self.bodies = self.directory / "bodies"
        self.bodies.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.file = self.directory / "requests.jsonl"
        self.redactor = redactor
        self.body_quota = body_quota
        self._clock = clock
        self._lock = threading.Lock()
        self._prev, self._count, self._body_bytes = self._recover()

    def _recover(self) -> tuple[str, int, int]:
        prev, count = GENESIS, 0
        if self.file.exists():
            with self.file.open("rb") as handle:
                for raw in handle:
                    if raw.strip():
                        prev = hashlib.sha256(raw.rstrip(b"\n")).hexdigest()
                        count += 1
        used = sum(p.stat().st_size for p in self.bodies.glob("*") if p.is_file())
        return prev, count, used

    @property
    def count(self) -> int:
        return self._count

    def write_body(self, record_id: str, kind: str, data: bytes, limit: int) -> dict[str, Any]:
        """Grava o corpo (redigido, truncado). Devolve campos a mesclar no registro."""
        if not data:
            return {}
        truncated = len(data) > limit
        clipped = self.redactor.body(data[:limit], kind)
        with self._lock:
            if self._body_bytes + len(clipped) > self.body_quota:
                return {f"{kind}_body_dropped": "quota"}
            name = f"{record_id}.{kind}.txt"
            path = self.bodies / name
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(clipped)
            self._body_bytes += len(clipped)
        result: dict[str, Any] = {f"{kind}_body_file": f"bodies/{name}", f"{kind}_body_bytes": len(clipped)}
        if truncated:
            result[f"{kind}_body_truncated"] = True
        return result

    def append(self, record: Mapping[str, Any]) -> dict[str, Any]:
        rec = dict(record)
        rec.setdefault("id", new_ulid())
        rec.setdefault("ts", round(self._clock(), 3))
        with self._lock:
            rec["prev_sha256"] = self._prev
            line = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            fd = os.open(self.file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line + b"\n")
            finally:
                os.close(fd)
            self._prev = hashlib.sha256(line).hexdigest()
            self._count += 1
        return rec

    def read(self, since_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.file.exists():
            return out
        everything: list[dict[str, Any]] = []
        with self.file.open("rb") as handle:
            for raw in handle:
                if raw.strip():
                    everything.append(json.loads(raw))
        if since_id is None:
            return everything[-limit:]
        # Ordem do ARQUIVO (não do id): registros do browser chegam ao fim da requisição com o ULID do começo dela.
        position = next((i for i, rec in enumerate(everything) if rec["id"] == since_id), None)
        if position is None:
            out = [rec for rec in everything if rec["id"] > since_id]
        else:
            out = everything[position + 1:]
        return out[:limit]

    def body_path(self, relative: str) -> Path | None:
        path = (self.directory / relative).resolve()
        if self.bodies.resolve() not in path.parents or not path.is_file():
            return None
        return path


def verify_chain(file: Path) -> tuple[bool, int | None]:
    """`(True, None)` se a cadeia está íntegra; `(False, n)` com a linha (1-based) onde ela quebra."""
    prev = GENESIS
    with Path(file).open("rb") as handle:
        for number, raw in enumerate(handle, start=1):
            line = raw.rstrip(b"\n")
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                return False, number
            if rec.get("prev_sha256") != prev:
                return False, number
            prev = hashlib.sha256(line).hexdigest()
    return True, None
