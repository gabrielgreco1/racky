"""O mapa de colunas proposto a partir das primeiras linhas cruas. Roda no Mac, enquanto o pipeline é montado, nunca numa corrida.

Nada é adivinhado: um tipo só entra quando TODOS os valores vistos cabem nele. O que tem duas leituras fica como texto, que nunca falha, e vira
uma frase em `unclear` com a opção que resolve. Quem monta o pipeline responde e troca o tipo.
"""

import re
import unicodedata
from decimal import Decimal

from racky import clean

ROWS = 500  # linhas olhadas
DEPTH = 3   # "customer.address.city"; o que está mais fundo fica numa coluna JSON
WIDTH = 30  # um objeto com mais nomes que isso é um mapa ({"2026-12-01": 3, ...}), não uma ficha
SURE = 20   # com menos linhas que isso, um número inteiro pode ser só o acaso de nenhum ter vindo quebrado

_OPTION = {"money": "decimal", "number": "decimal", "integer": "decimal", "percent": "decimal", "date": "day_first", "time": "day_first"}
_CHOICES = {"decimal": (",", "."), "day_first": (True, False)}
_DATE = r"^\d{4}-\d{1,2}-\d{1,2}(\D|$)|^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}(\D|$)|^(?=.*[^\W\d_]{3})\D*\d{1,2}\D+\d{4}(\D|$)"
_SIGN = r"[$€£¥₹]|^(USD|EUR|GBP|BRL|CAD|AUD)\b|\b(USD|EUR|GBP|BRL|CAD|AUD)$"
_YES_NO = r"^(yes|no|true|false|sim|n[aã]o)$"

# Palavras no nome da coluna que sugerem o tipo. Só sugerem: os valores ainda têm que caber.
_CODE = set("id uuid guid sku code codigo cod ean gtin isbn asin".split())
_ZIP = set("cep zip zipcode postal postcode".split())
_DOCUMENT = set("cpf cnpj document documento".split())
_PHONE = set("phone telephone tel telefone fone celular mobile whatsapp".split())
_COUNTRY = set("country pais".split())
_CURRENCY = set("currency moeda".split())
_WHEN = set("date data day dia at on em time hora when created updated timestamp birthday nascimento vencimento prazo".split())
_COUNT = set("qty quantity quantidade qtd qtde count number numero nights noites guests hospedes age idade year ano clicks impressions views".split())
_MONEY = set("price amount total subtotal valor preco cost custo revenue receita budget orcamento spend salary salario balance saldo fee "
             "paid refund discount desconto frete shipping tax".split())


def learn(samples):
    """`fields` no formato de `gives`, `key` com a coluna que diz de quem é a linha, e `unclear`, as frases do que falta alguém decidir.

    `samples` são linhas cruas com os tipos já de volta (`values.decode`).
    """
    rows = [row for row in samples if isinstance(row, dict)][:ROWS]
    cells = {}
    for path, found in _columns(rows).items():
        cells[_name(path, cells)] = path, found
    habits = _habits(cells)
    fields, unclear, empty = {}, [], []
    for column, (path, found) in cells.items():
        type, options, ask = _guess(column.split("_"), found, habits)
        if type:
            fields[column] = {"from": path, "type": type, **options}
        unclear += [f'"{path}" {ask}'] if ask else []
        empty += [path] if not found else []
    if empty:
        unclear.append(f"Empty in every row Racky saw, and kept as text: {', '.join(empty[:20])}.")
    key, ask = _key(fields, cells, len(rows))
    for column in key:
        fields[column]["needed"] = True
    return {"fields": fields, "key": key, "unclear": unclear + ([ask] if ask else [])}


def _columns(rows, before="", depth=DEPTH):
    """Caminho → valores, sem os vazios. Um objeto pequeno vira uma coluna por campo; lista e objeto grande ficam inteiros."""
    found = {}
    for name in dict.fromkeys(name for row in rows for name in row):
        if not name.strip() or name != name.strip() or "|" in name:  # não há caminho que chegue nele
            continue
        got = [row.get(name) for row in rows]
        full = [value for value in got if not _empty(value)]
        inside = {key for value in full if isinstance(value, dict) for key in value}
        if depth > 1 and 0 < len(inside) <= WIDTH and all(isinstance(value, dict) for value in full):
            found |= _columns([value if isinstance(value, dict) else {} for value in got], f"{before}{name}.", depth - 1)
        else:
            found[before + name] = full
    return found


def _empty(value):
    """`{}` e `[]` não contam como vazio: mostram que a coluna guarda um objeto."""
    return value is None or isinstance(value, str) and clean.text(value) is None


