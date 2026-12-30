"""Limpeza: transforma o que o app mandou no valor certo da coluna, ou diz por que não dá.

Uma função por tipo (`TYPES`), `item` para a linha inteira, `pick` para achar um campo no item cru, `latest` para tirar repetidos e `show`
para escrever o valor na tela. Quatro regras valem para tudo aqui:

- Vazio ("", "-", "N/A", "null"...) vira None. Isso não é erro.
- O que não dá para ler lança `Unreadable`. Nada vira zero, hoje ou outro valor em silêncio.
- O que tem duas leituras lança `Unclear`, e a mensagem diz a opção do campo que resolve. Só o próprio valor serve de prova: "1.234,56" tem
  uma leitura, "1.234" tem duas.
- Uma opção vale para a coluna inteira: valor que a contradiz é erro, nunca exceção. Opção errada é `ValueError`, mesmo com valor vazio.

As mensagens completam a frase `"coluna" could not be read: ...`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import decimal as dec
import html.entities
import inspect
import json as jsonlib
import re
import unicodedata
import urllib.parse
import zoneinfo
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Any, NamedTuple

from racky import values

MAX_CHANGES = 20   # trocas que a tela mostra por item
MAX_LINE = 400     # letras de um valor que não é texto livre
MAX_DIGITS = 38    # o que um decimal guarda nos bancos


class Unreadable(ValueError):
    """O valor não é do tipo da coluna."""


class Unclear(Unreadable):
    """O valor tem mais de uma leitura. A mensagem diz qual opção do campo resolve."""


class Type(NamedTuple):
    function: Callable[..., Any]
    column: str  # tipo de coluna, um de `values.TYPES`


def value(type: str, raw: Any, **options: Any) -> Any:
    """`value("money", "R$ 1.249,90")`: a função do tipo, pelo nome."""
    if type not in TYPES:
        raise ValueError(f'"{type}" is not a type. Types: {", ".join(TYPES)}.')
    return TYPES[type].function(raw, **options)


# Texto ---------------------------------------------------------------------------------------------------------------------------
_EMPTY = {"", "-", "--", "---", "–", "—", "n/a", "#n/a", "n/d", "#n/d", "null", "(null)", "<null>", "nan", "nat", "<na>", "\\n"}
_NOTHING = _EMPTY | {"none", "na", "nil", "undefined"}  # num nome ou num texto livre estas são palavras de verdade
# O que não se vê e atrapalha, e a metade de emoji que sobra quando o app corta um texto no meio: ela nem existe em UTF-8.
_UNSEEN = re.compile("[\0-\x08\x0e-\x1b\x7f-\x84\x86-\x9f\xad\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff"
                     "\ud800-\udfff]")
_ENTITY = re.compile("&(#[0-9]{1,7}|#x[0-9a-f]{1,6}|[a-z]{2,8}[0-9]{0,2});", re.IGNORECASE)


def _reading(codec: str, alone: str) -> tuple[re.Pattern[str], dict[str, int]]:
    """Como se vê que um texto em UTF-8 foi lido em `codec`, e o byte de cada letra dele.

    Bastam duas letras quebradas em seguida, ou um emoji. `alone` diz que outras bastam sozinhas; nele ~ é um byte de continuação.
    """
    code = {chr(n): n for n in range(0xA0)} | {one: n for n in range(0x80, 0x100) for one in bytes([n]).decode(codec, "ignore")}
    two, three, four, more = ("[" + "".join(one for one, n in code.items() if first <= n < last) + "]"
                              for first, last in ((0xC2, 0xE0), (0xE0, 0xEE), (0xF0, 0xF5), (0x80, 0xC0)))
    return re.compile(f"(?:{two}{more}|{three}{more}{{2}}){{2}}|{four}{more}{{3}}|{alone.replace('~', more)}", re.VERBOSE), code


# "JoÃ£o" passou por um Windows, "Jo√£o" por um Mac e "Jo├úo" pelo DOS. São pares de letras que texto certo não tem, menos no fim de uma
# palavra em maiúsculas: "IRMÔ, "AMANHÃ…" e "MANHÃ–TARDE" existem.
_READINGS = (
    _reading("cp1252", r"""
        (?<=[a-zß-ÿ])[ÃÄÅ]~ | [ÃÄÅ]~(?=[a-zß-ÿ])            # JoÃ£o, SÃ£o: uma maiúscula no meio de minúsculas
      | (?<![^\W\d_])Ã~                                      # "Ã© bom", 10Ã—15: nenhuma palavra começa com Ã
      | [ÃÄÅ](?![\xa0…–—‘-„†•™‹›©ª«®°-´·¹º»])~              # JOÃƒO, CAFÃ‰: um sinal que não vem depois de uma palavra
      | [ÃÄÅ](?![\xa0…–—’])~(?=[^\W\d_])                    # ANTÃ”NIO, ESPAÃ‘A: um sinal no meio dela
      | (?<![A-ZÀ-Þ])Â[\xa0-¿] | â~~ | ï»¿                   # 1Âº, 10Â°C, â€œoiâ€
    """),
    _reading("mac_roman", r"[√¬]~ | [ƒ≈](?=[^\W\d_])~ | ‚~~"), _reading("cp850", r"[├┬]~ | [─┼](?=[^\W\d_])~ | Ô~~"))
_ALIKE = ({wide: wide - 0xFEE0 for wide in range(0xFF01, 0xFF5F)}  # o teclado japonês e o chinês escrevem "１２％" e "ａｎａ＠"
          | str.maketrans(dict.fromkeys("−–—‐‑‒﹣", "-") | dict.fromkeys("’‘´`ʼ", "'") |
                          {"￥": "¥", "￡": "£", "￦": "₩", "٫": ".", "٬": ",", "٪": "%"}))
_LABEL = r"[^\W_](?:[\w-]{0,61}[^\W_])?"  # um pedaço de "www.example.com"
_HOST = re.compile(rf"(?:{_LABEL}\.)+{_LABEL}")
_EMAIL = re.compile(rf"[a-z0-9_+](?:[a-z0-9.!#$%&'*+/=?^_`{{|}}~-]{{0,62}}[a-z0-9_+=~-])?@(?:{_LABEL}\.)+[^\W\d_][\w-]{{0,61}}[^\W_]")
_SMALL = set("da de do das dos e di del della van von der den la las le du y bin al".split())
_SHORT = set("jr sr dr mr mrs ms st ltd ng".split())  # sem vogal, mas não são siglas
_ROMAN = re.compile(r"(?=..)X{0,3}(?:IX|IV|V?I{0,3})")


def text(raw: Any) -> str | None:
    """Texto livre: sai o espaço em volta e o que não se vê, fica o resto. Uma lista de valores vira "a, b"."""
    if isinstance(raw, (list, tuple)):
        raw = ", ".join(one for one in map(text, raw) if one)
    found = unicodedata.normalize("NFC", _UNSEEN.sub("", _text(raw))).replace("\r\n", "\n").replace("\xa0", " ").strip()
    return None if found.lower() in _EMPTY else found


def id(raw: Any) -> str | None:
    """Um código: sempre texto, para "00123" não virar 123. Número que perdeu algarismos no caminho não serve de chave e é recusado."""
    found = _line(raw, _EMPTY)
    if found is None:
        return None
    if isinstance(raw, bool) or isinstance(raw, (float, Decimal)) and not found.isdigit():
        raise Unreadable(f"{_quote(raw)} is not an id.")
    _refuse_rounded(raw, 0)
    return found


def email(raw: Any) -> str | None:
    """Em minúsculas. Aceita "Ana <ana@example.com>" e "mailto:"; erro de digitação ("gmail.con") não é adivinhado."""
    found = _usual(raw)
    if found is None:
        return None
    inside = re.search(r"<([^<>]*)>$", found)
    address = (inside[1] if inside else found).lower().removeprefix("mailto:").strip(" \"'<>;,").rstrip(".")
    if address.count("@") > 1:
        raise Unreadable(f"{_quote(raw)} has more than one e-mail.")
    if not _EMAIL.fullmatch(address) or ".." in address or len(address) > 254:
        raise Unreadable(f"{_quote(raw)} is not an e-mail.")
    return address


def url(raw: Any) -> str | None:
    """Endereço da web completo: põe "https://" quando falta e deixa o site em minúsculas. O caminho fica como veio."""
    found = _line(raw, limit=4096)
    if found is None:
        return None
    full = found if re.match(r"[a-z][a-z0-9+.-]*://", found, re.IGNORECASE) else "https://" + found.removeprefix("//")
    try:
        parts = urllib.parse.urlsplit(full)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        host = ""
    if not _HOST.fullmatch(host) or parts.scheme not in ("http", "https") or "@" in parts.netloc:
        safe = re.sub(":[^/@]*@", ":...@", re.split("[?#]", found)[0])  # a senha e o que vem depois do ? não vão para a mensagem
        raise Unreadable(f"{_quote(safe)} is not a web address.")
    site = host if port in (None, 443 if parts.scheme == "https" else 80) else f"{host}:{port}"
    return urllib.parse.urlunsplit(parts._replace(netloc=site)).replace(" ", "%20")


def name(raw: Any) -> str | None:
    """Nome de gente ou de empresa. As maiúsculas só mudam quando o texto inteiro está em maiúsculas ou em minúsculas: "MARIA DA SILVA".

    Quem escreveu "McDonald" ou "van Dijk" sabia o que fazia.
    """
    found = _line(raw, _EMPTY)
    if found is None or found not in (found.upper(), found.lower()):
        return found
    words = found.split(" ")
    return " ".join(_capital(word, first=i == 0, last=i == len(words) - 1) for i, word in enumerate(words))


def _capital(word: str, first: bool, last: bool) -> str:
    low = word.lower().replace("i̇", "i")  # o İ turco vira duas letras no lower()
    if low in _SMALL and not first and not last:
        return low
    if last and not first and _ROMAN.fullmatch(word.upper()):
        return word.upper()
    if re.fullmatch("[B-DF-HJ-NP-TV-XZ]{2,5}", word) and low not in _SHORT:
        return word  # sem vogal é sigla: BMW, JBS
    done = re.sub(r"(?:^|(?<=[-/.(&])|(?<=\b[dlo]['’]))[^\W\d_]", lambda m: m[0].upper(), low)
    return re.sub(r"\bMc[a-z]", lambda m: "Mc" + m[0][2].upper(), done)


def _text(raw: Any) -> str:
    """Um valor só, como texto. Objeto, lista e binário não têm um texto certo."""
    if isinstance(raw, str):
        return _mended(raw)
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return "true" if raw else "false"
    if isinstance(raw, (int, float, Decimal)):
        found = exact(raw)
        if abs(found.adjusted()) > MAX_LINE:  # "1e999999999" cabe em doze letras num JSON e em um giga por extenso
            raise Unreadable(f"{_quote(raw)} is too large or too precise.")
        return format(found, ".0f" if found.is_finite() and found == found.to_integral_value() else "f")
    if isinstance(raw, dt.date):
        return raw.isoformat()
    raise Unreadable(f"{_quote(raw)} is not a single value.")


def _mended(found: str) -> str:
    """Conserta o texto que passou por um programa que não sabia ler UTF-8, uma ou mais vezes. Só mexe se o texto inteiro volta."""
    if found.isascii():
        return found
    for proof, code in _READINGS:
        if proof.search(found):
            with contextlib.suppress(KeyError, UnicodeDecodeError):
                return _mended(bytes(map(code.__getitem__, found)).decode())
    return found


def _line(raw: Any, empty: set[str] = _NOTHING, limit: int = MAX_LINE) -> str | None:
    """Uma linha só, sem espaço sobrando, letra que não se vê nem pedaço de HTML ("R$&nbsp;10"); None quando está vazio."""
    whole = _ENTITY.sub(lambda m: html.unescape(m[0]) if m[1][0] == "#" or m[0][1:] in html.entities.html5 else m[0], _text(raw))
    found = " ".join(_UNSEEN.sub("", unicodedata.normalize("NFC", whole)).split())
    if len(found) > limit:
        raise Unreadable(f"{_quote(found)} is too long.")
    return None if found.lower() in empty else found


def _usual(raw: Any) -> str | None:
    """Uma linha com os sinais e os algarismos de sempre: "٣٤" é 34, "％" é "%", e os vários traços e apóstrofos viram um só."""
    found = _line(raw)
    if found is None or found.isascii():
        return found
    return re.sub(r"[^\0-\x7f]", lambda m: str(unicodedata.decimal(m[0], m[0])), found.translate(_ALIKE))


def _bare(written: str) -> str:
    """Sem acento: "março" e "marco" são a mesma palavra."""
    return "".join(c for c in unicodedata.normalize("NFD", written) if not unicodedata.combining(c))


def _quote(raw: Any) -> str:
    """O valor dentro de uma mensagem: curto e numa linha."""
    found = " ".join(str(raw).split())
    return f'"{found[:57]}..."' if len(found) > 60 else f'"{found}"'


def _refuse_rounded(raw: Any, least: int) -> None:
    """Um código ou um inteiro que perdeu algarismos: o float guarda 15, e a planilha escreve os longos como "7,89123E+12".

    `least` é o menor expoente que conta como perda: o R escreve 100000 como 1e+05, e aí nada se perdeu.
    """
    power = re.fullmatch(r"\s*-?[0-9](?:[.,][0-9]+)?E\+([0-9]+)\s*", raw, re.IGNORECASE) if isinstance(raw, str) else None
    if isinstance(raw, float) and abs(raw) >= 1e15 or power and int(power[1]) >= least:
        raise Unreadable(f"{_quote(raw)} was rounded on the way and lost digits. Send it as text.")


def _allow(option: str, given: Any, *choices: Any) -> None:
    if given not in choices:
        allowed = " or ".join(jsonlib.dumps(one) for one in choices if one is not None)
        raise ValueError(f'"{option}" must be {allowed}, not {_quote(given)}.')


# Números -------------------------------------------------------------------------------------------------------------------------
_WIDE = dec.Context(prec=80)
_WRITTEN = re.compile(r"""([^0-9]*?)
    ( (?:(?:^|(?<=[ (+$€£-]))[.,])? [0-9](?:[0-9.,'\ ]*[0-9])? (?:E[+-]?[0-9]{1,3}(?![0-9]))? )  # ".5" só quando o ponto não é de "Rs.500"
    ([^0-9]*)""", re.VERBOSE | re.IGNORECASE)
_SIGN = re.compile(r"^[+-]|[+-] ?(?=\n)|(?<=\n)[+-]")  # no começo de tudo, logo antes do número ou encostado depois dele
_SHAPES = {  # milhar de 3 em 3 com o mesmo separador, à indiana (12,34,567) ou nenhum
    ".": re.compile(r"(?:[0-9]*|[0-9]{1,3}([, '])[0-9]{3}(?:\1[0-9]{3})*|[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3})(?:\.[0-9]+)?"),
    ",": re.compile(r"(?:[0-9]*|[0-9]{1,3}([. '])[0-9]{3}(?:\1[0-9]{3})*)(?:,[0-9]+)?"),
}
_UNITS = {"cents": -2, "micros": -6}
_COUNTS = set("un und unid unidade unidades unit units pc pcs pç pçs peça peças piece pieces item items itens".split())
_PERCENT = {"%", "percent", "per cent", "pct", "por cento", "por ciento"}
_EACH = re.compile(r"(?: ?/ ?|(?:^| )(?:per|por) )[^\W\d_]+\.?$|(?:^| )(?:each|cada)$", re.IGNORECASE)  # "9,90/kg", "49 por mês"


def money(raw: Any, *, decimal: str | None = None, unit: str | None = None) -> Decimal | None:
    """Um valor sem a moeda: "R$ 1.249,90", "1,249.90 USD", "(1 249,90)" e "1249,90-" são lidos como a pessoa escreveu.

    "1.234" e "1,234" são `Unclear`: podem ser mil duzentos e trinta e quatro ou um e pouco. `decimal` ("," ou ".") diz como a coluna
    escreve os centavos. Em qualquer outra forma a escrita já prova: "1.234,56", "12,5", "0.123" e "1.234.567" têm uma leitura só, e número
    de JSON também. `unit`: "cents" quando 8900 quer dizer 89.00, "micros" quando são milionésimos. Moeda sem centavos (JPY, CLP) não vem em
    cents.
    """
    _allow("unit", unit, None, *_UNITS)
    found, around = _number(raw, decimal, "an amount")
    if found is None:
        return None
    if isinstance(raw, float) and abs(raw) < 1e-9 and _size(found) > 15:
        return Decimal("0.00")  # a sobra de 0.1 + 0.2 - 0.3 em float é 5.55e-17, e um saldo zerado não está "acima de zero"
    around = _EACH.sub("", around)
    if around and not _currencies(around):
        raise Unreadable(f'{_quote(raw)} has "{around}", which is not a currency.')
    return _places(found.scaleb(_UNITS.get(unit, 0), _WIDE), 2)


def number(raw: Any, *, decimal: str | None = None, unit: str | None = None) -> Decimal | None:
    """Um número qualquer. "1.234" e "1,234" são `Unclear` pela mesma razão de `money`, e `decimal` resolve.

    Unidade de contagem sai ("12 un." é 12). Outra só sai quando `unit` diz qual é: com "5 kg" e "300 g" na mesma coluna, tirar a unidade
    estraga o dado.
    """
    if unit is not None and not isinstance(unit, str):
        raise ValueError(f'"unit" must be text, for example "kg", not {_quote(unit)}.')
    found, around = _number(raw, decimal, "a number")
    if found is None:
        return None
    if around and around.rstrip(".").casefold() not in (_COUNTS if unit is None else {unit.casefold()}):
        raise Unreadable(f'{_quote(raw)} has "{around}". {_other_type(around, unit)}')
    return _places(found, 0)


def _other_type(around: str, unit: str | None) -> str:
    """O que fazer com o que veio junto de um número."""
    if around.casefold() in _PERCENT:
        return "Use the type percent."
    if around in _CURRENCIES or not around.isalpha() and _currencies(around):  # "ft" também é florim, mas num número é pé
        return "Use the type money."
    return f'The "unit" of this column is "{unit}".' if unit else f'Set "unit" to "{around}" if the whole column is in it.'


def integer(raw: Any, *, decimal: str | None = None, unit: str | None = None) -> int | None:
    """Um número inteiro de até 64 bits. "12.0" é 12; "12.5" é erro, nunca arredonda. O resto é como `number`."""
    _refuse_rounded(raw, 11)
    found = number(raw, decimal=decimal, unit=unit)
    if found is None:
        return None
    if found != found.to_integral_value():
        raise Unreadable(f"{_quote(raw)} is not a whole number.")
    if not -2 ** 63 <= found < 2 ** 63:
        raise Unreadable(f"{_quote(raw)} is too large for a whole number. If it is a code, use the type id.")
    return int(found)


def percent(raw: Any, *, decimal: str | None = None, fraction: bool | None = None) -> Decimal | None:
    """Em pontos: "12,5%" e "12,5 por cento" são 12.5. Sem o sinal, 0.125 pode ser 12.5% ou 0.125%: `fraction` diz se 1 é 100%."""
    _allow("fraction", fraction, None, True, False)
    found, around = _number(raw, decimal, "a percent")
    if found is None:
        return None
    if around and around.casefold() not in _PERCENT:
        raise Unreadable(f'{_quote(raw)} has "{around}", which is not a percent sign.')
    if found and not around and fraction is None:
        raise Unclear(f'{_quote(raw)} has no percent sign. Set "fraction" to true if 1 means 100%, or to false if 1 means 1%.')
    return _places(found.scaleb(2, _WIDE) if fraction and not around else found, 0)


def _number(raw: Any, decimal: str | None, what: str) -> tuple[Decimal | None, str]:
    """O número e o que está escrito em volta dele ("R$", "un"). Número de verdade não tem nada em volta."""
    _allow("decimal", decimal, None, ",", ".")
    around = ""
    if isinstance(raw, (int, float, Decimal)) and not isinstance(raw, bool):
        found = exact(raw)
        if found.is_nan():
            return None, ""
    else:
        written = _usual(raw)
        if written is None:
            return None, ""
        parts = _WRITTEN.fullmatch(written)
        if not parts:
            if written.endswith("-") and _currencies(written[:-1]):
                return Decimal(0), ""  # "R$ -" é como o formato contábil da planilha mostra o zero
            raise Unreadable(f"{_quote(raw)} has more than one number." if re.search("[0-9]", written) else f"{_quote(raw)} is not {what}.")
        found = Decimal(_dotted(parts[2].upper(), decimal, raw))
        negative, around = _signs(parts[1], parts[3], raw)
        found = found.copy_negate() if negative else found
    if not found.is_finite() or len(found.as_tuple().digits) > MAX_DIGITS or abs(found.adjusted()) >= MAX_DIGITS:
        raise Unreadable(f"{_quote(raw)} is too large or too precise for a database.")
    return found, around


def _signs(before: str, after: str, raw: Any) -> tuple[bool, str]:
    """Se é negativo, e as palavras que sobraram em volta do número. O sinal vem antes, depois, ou como parênteses na contabilidade."""
    after = re.sub("^[.,]--?(?![^ ])", "", after)  # "5,-" é 5,00 na Alemanha e na Holanda
    signs = []
    if before.count("(") == 1 == after.count(")"):
        before, after, signs = before.replace("(", ""), after.replace(")", ""), ["-"]
    around = f"{before}\n{after}"
    signs += [one.strip() for one in _SIGN.findall(around)]
    if len(signs) > 1:
        raise Unreadable(f"{_quote(raw)} has two signs.")
    return signs == ["-"], " ".join(_SIGN.sub("", around).split())


def _dotted(written: str, decimal: str | None, raw: Any) -> str:
    """O número só com algarismos e ponto decimal. Aqui mora a escolha entre milhar e centavos."""
    body, _, power = written.partition("E")
    marks = [c for c in body if c in ".,"]
    if decimal is None and not power and re.fullmatch(r"(?!0+[.,])[0-9]{1,3}[.,][0-9]{3}", body):
        other = "," if marks[0] == "." else "."
        raise Unclear(f'{_quote(raw)} can be {body.replace(marks[0], "")} or {body.replace(marks[0], ".")}. '
                      f'Set "decimal" to "{other}" for the first or to "{marks[0]}" for the second.')
    point = decimal or (marks[-1] if marks else ".")
    if decimal is None and marks.count(point) > 1:  # separador que se repete é o de milhar
        point = "," if point == "." else "."
    if not _SHAPES[point].fullmatch(body):
        raise Unreadable(f"{_quote(raw)} is not written like a number." if decimal is None else
                         f'{_quote(raw)} does not fit "decimal": "{decimal}". Leave "decimal" out if the column mixes styles.')
    plain = re.sub(f"[ '{',' if point == '.' else '.'}]", "", body).replace(point, ".")
    return f"{plain}E{power}" if power else plain


def exact(raw: int | float | Decimal) -> Decimal:
    """O número sem o ruído binário do float: 0.1 + 0.2 volta a ser 0.3, e 100000.10 - 99999.95 a ser 0.15.

    Até 15 algarismos o float guarda o que foi digitado, e nada muda. Com 16 ou 17 é ruído o fim que, cortado, deixa um número bem mais
    curto; quanto mais se corta, mais curto ele tem que ficar. Número inteiro não tem ruído.
    """
    found = Decimal(repr(raw) if isinstance(raw, float) else raw)
    if isinstance(raw, float) and not raw.is_integer() and _size(found) > 15:
        for size in range(15, 9, -1):
            short = Decimal(f"{raw:.{size}g}")
            if _size(short) <= 2 * size - 17:
                return short
    return found


def _size(number: Decimal) -> int:
    """Quantos algarismos ele tem, sem os zeros do fim."""
    return len(number.normalize().as_tuple().digits)


def _places(found: Decimal, least: int) -> Decimal:
    """As casas que o número tem, sem zero sobrando, e nunca menos que `least`: 1249.9 em dinheiro é 1249.90."""
    if not found:
        return Decimal(0).scaleb(-least)
    found = found.normalize(_WIDE)
    return found.quantize(Decimal(1).scaleb(-max(-int(found.as_tuple().exponent), least)), context=_WIDE)


# Datas e horas -------------------------------------------------------------------------------------------------------------------
# Em inglês, português, espanhol, francês, italiano, alemão e holandês, sem acento.
_MONTHS = {word: number for number, words in enumerate("""
    jan january janeiro ene enero janv janvier gen gennaio januar janner januari
    feb february fev fevereiro febrero fevr fevrier febbraio februar februari
    mar march marco marzo mars marz mrz maart mrt
    apr april abr abril avr avril aprile
    may mai maio mayo mag maggio mei
    jun june junho junio juin giu giugno juni
    jul july julho julio juil juill juillet lug luglio juli
    aug august ago agosto aout augustus
    sep sept september set setembro septiembre setiembre septembre settembre
    oct october out outubro octubre octobre ott ottobre okt oktober
    nov november novembro noviembre novembre
    dec december dez dezembro dic diciembre decembre dicembre dezember""".strip().splitlines(), 1) for word in words.split()}
_IGNORED = set("""t of the at on de do del as a las le alle ore um uhr h hs hrs horas mon monday tue tues tuesday wed wednesday thu thur
    thurs thursday fri friday sat saturday sun sunday seg segunda ter terca qua quarta qui quinta sex sexta sab sabado dom domingo feira
    lun lunes martes mie miercoles jue jueves vie viernes lundi mardi mercredi jeudi vendredi samedi dimanche lunedi martedi mercoledi
    giovedi venerdi sabato domenica montag dienstag mittwoch donnerstag freitag samstag sonntag maandag dinsdag woensdag donderdag vrijdag
    zaterdag zondag mer jeu ven sam dim gio mo di mi fr sa so ma wo vr za zo""".split())
_EASTERN = tuple((re.compile(found), written) for found, written in {  # 2026年12月23日(水) 午後1:04, 2026-12-23 오후 1:04
    r"[月火水木金土日]曜日?|[월화수목금토일]요일|(?:星期|週|周)[一二三四五六日天]|\([月火水木金土日월화수목금토일]\)": "",
    "[年月년월]": "-", "[日일]": " ",
    "(?:上午|午前|오전) ?([0-9:]+)": r"\1 am", "(?:下午|午後|오후) ?([0-9:]+)": r"\1 pm"}.items())
_CLOCK = re.compile(r"""(?<![0-9:.,/+-])(?P<hour>[0-9]{1,2})
    (?: [:h](?P<minute>[0-9]{2}) (?: min\b | :(?P<second>[0-9]{2}) (?:[.,](?P<part>[0-9]+))? )? | h(?![a-z0-9]) | (?=[ ]?[ap][.]?[ ]?m\b) )
    (?: [ ]?(?P<half>[ap])[.]?[ ]?m\b[.]? )?
    (?: [ ]?(?P<zone> (?: [+-][0-9]{2} | (?:utc|gmt)[+-][0-9]{1,2} ) (?: :?[0-9]{2} )? (?![0-9]) | utc\b | gmt\b | z\b ) )?""", re.VERBOSE)
_DAY = r"((?:19|20)[0-9]{2})(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])"
_PACKED = re.compile(rf"(?<![0-9]){_DAY}(?:[t ]?([01][0-9]|2[0-4])([0-5][0-9])([0-5][0-9])?)?(?![0-9])")
_NANO = Decimal("0.001")
_EPOCH = {9: 10 ** 6, 10: 10 ** 6, 12: 10 ** 3, 13: 10 ** 3, 15: 1, 16: 1, 18: _NANO, 19: _NANO}  # quantos algarismos → microssegundos
_NAMED = {"utc": 0, "gmt": 0, "brt": -3, "brst": -2}  # o Java escreve as duas últimas, e nenhum outro lugar usa
_ZONE = 'Set "zone", for example "America/Sao_Paulo".'


def date(raw: Any, *, day_first: bool | None = None, zone: str | None = None, excel: bool = False) -> dt.date | None:
    """Um dia. "03/04/2026" é `Unclear`: 3 de abril ou 4 de março, e `day_first` diz qual. "23/12/2026" e "03/03/2026" só têm uma leitura.

    Lê ISO, 20261223, dia/mês/ano, 2026年12月23日 e o mês por extenso em sete línguas: "23 de dezembro de 2026", "Dec 23, 2026".
    Ano com dois algarismos: 00 a 39 é 2000 e 40 a 99 é 1900. "23/12/26" sem `day_first` ainda pode ser 26 de dezembro de 2023.
    Texto com hora dá o dia como está escrito; com `zone`, o dia naquele lugar. Segundos desde 1970 não têm dia sem `zone`.
    `excel`: 46379 é um dia da planilha. Sem ela, um número pequeno é `Unclear`.
    """
    place = _date_options(day_first, zone, excel)
    written = _moment(raw, excel)
    if written is None:
        return None
    found = _epoch(written, raw)
    if found is None:
        day, clock, offset = _written(written, day_first, raw)
        if not (offset and place):
            return day
        found = _utc(dt.datetime.combine(day, clock), offset, place, raw)
    if not place:
        raise Unclear(f"{_quote(raw)} is a moment, and its day depends on the place. {_ZONE}")
    return found.astimezone(place).date()


def time(raw: Any, *, day_first: bool | None = None, zone: str | None = None, excel: bool = False) -> dt.datetime | None:
    """Um momento, sempre em UTC. Sem fuso no texto é `Unclear` até `zone` dizer de onde é o relógio: "America/Sao_Paulo".

    Lê o que `date` lê, com hora ("15:04:31.123", "3:04 PM", "15h04"), e também segundos, milis, micros ou nanos desde 1970, pelo tamanho.
    Só o dia vale como meia-noite em `zone`. A hora que o relógio repete é a primeira; a que ele pula vale uma hora depois, como na agenda.
    """
    place = _date_options(day_first, zone, excel)
    written = _moment(raw, excel)
    if written is None:
        return None
    found = _epoch(written, raw)
    if found is not None:
        return found
    day, clock, offset = _written(written, day_first, raw)
    return _utc(dt.datetime.combine(day, clock or dt.time()), offset, place, raw)


def _date_options(day_first: Any, zone: Any, excel: Any) -> zoneinfo.ZoneInfo | None:
    _allow("day_first", day_first, None, True, False)
    _allow("excel", excel, True, False)
    return None if zone is None else _zone(zone)


def _zone(name: Any) -> zoneinfo.ZoneInfo:
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, TypeError, AttributeError, OSError) as error:
        raise ValueError(f'"zone" must be a name like "America/Sao_Paulo", not {_quote(name)}.') from error


_NEVER = re.compile("0+(?:[.]0+)?|(?:0000-00-00|0001-01-01|00/00/(?:00)?00|0?1/0?1/0001)(?:[t ].*)?")


def _moment(raw: Any, excel: bool) -> str | None:
    """O texto a ler, em minúsculas. None para o vazio e para a data zerada, que é como os sistemas escrevem "sem data"."""
    found = (_usual(raw) or "").lower()
    if not found or _NEVER.fullmatch(found):
        return None
    if excel and re.fullmatch(r"[0-9]{1,7}(?:[.,][0-9]+)?", found):
        return _from_excel(Decimal(found.replace(",", ".")), raw)
    return found


def _from_excel(serial: Decimal, raw: Any) -> str:
    """O dia 1 da planilha é 1/1/1900, e ela conta um 29/2/1900 que não existiu. O relógio dela não tem fuso."""
    if not 1 <= serial < 2958466:  # 31/12/9999
        raise Unreadable(f"{_quote(raw)} is not a day of a spreadsheet.")
    moment = dt.datetime(1899, 12, 31 if serial < 60 else 30) + dt.timedelta(milliseconds=round(serial * 86_400_000))
    return moment.isoformat(" ")


def _epoch(written: str, raw: Any) -> dt.datetime | None:
    """Segundos, milis, micros ou nanos desde 1970. Com 12 algarismos, "202612231204" é a hora escrita, não milis de 1976."""
    found = re.fullmatch(r"-?([0-9]+)(?:[.,][0-9]+)?", written)
    if not found or len(found[1]) not in _EPOCH or _PACKED.fullmatch(written):
        return None
    hour = re.fullmatch(_DAY + "([01][0-9]|2[0-3])", written)
    if hour and isinstance(raw, str):  # o Google Analytics escreve a hora assim: 2026122312
        better = "{}-{}-{} {}:00".format(*hour.groups())
        raise Unclear(f'{_quote(raw)} can be an hour of a day or seconds since 1970. Send it as "{better}".')
    micros = int(Decimal(written.replace(",", ".")) * _EPOCH[len(found[1])])
    return dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(microseconds=micros)


def _written(written: str, day_first: bool | None, raw: Any) -> tuple[dt.date, dt.time | None, dt.tzinfo | str | None]:
    """O dia, a hora e o fuso de uma data escrita. O fuso é um deslocamento ou a sigla que está no texto."""
    if re.fullmatch(r"-?[0-9]{1,7}(?:[.,][0-9]+)?", written):
        raise Unclear(f'{_quote(raw)} is only a number. Set "excel" to true if it is a day of a spreadsheet.')
    text = _one_style(written)
    clock = _CLOCK.search(text)
    rest = f"{text[:clock.start()]} {text[clock.end():]}" if clock else text
    rest = re.sub(r"(?<=[0-9])(?:st|nd|rd|th|er|º|°|o\b)", "", rest)
    others = [word for word in re.findall(r"[^\W\d_]+", rest) if word not in _IGNORED and word not in _MONTHS]
    if len(others) > 1 or others and not (clock and re.fullmatch("[a-z]{3,5}", others[0])):  # a sobra pode ser "EST"
        raise Unreadable(f"{_quote(raw)} is not a date.")
    offset: dt.tzinfo | str | None = _offset(clock["zone"], raw) if clock and clock["zone"] else None
    if others and offset is None:
        offset = dt.timezone(dt.timedelta(hours=_NAMED[others[0]])) if others[0] in _NAMED else others[0]
    try:
        at, late = _clock(clock) if clock else (None, dt.timedelta())
        return _day(rest, day_first, raw) + late, at, offset
    except Unreadable:
        raise
    except (ValueError, OverflowError):
        raise Unreadable(f"{_quote(raw)} is not a real date or time.") from None


def _one_style(written: str) -> str:
    """O que só uma máquina ou uma língua escreve, na forma comum: "20261223", "2026年12月23日", "23/Dec/2026:12:04:31"."""
    for found, common in () if written.isascii() else _EASTERN:
        written = found.sub(common, written)
    text = _bare(written)
    text = re.sub(r" ?(?:\[[^\]]*\]|\([^)]*\))$", "", text)  # "[America/Sao_Paulo]" do Java, "(Brasilia Standard Time)" do JavaScript
    text = _PACKED.sub(lambda m: f"{m[1]}-{m[2]}-{m[3]}" + (f" {m[4]}:{m[5]}:{m[6] or '00'}" if m[4] else ""), text)
    text = re.sub(r"^([0-9]{2})([0-9]{2})((?:19|20)[0-9]{2})(?![0-9])", r"\1/\2/\3", text)
    return re.sub(r"(?<=/[0-9]{4}):", " ", text)


def _day(rest: str, day_first: bool | None, raw: Any) -> dt.date:
    """O dia do que sobra sem a hora: três números, ou dois e o mês por extenso."""
    months = [_MONTHS[word] for word in re.findall("[a-z]+", rest) if word in _MONTHS]
    rest = re.sub(r"[^\W\d_]+", lambda m: "M" if m[0] in _MONTHS else " ", rest)
    if len(months) != 2:
        return _named_day(rest, months[0], raw) if months else _numeric_day(rest, day_first, raw)
    day = _named_day(rest.replace("M", " ", 1), months[1], raw)
    if months[0] != 3 or day.weekday() != 1:  # "mar. 22 déc. 2026": em francês, espanhol e italiano "mar" também é a terça-feira
        raise Unreadable(f"{_quote(raw)} has two months.")
    return day


_NAMED_DAY = re.compile(r"[ ,.-]*(?:([0-9]{1,2}|[0-9]{4})[ ,./-]*)?M[ ,./-]*([0-9]{1,2}|[0-9]{4})(?:[ ,./-]+([0-9]{1,2}|[0-9]{4}))?[ ,.-]*")
_NUMERIC_DAY = re.compile(r"[ ,.-]*([0-9]{1,2}|[0-9]{4}) ?([-/. ]) ?([0-9]{1,2}) ?\2 ?([0-9]{1,2}|[0-9]{4})[ ,.-]*")


def _named_day(rest: str, month: int, raw: Any) -> dt.date:
    """O dia de "23 M 2026", "M 23 2026" ou "2026 M 23", em que M é o mês escrito por extenso."""
    found = _NAMED_DAY.fullmatch(rest)
    numbers = [one for one in found.groups() if one] if found else []
    if len(numbers) != 2:
        raise Unreadable(f"{_quote(raw)} is not a full date.")
    day, year = numbers if len(numbers[0]) < 3 else numbers[::-1]
    return dt.date(_year(year), month, int(day))


def _numeric_day(rest: str, day_first: bool | None, raw: Any) -> dt.date:
    """O dia de três números: tenta cada ordem que existe no mundo, e se só uma cai no calendário, é essa."""
    found = _NUMERIC_DAY.fullmatch(rest)
    if not found:
        raise Unreadable(f"{_quote(raw)} is not a full date.")
    a, b, c = found.group(1, 3, 4)
    if len(a) == 4:
        return dt.date(_year(a), int(b), int(c))
    orders = {True: (c, b, a), False: (c, a, b)} | ({None: (a, b, c)} if len(a) == len(c) == 2 else {})  # dia, mês ou ano na frente
    days = {order: day for order, parts in orders.items() if (day := _real(*parts))}
    if day_first is not None and days:
        if day_first not in days:
            raise Unreadable(f'{_quote(raw)} does not fit "day_first": {str(day_first).lower()}.')
        return days[day_first]
    if len(set(days.values())) > 1:
        readings = " or ".join(str(day) for day in sorted(set(days.values())))
        other = ", or send the year with four digits" if None in days else ""
        raise Unclear(f'{_quote(raw)} can be {readings}. Set "day_first" to true or false{other}.')
    if not days:
        raise Unreadable(f"{_quote(raw)} is not a day of the calendar.")
    return days.popitem()[1]


def _real(year: str, month: str, day: str) -> dt.date | None:
    try:
        return dt.date(_year(year), int(month), int(day))
    except ValueError:
        return None


def _year(written: str) -> int:
    year = int(written)
    if len(written) == 2:
        return year + (2000 if year < 40 else 1900)
    if year < 1000:
        raise ValueError(f"{written} is not a year")
    return year


def _clock(found: re.Match[str]) -> tuple[dt.time, dt.timedelta]:
    """A hora, e o dia a mais de "24:00", que é o começo do dia seguinte."""
    hour, half = int(found["hour"]), found["half"]
    if half == "a" and hour > 12 or half == "p" and hour in (0, 24):
        raise ValueError(f"{hour} {half}m is not an hour")
    if half:
        hour = hour % 12 + (12 if half == "p" else 0)
    minute, second = int(found["minute"] or 0), int(found["second"] or 0)
    if hour == 24 and not minute and not second:
        return dt.time(), dt.timedelta(days=1)
    return dt.time(hour, minute, second, int((found["part"] or "")[:6].ljust(6, "0"))), dt.timedelta()


def _offset(written: str, raw: Any) -> dt.tzinfo:
    found = re.search(r"([+-])([0-9]{1,2}):?([0-9]{2})?", written)
    if not found:
        return dt.timezone.utc
    away = dt.timedelta(hours=int(found[2]), minutes=int(found[3] or 0))
    if away > dt.timedelta(hours=14):
        raise Unreadable(f'{_quote(raw)} has "{written}", which is not a time zone.')
    return dt.timezone(-away if found[1] == "-" else away)


def _utc(local: dt.datetime, offset: dt.tzinfo | str | None, place: zoneinfo.ZoneInfo | None, raw: Any) -> dt.datetime:
    if isinstance(offset, str):
        if not place:
            raise Unclear(f'{_quote(raw)} is in "{offset.upper()}", which more than one place uses. {_ZONE}')
        if offset != str(place.tzname(local)).lower():
            raise Unreadable(f'{_quote(raw)} is in "{offset.upper()}", which is not the time of {place.key} on that day.')
        offset = place
    if not (offset or place):
        raise Unclear(f"{_quote(raw)} has no time zone. {_ZONE}")
    try:
        return local.replace(tzinfo=offset or place).astimezone(dt.timezone.utc)
    except OverflowError:
        raise Unreadable(f"{_quote(raw)} is outside the calendar.") from None


# Sim ou não, objetos, países e documentos ----------------------------------------------------------------------------------------
_YES = set("true t yes y 1 1.0 on sim s verdadeiro v si verdadero oui vrai vero ja wahr waar".split())  # como cada Excel escreve
_NO = set("false f no n 0 0.0 off nao falso non faux nein falsch nee onwaar".split())


def boolean(raw: Any) -> bool | None:
    """Sim ou não, nas mesmas línguas de `date`. Outro número ou outra palavra é erro."""
    found = _line(raw)
    if found is None:
        return None
    word = _bare(found.lower())
    if word not in _YES | _NO:
        raise Unreadable(f"{_quote(raw)} is not a yes or a no.")
    return word in _YES


def json(raw: Any) -> dict | list | None:
    """Um objeto ou uma lista, como veio ou dentro de um texto."""
    if isinstance(raw, (dict, list)):
        return raw
    found = _text(raw).strip(" \t\r\n\xa0\u200b\ufeff")
    if found.lower() in _NOTHING:
        return None
    try:
        read = jsonlib.loads(found)
    except (ValueError, RecursionError):
        read = None
    if not isinstance(read, (dict, list)):
        raise Unreadable(f"{_quote(found)} is not a JSON object or list.")
    return read


def country(raw: Any) -> str | None:
    """Código de duas letras (BR). Aceita o de três e o nome em inglês, português e espanhol. "NA" é a Namíbia, não um vazio."""
    found = _line(raw, _NOTHING - {"na"})
    if found is None:
        return None
    place = _place(found)
    if not place:
        raise Unreadable(f"{_quote(raw)} is not a country.")
    return place.code


def currency(raw: Any, *, country: str | None = None) -> str | None:
    """Código de três letras (BRL), também tirado de um valor ("R$ 10,00"). "$", "¥" e "kr" servem a vários países: `country` diz qual."""
    home = None if country is None else _country(country)
    found = _usual(raw)
    if found is None:
        return None
    codes = _currencies(re.sub(r"[0-9.,'()+-]*[0-9][0-9.,'()+-]*", " ", found).strip("(+-) "))
    if not codes:
        raise Unreadable(f"{_quote(raw)} is not a currency.")
    if len(codes) > 1:
        codes = {home.currency} & codes if home else set()
    if not codes:
        raise Unclear(f'{_quote(raw)} is used by more than one country. Set "country", for example "US".')
    return codes.pop()


def _currencies(written: str) -> set[str]:
    """As moedas que um símbolo ou código pode ser. Com dois ("$10 USD"), só as que servem aos dois. Nenhuma: não é moeda."""
    written = re.sub(r"(?i)\b(us|c|a|au|nz|hk|mx|s|r) \$", r"\1$", written)  # o eBay escreve "US $"
    written = re.sub(r"(?i)\$ ?(us|ca|au|nz|hk|mx|ar)\b", r"\1$", written)  # e em francês é "$US"
    marks = [mark.rstrip(".") for mark in written.upper().split()]
    found = [{mark} if mark in _CURRENCIES else set(_SYMBOLS.get(mark, "").split()) for mark in marks]
    return set.intersection(*found) if found else set()


def document(raw: Any) -> str | None:
    """CPF ou CNPJ sem pontuação, conferido pelos dígitos. O CNPJ novo tem letras nas 12 primeiras posições.

    Planilha come o zero da esquerda: ele volta quando não há pontuação e os dígitos conferem.
    """
    written = _usual(raw)
    if written is None:
        return None
    found = re.sub(r"^(?:CPF/CNPJ|CNPJ/CPF|CPF|CNPJ)\b[ :.]*", "", written.upper()).removesuffix(".0")
    code = re.sub("[ ./-]", "", found)
    if code == found and code.isdigit() and len(code) >= 8:
        code = code.zfill(11 if len(code) <= 11 else 14)
    if not re.fullmatch("[0-9]{11}|[0-9A-Z]{12}[0-9]{2}", code):
        raise Unreadable(f"{_quote(raw)} is not a CPF or a CNPJ.")
    most = 11 if len(code) == 11 else 9  # os pesos vão de 2 até aqui, da direita para a esquerda
    if len(set(code)) == 1 or code[-2:] != _check_digit(code[:-2], most) + _check_digit(code[:-1], most):
        raise Unreadable(f"{_quote(raw)} has wrong check digits.")
    return code


def _check_digit(code: str, most: int) -> str:
    """Módulo 11. Cada letra vale o seu código ASCII menos 48, como manda a Receita."""
    total = sum((ord(c) - 48) * (2 + i % (most - 1)) for i, c in enumerate(reversed(code)))
    return str((11 - total % 11) % 11 % 10)


_PARTICLES = set("the of and e y de do da dos das del la las los island islands ilha ilhas isla islas".split())


def _words(name: str) -> str:
    """O nome de um país para comparar: "Korea, Republic of" e "Republic of Korea" são "korea republic", "Ilhas Cook" é "cook"."""
    whole = re.sub("['’.]", "", re.sub(r"\bst\b[. ]+(?=[a-z])", "saint ", _bare(name.casefold())))
    return " ".join(sorted(set(re.findall("[a-z]+", whole)) - _PARTICLES))


def _place(written: str) -> _Country | None:
    return _COUNTRIES.get(written.lower()) or _COUNTRIES.get(_words(written))  # o código antes: "DE" e "LA" também são partículas


def _country(code: Any) -> _Country:
    """O país de uma opção `country`."""
    found = _place(str(code))
    if not found:
        raise ValueError(f'"country" must be a code like "BR", not {_quote(code)}.')
    return found


# Telefone ------------------------------------------------------------------------------------------------------------------------
class _Country(NamedTuple):
    code: str
    three: str
    calling: str   # código do país
    trunk: str     # o que se disca antes do número dentro do país e não faz parte dele (regex); "-" quando nada
    sizes: str     # quantos algarismos tem o número nacional: "9" ou "8-10"
    currency: str
    names: str


_AREA = "(?:1[1-9]|2[12478]|3[1-578]|4[1-9]|5[1345]|6[1-9]|7[134579]|8[1-9]|9[1-9])"  # os DDDs que existem
_RULES = {  # código do país: (discado antes, dentro do país; o que sobra depois do código; número que existe)
    "1": ("1?", "", r"[2-9]\d\d[2-9]\d{6}"),
    "33": ("0?", "0?", r"[1-9]\d{8}"),
    "34": ("", "", r"[5-9]\d{8}"),
    "351": ("", "", r"[236789]\d{8}"),
    "39": ("", "", r"0\d{5,10}|3\d{8,9}|8\d{5,8}"),  # o zero faz parte do número
    "44": ("0?", "0?", r"[1-357-9]\d{9}|[18]\d{8}"),
    "49": ("(?:0|(?=1[5-7]))", "0?", r"1(?:5\d{9}|[67]\d{8,9})|[2-9]\d{5,10}"),  # fixo sem o zero pode estar sem a cidade
    "51": (r"(?:0|(?=9\d{8}$))", "0?", r"9\d{8}|[1-8]\d{7}"),
    "52": ("(?:01|04[45])?", "1?", r"[2-9]\d{9}"),
    "54": ("0?", "0?", r"9?(?:11\d{8}|[2368]\d{9})|(?=\d{12}$)(?:11|[23]\d\d\d?)15\d{6,8}"),
    "55": (r"(?:0(?:\d\d)?)?", "0?", rf"{_AREA}(?:9\d{{8}}|[2-9]\d{{7}})|[3589]00\d{{6,7}}"),  # com o zero pode vir a operadora: 0 15 11
    "86": (r"(?:0|(?=1[3-9]\d{9}$))", "0?", r"1[3-9]\d{9}|[1-9]\d{9,10}"),
}
_MODERN = {  # o mesmo aparelho escrito do jeito antigo e do novo tem que virar um número só
    "54": (r"(?=\d{12}$)(11|[23]\d\d\d?)15(\d{6,8})", r"9\1\2"),  # Argentina: o 15 de dentro do país é o 9 de fora
    "55": (r"(\d\d)([6-9]\d{7})$", r"\g<1>9\2"),                   # Brasil: o WhatsApp ainda manda celular sem o nono dígito
}
_NOTES = re.compile(r"""
    \(?\b(?:tel(?:efone|ephone)?|fone|phone|cel(?:ular|l)?|mobile|m[oó]vil|fixo|whats(?:app)?|wpp|zap)\b [.]?[ ]?[:-]?[ ]?\)?
    | \b0xx | [.]0$""", re.VERBOSE)  # "Fone: ", "tel:", "(WhatsApp)", "(0xx11) ...", "11987654321.0"
_EXTENSION = re.compile(r"[ ;,(]*(?:ext(?:ension|n)?|ramal|x|\#)[ .:=]*[0-9]{1,6}\)?$")


def phone(raw: Any, *, country: str | None = None, international: bool = False) -> str | None:
    """Telefone em E.164: "(11) 98765-4321" com `country="BR"` é "+5511987654321".

    Com "+" ou "00" o número diz o país sozinho. Sem isso, `country` diz de onde é a coluna, e `international` diz que o código do país vem
    sempre na frente sem o "+", como o WhatsApp manda. Falta o DDD, sobra número ou servem dois países: erro, nunca palpite. O ramal sai.
    """
    home = None if country is None else _country(country)
    _allow("international", international, True, False)
    written = _usual(raw)
    if written is None:
        return None
    plain = re.sub(r"^([0-9]+)(?::[0-9]+)?@(?:s\.whatsapp\.net|c\.us)$", r"+\1", written.lower())  # como as bibliotecas do WhatsApp mandam
    plain = _EXTENSION.sub("", _NOTES.sub("", plain)).strip()
    digits = re.sub("[^0-9]", "", plain)
    if re.search(r"[^\W\d_]", plain) or len(digits) < 6:
        raise Unreadable(f"{_quote(raw)} is not a phone number.")
    if len(digits) > 17:  # os 15 do padrão e o "00" de quem disca de fora
        raise Unreadable(f"{_quote(raw)} has more than one phone number.")
    if re.match(r"\(?\+", plain):
        found = {_world(digits)}
    elif dialled := re.match("00|011" if home and home.calling == "1" else "00", digits):
        found = {_world(digits[dialled.end():])}
    elif international:
        found = {_coded(digits, _calling(digits))}
    elif home:
        found = {_national(digits, home), _coded(digits, home)}
    else:
        raise Unclear(f'{_quote(raw)} does not say its country. Set "country", for example "BR", '
                      'or "international" to true if the country code always comes first.')
    numbers = sorted(filter(None, found))
    if len(numbers) > 1:
        raise Unclear(f'{_quote(raw)} can be {" or ".join(numbers)}. Set "international" to true if the country code always comes first.')
    if not numbers:
        raise Unreadable(f"{_quote(raw)} is not a complete phone number.")
    if len(set(numbers[0][-8:])) == 1:  # "(11) 99999-9999" juntaria numa só todas as pessoas sem telefone
        raise Unreadable(f"{_quote(raw)} is made up, not a phone number.")
    return numbers[0]


def _calling(digits: str) -> _Country | None:
    return next((_CALLING[digits[:n]] for n in (1, 2, 3) if digits[:n] in _CALLING), None)


def _world(digits: str) -> str | None:
    """Um número que veio com "+". Código conhecido e tamanho certo bastam: a numeração dos países muda mais do que este arquivo."""
    home = _calling(digits)
    if home is None:
        return None
    least, most = _sizes(home)
    return _coded(digits, home) or (f"+{digits}" if least <= len(digits) - len(home.calling) <= most else None)


def _national(digits: str, home: _Country) -> str | None:
    """Um número escrito como se disca dentro do país."""
    before, _, number = _rule(home)
    found = re.fullmatch(f"{before}({number})", digits)
    return _join(home, found[1]) if found else None


def _coded(digits: str, home: _Country | None) -> str | None:
    """Um número que começa pelo código do país."""
    if home is None:
        return None
    _, after, number = _rule(home)
    found = re.fullmatch(f"{home.calling}{after}({number})", digits)
    return _join(home, found[1]) if found else None


def _join(home: _Country, number: str) -> str:
    if home.calling in _MODERN:
        number = re.sub("^" + _MODERN[home.calling][0], _MODERN[home.calling][1], number)
    return f"+{home.calling}{number}"


def _rule(home: _Country) -> tuple[str, str, str]:
    """A regra do país. A geral confia no tamanho; onde ele varia exige o prefixo nacional, porque sem ele pode faltar a cidade."""
    if home.calling in _RULES:
        return _RULES[home.calling]
    least, most = _sizes(home)
    if home.trunk == "-":
        return "", "", rf"\d{{{least},{most}}}"
    return f"(?:{home.trunk})" + ("?" if least == most else ""), f"(?:{home.trunk})?", rf"[1-9]\d{{{least - 1},{most - 1}}}"


def _sizes(home: _Country) -> tuple[int, int]:
    least, _, most = home.sizes.partition("-")
    return int(least), int(most or least)


# O item inteiro ------------------------------------------------------------------------------------------------------------------
TYPES = {
    "id": Type(id, "text"), "text": Type(text, "text"), "name": Type(name, "text"), "email": Type(email, "text"),
    "phone": Type(phone, "text"), "money": Type(money, "decimal"), "number": Type(number, "decimal"), "integer": Type(integer, "integer"),
    "percent": Type(percent, "decimal"), "boolean": Type(boolean, "boolean"), "date": Type(date, "date"), "time": Type(time, "time"),
    "url": Type(url, "text"), "country": Type(country, "text"), "currency": Type(currency, "text"), "document": Type(document, "text"),
    "json": Type(json, "json"),
}
Fields = Mapping[str, Mapping[str, Any]]
_ABSENT: Any = object()
_STEP = re.compile(r"(?:\[(-?[0-9]*)\]|([^.\[]+))\.?")


def item(raw: Any, fields: Fields) -> tuple[dict[str, Any], list[str], list[dict[str, str]], list[tuple[str, str]]]:
    """Um item cru pela tabela `fields` do conector: `(linha, faltando, trocas, problemas)`.

    Cada campo: `{"from": "total | order.total", "type": "money", "needed": true, "default": 0, ...opções do tipo}`. Sem `from`, vale o nome
    da coluna.

    - linha: coluna que não veio fica FORA dela, porque o destino não mexe no que não veio; a que veio vazia é None e apaga.
    - faltando: colunas `needed` sem valor nenhum.
    - trocas: `{"field", "before", "after"}` do que mudou de forma, para a tela. Espaço em volta e zero no fim não contam.
    - problemas: `(coluna, motivo)` do que veio e não deu para ler. Fica fora da linha: um valor ilegível não apaga o bom que está lá.
    """
    row: dict[str, Any] = {}
    missing, changes, unread = [], [], []
    for column, field in fields.items():
        type, options = _split(field)
        found = _find(raw, field.get("from") or column)
        try:
            cleaned = None if found is _ABSENT else value(type, found, **options)
        except Unreadable as error:
            unread.append((column, str(error)))
            continue
        if cleaned is not None:
            changes += _change(column, type, found, cleaned, options.get("zone"))
        elif field.get("default") is not None:
            cleaned = value(type, field["default"], **options)
        elif field.get("needed"):
            missing.append(column)
        if cleaned is not None or found is not _ABSENT:
            row[column] = cleaned
    return row, missing, changes[:MAX_CHANGES], unread


def problems(fields: Fields) -> list[tuple[str, str, str]]:
    """Erros escritos em `fields`, como `(caminho, mensagem, dica)`: aparecem ao ler o conector, e não com o primeiro item de verdade."""
    found = []
    for column, field in fields.items():
        type, options = _split(field)
        if type not in TYPES:
            found.append((f"{column}.type", f"{_quote(type)} is not a type.", f"Types: {', '.join(TYPES)}."))
            continue
        known = [name for name, option in inspect.signature(TYPES[type].function).parameters.items() if option.kind is option.KEYWORD_ONLY]
        hint = f"Options: {', '.join(known)}." if known else "It has no options."
        found += [(f"{column}.{name}", f"is not an option of {type}.", hint) for name in options if name not in known]
        try:
            value(type, field.get("default"), **{name: options[name] for name in known if name in options})
        except Unreadable as error:
            found.append((f"{column}.default", str(error), ""))
        except ValueError as error:
            found.append((column, str(error), ""))
    return found


def _split(field: Mapping[str, Any]) -> tuple[Any, dict[str, Any]]:
    """O tipo de um campo e as opções dele."""
    return field.get("type"), {name: given for name, given in field.items() if name not in ("from", "type", "needed", "default")}


def _change(column: str, type: str, raw: Any, cleaned: Any, zone: str | None) -> list[dict[str, str]]:
    """O antes e o depois, quando a pessoa veria diferença. O que só trocou de roupa no JSON (249.9, hora com fuso) não é troca."""
    if type == "json" or isinstance(raw, (bool, list, tuple)):
        return []
    before, after = " ".join((raw if isinstance(raw, str) else _text(raw)).split()), " ".join(show(cleaned, type, zone=zone).split())
    if isinstance(cleaned, dt.datetime) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ].*(?:Z|[+-][0-9]{2}(?::?[0-9]{2})?)", before):
        return []
    if isinstance(cleaned, dt.date) and before.replace("T", " ").startswith(after):
        return []
    if re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", before) and Decimal(before) == cleaned:
        return []
    return [] if before == after else [{"field": column, "before": _cut(before), "after": _cut(after)}]


def _cut(found: str) -> str:
    return found if len(found) <= 120 else found[:117] + "..."


def pick(item: Any, path: str, default: Any = None) -> Any:
    """O valor de um caminho: "customer.email", "lines[0].price", "tags[-1]", "lines[].sku" (todos, numa lista) e "email | customer.email".

    Vale a primeira alternativa que tem alguma coisa. Nunca lança: caminho que não existe, objeto de outra forma e texto vazio dão no
    `default`.
    """
    found = _find(item, path)
    return default if found is _ABSENT or found is None or isinstance(found, str) and not found.strip() else found


def filled(item: Any, path: str) -> Any:
    """O valor de um campo, como veio. None quando ele não veio ou veio vazio, e "-" e "N/A" também são vazio."""
    found = _find(item, path)
    return None if _empty(found) else found


def _empty(found: Any) -> bool:
    return found in (_ABSENT, None, [], {}) or isinstance(found, str) and found.strip().lower() in _EMPTY


def _find(item: Any, path: str) -> Any:
    """Como `pick`, mas separa o que não veio (`_ABSENT`) do que veio vazio: só o segundo pode apagar um valor no destino."""
    empty = _ABSENT
    for option in path.split("|"):
        found = _walk(item, option.strip())
        if _empty(found):
            empty = found if empty is _ABSENT else empty
        else:
            return found
    return empty


def unread(raw: Any, field: Mapping[str, Any]) -> str:
    """Por que este valor não serve para um campo de `gives`; "" quando serve."""
    type, options = _split(field)
    try:
        value(type, raw, **options)
    except Unreadable as error:
        return str(error)
    return ""


def _walk(node: Any, path: str) -> Any:
    if not path:
        return node
    if isinstance(node, Mapping) and path in node:  # "Vl. Total" é o nome de uma coluna, não um caminho
        return node[path]
    step = _STEP.match(path)
    if not step:
        return _ABSENT
    index, name, rest = step[1], step[2], path[step.end():]
    if index == "":
        many = node if isinstance(node, (list, tuple)) else [] if node is None else [node]  # muita API manda solto quando há um só
        found = [one for one in (_walk(one, rest) for one in many) if one is not _ABSENT]
        return [deep for one in found for deep in one] if "[]" in rest else found
    if isinstance(node, Mapping):
        return _walk(node[name], rest) if name in node else _ABSENT
    at = index or name  # "lines.0" e "lines[0]" são a mesma coisa
    if isinstance(node, (list, tuple)) and re.fullmatch("-?[0-9]{1,9}", at) and -len(node) <= int(at) < len(node):
        return _walk(node[int(at)], rest)
    return _ABSENT


def latest(rows: Iterable[Mapping[str, Any]], key: str | Sequence[str], by: str) -> list[Mapping[str, Any]]:
    """Uma linha por chave: a mais nova pela coluna `by`. No empate vale a que veio depois; sem valor em `by` é a mais velha de todas.

    Linha com a chave vazia fica: não se sabe de quem ela é repetida. A ordem é a da primeira vez que cada chave apareceu.
    """
    names = [key] if isinstance(key, str) else list(key)
    kept: dict[Any, Mapping[str, Any]] = {}
    for position, row in enumerate(rows):
        mark = tuple(row.get(name) for name in names)
        if None in mark:
            mark = (_ABSENT, position)
        old, new = kept.get(mark, {}).get(by), row.get(by)
        if old is None or new is not None and new >= old:
            kept[mark] = row
    return list(kept.values())


# Tela ----------------------------------------------------------------------------------------------------------------------------
_PREFIXES = {"BRL": "R$ ", "USD": "US$ ", "EUR": "€ ", "GBP": "£ "}


def show(cleaned: Any, kind: str | None = None, *, currency: str | None = None, zone: str | None = None) -> str:
    """Um valor já limpo como a tela mostra, em inglês dos EUA: "R$ 1,249.90", "48,214", "12.5%", "2026-12-23 12:04".

    `kind`: "money", "number", "percent", "date", "time" ou nada. `currency` põe a moeda na frente; `zone` é o lugar de quem lê (ou UTC).
    Aceita também o texto em que o valor viaja no JSON. Valor que não combina com `kind` aparece como está, sem erro.
    """
    if cleaned is None:
        return ""
    if isinstance(cleaned, bool):
        return "yes" if cleaned else "no"
    if kind in ("money", "number", "integer", "percent"):
        found = values.rich(values.plain(cleaned), "decimal")
        if isinstance(found, Decimal) and found.is_finite() and abs(found.adjusted()) < MAX_DIGITS:
            code = str(currency).upper() if currency and kind == "money" else ""
            before = ("-" if found < 0 else "") + (_PREFIXES.get(code, f"{code} ") if code else "")
            return before + format(_places(abs(found), 2 if kind == "money" else 0), ",f") + ("%" if kind == "percent" else "")
    if kind in ("date", "time") and isinstance(cleaned, str):
        cleaned = values.rich(cleaned, "time" if len(cleaned) > 10 else "date")
    if isinstance(cleaned, dt.datetime):
        moment = cleaned if cleaned.tzinfo else cleaned.replace(tzinfo=dt.timezone.utc)
        with contextlib.suppress(OverflowError):  # 31/12/9999 23:59 não cabe num fuso mais adiantado
            moment = moment.astimezone(_zone(zone) if zone else dt.timezone.utc)
        return moment.isoformat(" ", "minutes")[:10 if kind == "date" else 16]
    plain = values.plain(cleaned)
    return plain if isinstance(plain, str) else jsonlib.dumps(plain, ensure_ascii=False)


# Países e moedas -----------------------------------------------------------------------------------------------------------------
# ISO de 2 e de 3 letras, código de telefone, prefixo nacional, tamanho do número, moeda e nomes.
_TABLE = """
AD AND 376 - 6-9 EUR Andorra;
AE ARE 971 0 8-9 AED United Arab Emirates|UAE|Emirados Árabes Unidos|EAU|Emirados Árabes|Emiratos Árabes Unidos|Emiratos Árabes;
AF AFG 93 0 9 AFN Afghanistan|Afeganistão|Afganistán;AG ATG 1 1 10 XCD Antigua and Barbuda;AI AIA 1 1 10 XCD Anguilla|Anguila;
AL ALB 355 0 7-9 ALL Albania;AM ARM 374 0 8 AMD Armenia;AO AGO 244 - 9 AOA Angola;AQ ATA 672 - 6 - Antarctica|Antártida;
AR ARG 54 0 10-11 ARS Argentina;AS ASM 1 1 10 USD American Samoa|Samoa Americana;AT AUT 43 0 4-13 EUR Austria|Österreich;
AU AUS 61 0 9 AUD Australia;AW ABW 297 - 7 AWG Aruba;AX ALA 358 0 5-12 EUR Åland Islands|Alanda;
AZ AZE 994 0 9 AZN Azerbaijan|Azerbaijão|Azerbaiyán;BA BIH 387 0 8-9 BAM Bosnia and Herzegovina|Bosnia;BB BRB 1 1 10 BBD Barbados;
BD BGD 880 0 8-10 BDT Bangladesh|Bangladeche|Bangladés;BE BEL 32 0 8-9 EUR Belgium|Bélgica;BF BFA 226 - 8 XOF Burkina Faso|Burquina Faso;
BG BGR 359 0 7-9 EUR Bulgaria;BH BHR 973 - 8 BHD Bahrain|Barein|Barém;BI BDI 257 - 8 BIF Burundi;BJ BEN 229 - 8-10 XOF Benin|Benim;
BL BLM 590 0 9 EUR St. Barthélemy|São Bartolomeu|San Bartolomé;BM BMU 1 1 10 BMD Bermuda|Bermudas;
BN BRN 673 - 7 BND Brunei|Brunei Darussalam;BO BOL 591 0 8 BOB Bolivia|Bolivia (Plurinational State of);
BQ BES 599 - 7-8 USD Caribbean Netherlands|Países Baixos Caribenhos|Bonaire, Sint Eustatius and Saba|Bonaire, Saint Eustatius and Saba|
Caribe neerlandés;BR BRA 55 0 10-11 BRL Brazil|Brasil|República Federativa do Brasil;BS BHS 1 1 10 BSD Bahamas|Baamas;
BT BTN 975 - 7-8 BTN Bhutan|Butão|Bután;BV BVT 47 - 8 NOK Bouvet Island;BW BWA 267 - 7-8 BWP Botswana|Botsuana;
BY BLR 375 80? 9 BYN Belarus|Bielorrússia|Byelorussia|Bielorrusia;BZ BLZ 501 - 7 BZD Belize|Belice;CA CAN 1 1 10 CAD Canada;
CC CCK 61 0 9 AUD Cocos Islands|Cocos (Keeling) Islands;
CD COD 243 0 9 CDF DR Congo|Democratic Republic of the Congo|República Democrática do Congo|DRC|Congo, Dem. Rep.|Congo (DRC)|
Congo-Kinshasa;CF CAF 236 - 8 XAF Central African Republic|República Centro-Africana|República Centroafricana;
CG COG 242 - 9 XAF Congo|Republic of the Congo|República do Congo|Congo-Brazzaville;CH CHE 41 0 9 CHF Switzerland|Suíça|Schweiz|Suiza;
CI CIV 225 - 10 XOF Ivory Coast|Côte d'Ivoire|Costa do Marfim|Côte d'Ivoire (Costa do Marfim)|Costa de Marfil;
CK COK 682 - 5 NZD Cook Islands;CL CHL 56 - 9 CLP Chile;CM CMR 237 - 8-9 XAF Cameroon|Camarões|Camerún;
CN CHN 86 0 10-11 CNY China|People's Republic of China|Mainland China|PRC;CO COL 57 - 10 COP Colombia;CR CRI 506 - 8 CRC Costa Rica;
CU CUB 53 0 8 CUP Cuba;CV CPV 238 - 7 CVE Cape Verde|Cabo Verde;CW CUW 599 - 7-8 XCG Curaçao|Curaçau|Curazao;
CX CXR 61 0 9 AUD Christmas Island|Ilha do Natal|Isla de Navidad;CY CYP 357 - 8 EUR Cyprus|Chipre;
CZ CZE 420 - 9 CZK Czechia|Czech Republic|Tchéquia|República Tcheca|Chéquia|República Checa;
DE DEU 49 0 6-13 EUR Germany|Alemanha|Deutschland|Federal Republic of Germany|Alemania;DJ DJI 253 - 8 DJF Djibouti|Djibuti|Jibuti|Yibuti;
DK DNK 45 - 8 DKK Denmark|Dinamarca;DM DMA 1 1 10 XCD Dominica;DO DOM 1 1 10 DOP Dominican Republic|República Dominicana;
DZ DZA 213 0 8-9 DZD Algeria|Argélia;EC ECU 593 0 8-9 USD Ecuador|Equador;EE EST 372 - 7-8 EUR Estonia;
EG EGY 20 0 8-10 EGP Egypt|Egito|Egipto;EH ESH 212 0 9 MAD Western Sahara|Saara Ocidental|Sara Ocidental|Sáhara Occidental;
ER ERI 291 0 7 ERN Eritrea|Eritreia;ES ESP 34 - 9 EUR Spain|Espanha|España;ET ETH 251 0 9 ETB Ethiopia|Etiópia;
FI FIN 358 0 5-12 EUR Finland|Finlândia;FJ FJI 679 - 7 FJD Fiji|Fiyi;
FK FLK 500 - 5 FKP Falkland Islands|Ilhas Malvinas|Falkland Islands (Malvinas);
FM FSM 691 - 7 USD Micronesia|Micronesia (Federated States of);FO FRO 298 - 6 DKK Faroe Islands|Faeroe Islands|Islas Feroe;
FR FRA 33 0 9 EUR France|França|Francia;GA GAB 241 - 7-8 XAF Gabon|Gabão;
GB GBR 44 0 9-10 GBP United Kingdom|UK|Great Britain|England|Scotland|Wales|Northern Ireland|Reino Unido|Inglaterra|
United Kingdom of Great Britain and Northern Ireland|United Kingdom (UK);GD GRD 1 1 10 XCD Grenada|Granada;GE GEO 995 0 9 GEL Georgia;
GF GUF 594 0 9 EUR French Guiana|Guiana Francesa|Guayana Francesa;GG GGY 44 0 9-10 GBP Guernsey|Guernesey;GH GHA 233 0 9 GHS Ghana|Gana;
GI GIB 350 - 8 GIP Gibraltar;GL GRL 299 - 6 DKK Greenland|Groenlândia|Gronelândia;GM GMB 220 - 7 GMD Gambia;
GN GIN 224 - 8-9 GNF Guinea|Guiné;GP GLP 590 0 9 EUR Guadeloupe|Guadalupe;
GQ GNQ 240 - 9 XAF Equatorial Guinea|Guiné Equatorial|Guinea Ecuatorial;GR GRC 30 - 10 EUR Greece|Grécia;
GS SGS 500 - 5 GBP South Georgia|South Georgia and the South Sandwich Islands|Ilhas Geórgia do Sul e Sandwich do Sul|
Islas Georgia del Sur y Sandwich del Sur;GT GTM 502 - 8 GTQ Guatemala;GU GUM 1 1 10 USD Guam|Guame;
GW GNB 245 - 7-9 XOF Guinea-Bissau|Guiné-Bissau|Guinea-Bisáu;GY GUY 592 - 7 GYD Guyana|Guiana;
HK HKG 852 - 8 HKD Hong Kong|Hong Kong SAR|Hong Kong SAR China|Hong Kong, China|Hong Kong, RAE da China;
HM HMD 672 - 6 AUD Heard and McDonald Islands|Heard & Mc Donald Islands;HN HND 504 - 8 HNL Honduras;HR HRV 385 0 8-9 EUR Croatia|Croácia;
HT HTI 509 - 8 HTG Haiti;HU HUN 36 06 8-9 HUF Hungary|Hungria;ID IDN 62 0 8-12 IDR Indonesia;
IE IRL 353 0 7-9 EUR Ireland|Irlanda|Republic of Ireland;IL ISR 972 0 8-9 ILS Israel;IM IMN 44 0 10 GBP Isle of Man|Ilha de Man;
IN IND 91 0 10 INR India;IO IOT 246 - 7 USD British Indian Ocean Territory|Território Britânico do Oceano Índico;
IQ IRQ 964 0 8-10 IQD Iraq|Iraque|Irak;IR IRN 98 0 10 IRR Iran|Irã|Iran (Islamic Republic of)|Irão;IS ISL 354 - 7 ISK Iceland|Islândia;
IT ITA 39 - 6-11 EUR Italy|Itália;JE JEY 44 0 10 GBP Jersey;JM JAM 1 1 10 JMD Jamaica;
JO JOR 962 0 8-9 JOD Jordan|Jordânia|Hashemite Kingdom of Jordan;JP JPN 81 0 9-10 JPY Japan|Japão|Japón;
KE KEN 254 0 9 KES Kenya|Quênia|Kenia;KG KGZ 996 0 9 KGS Kyrgyzstan|Quirguistão|Kirguistán;KH KHM 855 0 8-9 KHR Cambodia|Camboja|Camboya;
KI KIR 686 - 5-8 AUD Kiribati|Quiribati;KM COM 269 - 7 KMF Comoros|Comores|Comoras;
KN KNA 1 1 10 XCD St. Kitts and Nevis|São Cristóvão e Névis|São Cristóvão e Neves|San Cristóbal y Nieves;
KP PRK 850 0 8-10 KPW North Korea|Coreia do Norte|Korea (Democratic People's Republic of)|DPRK|Corea del Norte;
KR KOR 82 0 8-10 KRW South Korea|Republic of Korea|Korea|Coreia do Sul|Corea del Sur;KW KWT 965 - 8 KWD Kuwait|Koweit;
KY CYM 1 1 10 KYD Cayman Islands|Ilhas Caimão|Islas Caimán;KZ KAZ 7 8 10 KZT Kazakhstan|Cazaquistão|Kazajistán;
LA LAO 856 0 8-10 LAK Laos|Lao People's Democratic Republic|Lao PDR;LB LBN 961 0 7-8 LBP Lebanon|Líbano;
LC LCA 1 1 10 XCD St. Lucia|Santa Lúcia;LI LIE 423 - 7 CHF Liechtenstein|Listenstaine;LK LKA 94 0 9 LKR Sri Lanka|Sri Lanca;
LR LBR 231 0 7-9 LRD Liberia;LS LSO 266 - 8 LSL Lesotho|Lesoto;LT LTU 370 [08] 8 EUR Lithuania|Lituânia|Republic of Lithuania;
LU LUX 352 - 4-11 EUR Luxembourg|Luxemburgo;LV LVA 371 - 8 EUR Latvia|Letônia;LY LBY 218 0 9 LYD Libya|Líbia|Libyan Arab Jamahiriya;
MA MAR 212 0 9 MAD Morocco|Marrocos|Marruecos;MC MCO 377 - 8-9 EUR Monaco;MD MDA 373 0 8 MDL Moldova|Moldávia|Moldova (Republic of);
ME MNE 382 0 8 EUR Montenegro;
MF MAF 590 0 9 EUR Saint Martin|Saint Martin (French part)|São Martinho|São Martinho (Saint-Martin)|San Martín;
MG MDG 261 0 9 MGA Madagascar;MH MHL 692 1 7 USD Marshall Islands;
MK MKD 389 0 8 MKD North Macedonia|Macedonia|Macedônia do Norte|Macedonia, the former Yugoslav Republic of|FYROM;ML MLI 223 - 8 XOF Mali;
MM MMR 95 0 7-10 MMK Myanmar|Burma|Mianmar|Myanmar (Burma)|Mianmar (Birmânia)|Myanmar (Birmania);MN MNG 976 - 8 MNT Mongolia;
MO MAC 853 - 8 MOP Macao|Macau|Macao SAR China|Macau SAR|Macao, China|Macau, RAE da China|RAE de Macao (China);
MP MNP 1 1 10 USD Northern Mariana Islands|Ilhas Marianas do Norte;MQ MTQ 596 0 9 EUR Martinique|Martinica;MR MRT 222 - 8 MRU Mauritania;
MS MSR 1 1 10 XCD Montserrat|Monserrate;MT MLT 356 - 8 EUR Malta;MU MUS 230 - 7-8 MUR Mauritius|Maurício|Maurícia;
MV MDV 960 - 7 MVR Maldives|Maldivas;MW MWI 265 0 7-9 MWK Malawi|Malaui;MX MEX 52 - 10 MXN Mexico;MY MYS 60 0 8-10 MYR Malaysia|Malásia;
MZ MOZ 258 - 8-9 MZN Mozambique|Moçambique;NA NAM 264 0 8-9 NAD Namibia;NC NCL 687 - 6 XPF New Caledonia|Nova Caledônia|Nueva Caledonia;
NE NER 227 - 8 XOF Niger;NF NFK 672 - 6 AUD Norfolk Island;NG NGA 234 0 8-10 NGN Nigeria;NI NIC 505 - 8 NIO Nicaragua;
NL NLD 31 0 9 EUR Netherlands|Holland|Países Baixos|Holanda|Netherlands, Kingdom of the|Países Bajos;NO NOR 47 - 8 NOK Norway|Noruega;
NP NPL 977 0 8-10 NPR Nepal;NR NRU 674 - 7 AUD Nauru;NU NIU 683 - 4-7 NZD Niue;
NZ NZL 64 0 8-10 NZD New Zealand|Nova Zelândia|Nueva Zelanda;OM OMN 968 - 8 OMR Oman|Omã;PA PAN 507 - 7-8 PAB Panama;
PE PER 51 0 8-9 PEN Peru;PF PYF 689 - 8 XPF French Polynesia|Polinésia Francesa;
PG PNG 675 - 7-8 PGK Papua New Guinea|Papua-Nova Guiné|Papúa Nueva Guinea;PH PHL 63 0 8-10 PHP Philippines|Filipinas;
PK PAK 92 0 9-10 PKR Pakistan|Paquistão;PL POL 48 - 9 PLN Poland|Polônia;
PM SPM 508 0 6-9 EUR St. Pierre and Miquelon|São Pedro e Miquelão|San Pedro y Miquelón;PN PCN 64 - 9 NZD Pitcairn Islands;
PR PRI 1 1 10 USD Puerto Rico|Porto Rico;
PS PSE 970 0 8-9 ILS Palestine|Palestina|Palestine, State of|Palestinian Territory, Occupied|Palestinian Territories|
Palestinian Territory|Territórios palestinos|Territórios palestinianos;PT PRT 351 - 9 EUR Portugal;PW PLW 680 - 7 USD Palau|Palaos;
PY PRY 595 0 7-9 PYG Paraguay|Paraguai;QA QAT 974 - 8 QAR Qatar|Catar;RE REU 262 0 9 EUR Réunion|Reunião;
RO ROU 40 0 9 RON Romania|Romênia|Rumanía;RS SRB 381 0 8-9 RSD Serbia|Sérvia;RU RUS 7 8 10 RUB Russia|Russian Federation|Rusia;
RW RWA 250 0 9 RWF Rwanda|Ruanda;SA SAU 966 0 9 SAR Saudi Arabia|Arábia Saudita;
SB SLB 677 - 5-7 SBD Solomon Islands|Ilhas Salomão|Islas Salomón;SC SYC 248 - 7 SCR Seychelles|Seicheles;SD SDN 249 0 9 SDG Sudan|Sudão;
SE SWE 46 0 7-10 SEK Sweden|Suécia;SG SGP 65 - 8 SGD Singapore|Singapura|Singapur;
SH SHN 290 - 4-5 SHP Saint Helena|Santa Helena|Saint Helena, Ascension and Tristan da Cunha|Santa Elena;
SI SVN 386 0 8 EUR Slovenia|Eslovênia;SJ SJM 47 - 8 NOK Svalbard|Svalbard and Jan Mayen;SK SVK 421 0 9 EUR Slovakia|Eslováquia;
SL SLE 232 0 8 SLE Sierra Leone|Serra Leoa|Sierra Leona;SM SMR 378 - 6-10 EUR San Marino|São Marinho;SN SEN 221 - 9 XOF Senegal;
SO SOM 252 0 7-9 SOS Somalia;SR SUR 597 - 6-7 SRD Suriname|Surinam;SS SSD 211 0 9 SSP South Sudan|Sudão do Sul|Sudán del Sur;
ST STP 239 - 7 STN São Tomé and Príncipe|Santo Tomé y Príncipe;SV SLV 503 - 8 USD El Salvador;
SX SXM 1 1 10 XCG Sint Maarten|Sint Maarten (Dutch part)|St. Maarten|São Martinho (Sint Maarten);
SY SYR 963 0 8-9 SYP Syria|Síria|Syrian Arab Republic;
SZ SWZ 268 - 8 SZL Eswatini|Swaziland|Suazilândia|Eswatini (Swaziland)|Essuatíni|Esuatini;
TC TCA 1 1 10 USD Turks and Caicos Islands|Ilhas Turcas e Caicos;TD TCD 235 - 8 XAF Chad|Chade;
TF ATF 262 0 9 EUR French Southern Territories|French Southern and Antarctic Lands|Territórios Franceses do Sul|
Territórios Austrais Franceses|Territorios Australes Franceses;TG TGO 228 - 8 XOF Togo;TH THA 66 0 8-9 THB Thailand|Tailândia;
TJ TJK 992 - 9 TJS Tajikistan|Tadjiquistão|Tajiquistão|Tayikistán;TK TKL 690 - 4-7 NZD Tokelau|Toquelau;
TL TLS 670 - 7-8 USD Timor-Leste|East Timor|Timor Oriental;TM TKM 993 8 8 TMT Turkmenistan|Turcomenistão|Turquemenistão;
TN TUN 216 - 8 TND Tunisia|Túnez;TO TON 676 - 5-7 TOP Tonga;TR TUR 90 0 10 TRY Turkey|Türkiye|Turquia;
TT TTO 1 1 10 TTD Trinidad and Tobago|Trindade e Tobago;TV TUV 688 - 5-7 AUD Tuvalu;
TW TWN 886 0 8-9 TWD Taiwan|Taiwan, Province of China|Republic of China|Taiwan, China|Chinese Taipei;
TZ TZA 255 0 9 TZS Tanzania|Tanzania, United Republic of;UA UKR 380 0 9 UAH Ukraine|Ucrânia;UG UGA 256 0 9 UGX Uganda;
UM UMI 1 1 10 USD U.S. Outlying Islands|United States Minor Outlying Islands|U.S. Minor Outlying Islands|Ilhas Menores Distantes dos EUA|
Ilhas Menores Afastadas dos EUA|Islas menores alejadas de EE. UU.|Islas Ultramarinas de EE.UU.;
US USA 1 1 10 USD United States|United States of America|America|Estados Unidos|EUA|EE.UU.|Estados Unidos da América|EE. UU.;
UY URY 598 0 8 UYU Uruguay|Uruguai;UZ UZB 998 - 9 UZS Uzbekistan|Uzbequistão|Usbequistão;
VA VAT 39 - 6-11 EUR Vatican City|Vatican|Vaticano|Holy See|Holy See (Vatican City State)|Vatican City State|Cidade do Vaticano|
Ciudad del Vaticano;VC VCT 1 1 10 XCD St. Vincent and Grenadines|São Vicente e Granadinas|San Vicente y las Granadinas;
VE VEN 58 0 10 VES Venezuela|Venezuela (Bolivarian Republic of);
VG VGB 1 1 10 USD British Virgin Islands|Ilhas Virgens Britânicas|Islas Vírgenes Británicas;
VI VIR 1 1 10 USD U.S. Virgin Islands|Ilhas Virgens Americanas|United States Virgin Islands|Ilhas Virgens dos EUA|
Islas Vírgenes de EE. UU.|Islas Vírgenes de EE.UU.;VN VNM 84 0 9-10 VND Vietnam|Vietnã|Viet Nam|Vietname;VU VUT 678 - 5-7 VUV Vanuatu;
WF WLF 681 - 6 XPF Wallis and Futuna;WS WSM 685 - 5-7 WST Samoa|Western Samoa;YE YEM 967 0 7-9 YER Yemen|Iêmen;
YT MYT 262 0 9 EUR Mayotte|Maiote;ZA ZAF 27 0 9 ZAR South Africa|África do Sul|Sudáfrica;ZM ZMB 260 0 9 ZMW Zambia;
ZW ZWE 263 0 8-10 ZWG Zimbabwe|Zimbábue;XK XKX 383 0 8-9 EUR Kosovo;
"""
_LIST = [_Country(*one.split(" ", 6)) for one in _TABLE.replace("\n", "").split(";") if one]
_COUNTRIES = {name: one for one in _LIST for name in map(_words, one.names.split("|"))}
_COUNTRIES |= {one.three.lower(): one for one in _LIST} | {one.code.lower(): one for one in _LIST}
_CALLING = {one.calling: one for one in reversed(_LIST)}  # em código dividido (+1, +44) qualquer um serve: regra e tamanho são os mesmos
_PAST = "ANG BGN BYR CUC EEK HRK LTL LVL MRO SLL STD VEF ZMK ZWL XDR"  # acabaram há pouco, e os dados antigos têm
_CURRENCIES = {one.currency for one in _LIST} - {"-"} | set(_PAST.split())
_SYMBOLS = {  # em maiúsculas, sem o ponto do fim
    "$": "USD CAD AUD NZD MXN ARS CLP COP UYU SGD HKD TWD DOP BRL CUP BBD BMD BND BSD BZD FJD GYD JMD KYD LRD NAD SBD SRD TTD XCD",
    "PESO": "MXN ARS CLP COP UYU DOP CUP PHP", "LIBRA": "GBP", "LIBRAS": "GBP", "POUND": "GBP", "POUNDS": "GBP", "YEN": "JPY",
    "IENE": "JPY", "IENES": "JPY", "YUAN": "CNY",
    "¥": "JPY CNY", "KR": "SEK NOK DKK ISK", "RS": "INR PKR LKR NPR MUR SCR", "C$": "CAD NIO",
    "R$": "BRL", "REAL": "BRL", "REAIS": "BRL", "US$": "USD", "U$": "USD", "U$S": "USD", "€": "EUR", "EURO": "EUR", "EUROS": "EUR",
    "£": "GBP", "CA$": "CAD", "A$": "AUD", "AU$": "AUD", "NZ$": "NZD", "HK$": "HKD", "S$": "SGD", "NT$": "TWD", "MX$": "MXN", "AR$": "ARS",
    "CLP$": "CLP", "COL$": "COP", "$U": "UYU", "RD$": "DOP", "S/": "PEN", "₲": "PYG", "GS": "PYG", "₡": "CRC", "KZ": "AOA", "MT": "MZN",
    "FR": "CHF", "SFR": "CHF", "ZŁ": "PLN", "KČ": "CZK", "FT": "HUF", "LEI": "RON", "₽": "RUB", "₴": "UAH", "₺": "TRY", "TL": "TRY",
    "₪": "ILS", "₹": "INR", "₩": "KRW", "元": "CNY", "RMB": "CNY", "円": "JPY", "฿": "THB", "₫": "VND", "₱": "PHP", "RP": "IDR",
    "RM": "MYR", "₦": "NGN", "GH₵": "GHS", "₵": "GHS", "KSH": "KES", "FCFA": "XAF XOF", "R": "ZAR", "BS": "BOB VES", "B/": "PAB",
    "JP¥": "JPY", "CN¥": "CNY", "₸": "KZT", "₾": "GEL", "₼": "AZN", "֏": "AMD", "৳": "BDT", "₮": "MNT", "₭": "LAK",
}
_SYMBOLS |= dict.fromkeys(("DOLLAR", "DOLLARS", "DÓLAR", "DÓLARES", "DOLAR", "DOLARES"), _SYMBOLS["$"]) | {"PESOS": _SYMBOLS["PESO"]}