def _name(path, taken):
    """`customer.createdAt` → `customer_created_at`."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", path)
    plain = unicodedata.normalize("NFKD", words).encode("ascii", "ignore").decode().lower()
    name = re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:55].strip("_")
    if not name or name[0].isdigit():
        name = f"column_{name or len(taken) + 1}"
    return next(one for one in (name, *(f"{name}_{n}" for n in range(2, len(taken) + 3))) if one not in taken)


# O tipo --------------------------------------------------------------------------------------------------------------------------
def _guess(words, found, habits):
    """(tipo, opções, pergunta)."""
    for type in _candidates(set(words), words, found) if found else ():
        errors = _errors(type, found, {})
        choices = _fitting(type, found)
        if len(choices) == 1:  # a coluna mostra como escreve: fixar evita dúvida quando vier um "1.234"
            return type, {_OPTION[type]: choices[0]}, None
        if not errors:
            return type, {}, _cents(type, found)
        if len(choices) > 1 and _OPTION[type] in habits:  # "1.234" sozinho tem duas leituras, mas as outras colunas usam vírgula
            return type, {_OPTION[type]: habits[_OPTION[type]]}, None
        if all(isinstance(error, clean.Unclear) for error in errors):
            return "text", {}, f"looks like {type} and stays text for now. {errors[0]}"
        if len(errors) <= len(found) / 10:
            return "text", {}, f"looks like {type} and stays text for now: {len(errors)} of {len(found)} values do not fit. {errors[0]}"
    if _errors("text", found, {}):
        return None, {}, "is an object in some rows and a plain value in others. No column holds both, so it was left out."
    return "text", {}, None


def _candidates(has, words, found):
    """Os tipos a tentar, do mais exato ao mais solto. O nome da coluna ou a forma dos valores tem que sugerir cada um."""
    texts = [str(value).strip() for value in found]

    def most(pattern):
        return sum(bool(re.search(pattern, text, re.IGNORECASE)) for text in texts) >= len(texts) * 0.9
    numbers = all(isinstance(value, (int, float, Decimal)) for value in found)
    hints = [
        ("json", all(isinstance(value, (dict, list)) for value in found) or most(r"^[\[{].*[\]}]$")),
        ("boolean", all(isinstance(value, bool) for value in found) or words[0] in ("is", "has") or most(_YES_NO)),
        ("id", has & (_CODE | _ZIP)),
        ("email", most("@")),
        ("url", most(r"^(https?://|www\.)")),
        ("document", has & _DOCUMENT),
        ("phone", has & _PHONE),
        ("country", has & _COUNTRY),
        ("currency", has & _CURRENCY),
        ("percent", not numbers and most(r"%\s*$")),
        ("time", (has & _WHEN or most(_DATE)) and most(r":\d\d|^\d{10}(\d{3})?$")),
        ("date", has & _WHEN or most(_DATE)),
        ("money", has & _MONEY or most(_SIGN)),
        ("id", most(r"^0\d|^\d{16,}$")),  # "00123" não é uma conta
        ("integer", has & _COUNT or len(found) >= SURE),
        ("number", True),
    ]
    return [type for type, hint in hints if hint]


def _errors(type, found, options):
    errors = []
    for value in found:
        try:
            clean.value(type, value, **options)
        except clean.Unreadable as error:
            errors.append(error)
    return errors


def _fitting(type, found):
    """As escolhas da opção deste tipo em que todos os valores cabem."""
    option = _OPTION.get(type)
    return [choice for choice in _CHOICES.get(option, ()) if not _errors(type, found, {option: choice})]


def _habits(cells):
    """Como esta fonte escreve número e data, quando todas as colunas que mostram isso concordam."""
    seen = {"decimal": set(), "day_first": set()}
    for column, (_, found) in cells.items():
        for type in ("number", "money", "date") if found else ():
            choices = _fitting(type, found)
            if len(choices) == 1 and not (type == "date" and all(re.fullmatch(r"[\d.,-]+", str(value)) for value in found)):
                seen[_OPTION[type]].add(choices[0])
    return {option: choices.pop() for option, choices in seen.items() if len(choices) == 1}


def _cents(type, found):
    whole = type == "money" and all(isinstance(value, int) and abs(value) >= 100 for value in found)
    return 'has only whole numbers. If they are cents, add "unit": "cents".' if whole and any(value % 100 for value in found) else None


# A chave -------------------------------------------------------------------------------------------------------------------------
def _key(fields, cells, total):
    """([coluna], pergunta). Serve a que existe e é diferente em todas as linhas; o código de outro objeto (`customer.id`) não conta."""
    alone = []
    for column, field in fields.items():
        path, found = cells[column]
        options = {name: value for name, value in field.items() if name not in ("from", "type")}
        if len(found) == total and "." not in path and field["type"] in ("id", "email", "document", "phone", "url"):
            if len({clean.value(field["type"], value, **options) for value in found}) == total:
                alone.append(column)
    codes = [column for column in alone if fields[column]["type"] == "id" and _CODE & set(column.split("_"))]
    named = [column for column in alone if column in ("id", "uuid", "guid")] or codes or [
        column for type in ("email", "document", "phone", "url") for column in alone if fields[column]["type"] == type]
    if not named:
        return [], 'No column is different in every row, so a changed row cannot replace the old one. Choose one or more for "key".'
    if named == codes and len(codes) > 1:
        return named[:1], f'{", ".join(codes)} are all different in every row. Racky took the first as "key".'
    return named[:1], None
