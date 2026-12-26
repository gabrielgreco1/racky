"""O padrão dos conectores e dos passos, conferido por código. É o que decide se o que um agente escreveu está pronto para ser usado.

`check(folder)` olha um conector e `check_pipeline(folder)` olha um pipeline inteiro, SEM rodar nada: o JSON, as funções prometidas, os
exemplos, os endereços, o login, o logo e o que não pode estar ali (segredo, dado de pessoa, outro programa, letra invisível). Devolvem a
lista de problemas com a dica; vazia = no padrão. Um problema `note` não impede nada: é só para a pessoa e o agente saberem.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import re
import urllib.parse
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from racky import clean, model, values
from racky.connect.cookies import within
from racky.http import near
from racky.model import Connector, Invalid, Pipeline, Problem

LOGOS = Path(__file__).parent.parent.parent / "logos"
SETTINGS = ("text", "number", "choice", "list", "time", "switch", "object")  # `type` de um item de `settings`
_BARRED = {"subprocess": "starts other programs", "socket": "talks to the network without the host list", "ctypes": "runs native code",
           "multiprocessing": "starts other programs", "urllib.request": "talks to the network without the host list",
           "http.client": "talks to the network without the host list", "shutil": "changes files", "pty": "starts other programs"}
_BARRED_CALLS = {"eval", "exec", "compile", "__import__", "open", "input", "breakpoint"}
_BARRED_OS = re.compile(r"system|popen|exec\w*|spawn\w*|posix_spawn\w*|fork\w*|environ\w*|getenv\w*|kill\w*")
_UNSEEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")  # a pessoa aprova uma coisa e o Python lê outra
STEP = "A step only changes rows. A connector is what talks to an address."
CONNECTOR = "Use ctx.http, ctx.dial or ctx.scratch."
_SECRETS = re.compile(r"(sk|rk)_live_\w{8,}|xox[abps]-\w{8,}|AKIA[0-9A-Z]{16}|gh[pousr]_\w{20,}|AIza[\w-]{30,}|shp(at|ss|ca)_\w{16,}|-----BEGIN [A-Z ]*PRIVATE KEY|ya29\.[\w-]{20,}")
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
_SAFE_MAIL = re.compile(r"(^|\.)(example\.(com|org|net)|example|test|invalid)$", re.IGNORECASE)
_HOLE = re.compile(r"\{([a-z_][a-z0-9_]*)(?::[a-z]+)?\}")
_NOT_OURS = {"packages", "tests", "infra", "node_modules", "__pycache__"}  # nem vai no pacote, ou é código de outros
MAX_LOGO = 200 * 1024
_PNG = b"\x89PNG\r\n\x1a\n"


def sample_name(event: str) -> str:
    """`orders/create` → `orders-create.json`."""
    return re.sub(r"[^a-z0-9]+", "-", event.lower()).strip("-") + ".json"


def check(folder: Path) -> list[Problem]:
    file = folder / "connector.json"
    try:
        found = model.connector(json.loads(file.read_text("utf-8")), folder)
    except FileNotFoundError:
        return [Problem("connector.json", "does not exist.")]
    except (ValueError, UnicodeDecodeError) as error:
        return [Problem("connector.json", f"is not valid JSON ({error}).")]
    except Invalid as error:
        return [Problem(f"connector.json: {p.path}", p.message, p.hint) for p in error.problems]
    return [*_code(found, folder), *_sign_in(found), *_settings(found), *_samples(found, folder), *_calls(found, folder), *_words(found),
            *_logo(found, folder), *_leaks(folder)]


def check_pipeline(folder: Path) -> tuple[Pipeline, list[Problem]]:
    """O rascunho e tudo que falta ou está errado nele, em seus conectores e em seus passos."""
    pipeline, problems = model.draft(folder)
    for node in pipeline.nodes:
        connector = pipeline.connectors.get(node.connector or "")
        if connector and node.add:
            problems += [dataclasses.replace(one, node=node.id) for one in _added(node, connector)]
        if node.code and (file := model.inside(folder, node.code)):
            problems += [dataclasses.replace(one, node=node.id) for one in _step(node, file)]
    seen = {node.code for node in pipeline.nodes if node.code}
    problems += [one for name, file in _python(folder) if name not in seen and not any(name.startswith(f"connectors/{app}/") for app in pipeline.connectors)
                 for one in _helper(name, file, STEP)[1]]
    for app, connector in pipeline.connectors.items():
        if connector.folder and not connector.ours:
            mine = next((node.id for node in pipeline.nodes if node.connector == app), "")
            problems += [dataclasses.replace(one, path=f"connectors/{app}/{one.path}", node=mine) for one in check(connector.folder)]
    problems += [one for one in _leaks(folder) if not one.path.startswith("connectors/")]
    return pipeline, problems


def _step(node: model.Node, file: Path) -> list[Problem]:
    name, function = node.code or "", node.function or node.id.replace("-", "_")
    try:
        tree = _tree(file)
    except (SyntaxError, ValueError) as error:
        return [Problem(name, f"is not valid Python ({error}).")]
    found = _barred(tree, name, STEP)
    if function not in {one.name for one in tree.body if isinstance(one, ast.FunctionDef)}:
        found.append(Problem(name, f'has no "{function}" function.', 'Name it like the node, or say which in "function".', kind="build"))
    return found


def _tree(file: Path) -> ast.Module:
    if values.disguised(data := file.read_bytes()):
        raise ValueError("it is not written in UTF-8, so what it shows is not what would run")
    return ast.parse(data.decode())


def _python(folder: Path) -> list[tuple[str, Path]]:
    """Os arquivos Python que rodam: também o auxiliar que um passo ou um conector importa."""
    names = ((file.relative_to(folder), file) for file in sorted(folder.rglob("*.py")) if file.is_file())
    return [(name.as_posix(), file) for name, file in names if not any(part in _NOT_OURS or part.startswith(".") for part in name.parts)]


def _helper(name: str, file: Path, instead: str) -> tuple[ast.Module | None, list[Problem]]:
    try:
        tree = _tree(file)
    except (SyntaxError, ValueError) as error:
        return None, [Problem(name, f"is not valid Python ({error}).")]
    return tree, _barred(tree, name, instead)


def _added(node: model.Node, connector: Connector) -> list[Problem]:
    """Uma coluna de `add` tem de existir na linha crua do exemplo, senão ficaria vazia para sempre sem ninguém notar. A coluna que é
    da pessoa (a de um banco, ou a de um arquivo, dentro de `data`) não está no exemplo de um conector da biblioteca: essa não dá para conferir."""
    problems = []
    for table, fields in node.add.items():
        if connector.folder is None or table not in connector.gives:
            continue
        try:
            raws = json.loads((connector.folder / f"samples/{table}.json").read_text("utf-8"))
        except (OSError, ValueError):
            continue
        known = connector.gives[table].get("fields") or {}
        for column, how in fields.items():
            root, _, inside = str(how.get("from", column) if isinstance(how, dict) else "").partition(".")
            if connector.ours and (not known or inside and known.get(root, {}).get("type") == "json"):
                continue
            if isinstance(how, dict) and all(clean.item(raw, {column: how})[0].get(column) is None for raw in raws if isinstance(raw, dict)):
                problems.append(Problem(f"add.{table}.{column}", f'"{how.get("from", column)}" is in no example of {connector.title}.', f"Look in samples/{table}.json."))
    return problems


def _code(connector: Connector, folder: Path) -> list[Problem]:
    needs = {}
    if connector.asks is not None:
        needs["fetch"] = 'because of "asks"'
    if connector.writes is not None:
        needs |= dict.fromkeys(("prepare", "write", "read", "count"), 'because of "writes"')
    if (connector.receives or {}).get("register") == "api":
        needs |= dict.fromkeys(("register", "unregister"), 'because "register" is "api"')
    if connector.auth:
        needs["test"] = "so Racky can prove the sign-in works"
    file = folder / "connector.py"
    if not file.is_file():
        return [Problem("connector.py", "does not exist.", f"It needs: {', '.join(needs)}.")] if needs else []
    try:
        tree = _tree(file)
    except (SyntaxError, ValueError) as error:
        return [Problem("connector.py", f"is not valid Python ({error}).")]
    has = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    problems = [Problem("connector.py", f'has no "{name}" function.', f"It is needed {why}.") for name, why in needs.items() if name not in has]
    trees = {"connector.py": tree}
    if not connector.ours:
        problems += _barred(tree, "connector.py", CONNECTOR)
        for name, other in _python(folder):
            if name != "connector.py":
                found, wrong = _helper(name, other, CONNECTOR)
                problems += wrong
                trees |= {name: found} if found else {}
    hosts = list(connector.hosts)
    if (needs or "rows" in has) and not hosts and connector.app not in ("sqlite", "webhook"):  # um lê um arquivo daqui, o outro só escuta
        problems.append(Problem("connector.json: hosts", "is missing.", "List every address this connector talks to."))
    for host in hosts:
        if re.fullmatch(r"\*\.[a-z]+|[\d.]+(:\d+)?|localhost(:\d+)?", host):
            problems.append(Problem("connector.json: hosts", f'"{host}" is too wide or is not a name on the internet.'))
    for name, one in trees.items():
        for node in ast.walk(one):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(("http://", "https://")):
                problems += _address(node.value, f"{name}:{node.lineno}", hosts)
    return problems


def _barred(tree: ast.AST, file: str, instead: str) -> list[Problem]:
    """O que o código de um pipeline não usa. É uma ajuda para quem escreve; quem segura de verdade é a lista de endereços e o sandbox."""
    problems = []
    for node in ast.walk(tree):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom) and node.module:
            names = [f"{node.module}.{a.name}" for a in node.names]
        for name in names:
            for barred, why in _BARRED.items():
                if name == barred or name.startswith(barred + "."):
                    problems.append(Problem(f"{file}:{node.lineno}", f'"{name}" {why}.', instead))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _BARRED_CALLS:
            problems.append(Problem(f"{file}:{node.lineno}", f'"{node.func.id}" is not allowed here.', instead))
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os" and _BARRED_OS.fullmatch(node.attr):
            problems.append(Problem(f"{file}:{node.lineno}", f'"os.{node.attr}" is not allowed here.', instead))
    return problems


def _address(text: str, where: str, hosts: Iterable[str]) -> list[Problem]:
    parts = urllib.parse.urlsplit(text)
    if parts.scheme != "https" and not near(parts.netloc):
        return [Problem(where, f'"{text[:80]}" is not encrypted.', "Use https.")]
    host = parts.netloc.lower()
    if not host or any(host == h or (h.startswith("*.") and host.endswith(h[1:])) for h in hosts):
        return []
    return [Problem(where, f'"{host}" is not in "hosts" of connector.json.')]


# O login -------------------------------------------------------------------------------------------------------------------------
def _sign_in(connector: Connector) -> list[Problem]:
    """Uma das quatro formas que as telas sabem mostrar. Ver `docs/pipelines/spec/02-conectores.md`."""
    auth = connector.auth
    if not auth:
        return []
    where, problems = "connector.json: auth", []
    forms = [name for name in ("provider", "oauth", "session") if name in auth] or (["fields"] if "fields" in auth else [])
    if len(forms) != 1:
        return [Problem(where, "must be one of the four ways to sign in.", '"provider", "oauth", "fields" with "send", or "session".')]
    extra = set(auth) - {"provider": {"provider", "scopes", "send", "fields"}, "oauth": {"oauth"}, "session": {"session"}, "fields": {"fields", "send"}}[forms[0]] - {"optional"}
    problems += [Problem(f"{where}.{name}", f'does not go together with "{forms[0]}".') for name in sorted(extra)]
    match forms[0]:
        case "provider":
            if auth["provider"] not in providers() and auth["provider"] != "mcp":  # um servidor MCP diz sozinho como se entra nele
                problems.append(Problem(f"{where}.provider", f'"{auth["provider"]}" is not a sign-in Racky has.', f"It has: {', '.join(sorted(providers()))}. Or use \"oauth\"."))
            problems += _scopes(auth.get("scopes"), connector, f"{where}.scopes")
        case "oauth":
            way = auth["oauth"] if isinstance(auth["oauth"], dict) else {}
            for name in ("authorize", "token"):
                problems += _address(way[name], f"{where}.oauth.{name}", connector.hosts) if isinstance(way.get(name), str) else [
                    Problem(f"{where}.oauth.{name}", "is missing.", "An address of the app, with https.")]
            page = str(way.get("where", ""))
            if not page.startswith("https://") and not near(urllib.parse.urlsplit(page).netloc):
                problems.append(Problem(f"{where}.oauth.where", "is missing.", "The page where the person creates the app that gives the client id and the secret."))
            if not isinstance(way.get("rotates", False), bool):
                problems.append(Problem(f"{where}.oauth.rotates", "must be true or false.", "True when each renewal gives a new refresh token."))
            problems += _scopes(way.get("scopes"), connector, f"{where}.oauth.scopes")
            problems += [Problem(f"{where}.oauth.{name}", "is not a field Racky knows.") for name in way if name not in ("authorize", "token", "scopes", "rotates", "where")]
        case "session":
            start = auth["session"].get("start") if isinstance(auth["session"], dict) else None
            problems += _address(start, f"{where}.session.start", connector.hosts) if isinstance(start, str) else [
                Problem(f"{where}.session.start", "is missing.", "The page where the person signs in, with https.")]
    fields = auth.get("fields") if isinstance(auth.get("fields", []), list) else [None]
    for i, one in enumerate(fields or ()):
        if not isinstance(one, dict) or not one.get("name") or not one.get("title"):
            problems.append(Problem(f"{where}.fields[{i}]", 'needs a "name" and a "title".'))
        elif one.get("secret") and forms[0] == "fields" and not auth.get("optional") and not one.get("where") and not connector.ours:
            problems.append(Problem(f"{where}.fields[{i}].where", "is missing.", "The page where the person finds this key."))
    typed = {one["name"] for one in fields or () if isinstance(one, dict) and "name" in one}
    typed |= {one["name"] for one in connector.settings if one.get("on") == "connection" and "name" in one}
    if forms[0] != "provider":  # o provedor traz os campos dele
        for hole in {hole for host in connector.hosts for hole in _HOLE.findall(host)} - typed:
            problems.append(Problem("connector.json: hosts", f'"{{{hole}}}" would come from the pipeline, and the key would go wherever it says.',
                                    f'Ask for it in the connection: a field called "{hole}", or a setting with "on": "connection".'))
    return problems


def _scopes(scopes: Any, connector: Connector, where: str) -> list[Problem]:
    """Uma lista, ou uma por tabela, para pedir só o que o pipeline usa: {"orders": [...], "*": [...], "write": [...]}. `write` só um destino pede."""
    groups = scopes if isinstance(scopes, dict) else {"*": scopes or []}
    known = {"*", *connector.gives, *(["write"] if connector.writes else [])}
    problems = [Problem(f"{where}.{table}", "is not one of the tables.") for table in groups if table not in known]
    if not all(isinstance(group, list) and all(isinstance(one, str) for one in group) for group in groups.values()):
        problems.append(Problem(where, "must be a list of names."))
    return problems


def providers() -> Mapping[str, Any]:
    from racky.connect import oauth  # puxa a rede, e quem só confere um conector sem login não precisa dela
    return oauth.providers()


def _settings(connector: Connector) -> list[Problem]:
    problems = []
    for i, one in enumerate(connector.settings):
        where = f"connector.json: settings[{i}]"
        if not all(isinstance(one.get(name), str) and one[name] for name in ("name", "title")):
            problems.append(Problem(where, 'needs a "name" and a "title".'))
        if one.get("type", "text") not in SETTINGS:
            problems.append(Problem(f"{where}.type", "is not valid.", f"Use one of: {', '.join(SETTINGS)}."))
        if one.get("on", "read") not in ("connection", "read", "write"):
            problems.append(Problem(f"{where}.on", "is not valid.", "Use connection, read or write."))
        if (one.get("type") == "choice") != isinstance(one.get("options"), list):
            problems.append(Problem(f"{where}.options", 'goes together with "type": "choice".'))
        problems += [Problem(f"{where}.{name}", "is not a field Racky knows.") for name in one if name not in ("name", "title", "hint", "needed", "on", "type", "options", "example")]
    return problems


def _samples(connector: Connector, folder: Path) -> list[Problem]:
    problems: list[Problem] = []
    receives = connector.receives or {}
    for event in receives.get("events") or ():
        name = sample_name(event)
        table = next((t for t, what in connector.gives.items() if event in (what.get("events") or ())), None)
        problems += _sample(connector, folder, name, table, body=True)
    if connector.asks is not None:
        for table in connector.gives:
            problems += _sample(connector, folder, f"{table}.json", table, body=False)
    return problems


def _sample(connector: Connector, folder: Path, name: str, table: str | None, *, body: bool) -> list[Problem]:
    """Evento: `{"headers": {...}, "body": {...}}`. Pergunta: a lista de itens crus, como o app devolve."""
    path = f"samples/{name}"
    try:
        data = json.loads((folder / path).read_text("utf-8"))
    except FileNotFoundError:
        return [Problem(path, "does not exist.", "Save a real answer of the app here, with invented people.")]
    except ValueError as error:
        return [Problem(path, f"is not valid JSON ({error}).")]
    if body and (not isinstance(data, dict) or "body" not in data):
        return [Problem(path, 'must be {"headers": {...}, "body": ...}.')]
    if table is None:
        return []
    raws: Any = [data["body"]] if body else data
    if not isinstance(raws, list) or not raws or not all(isinstance(raw, dict) for raw in raws):
        return [Problem(path, "must be a list with at least one object.")]
    problems = []
    needed = set(connector.gives[table].get("key") or ())
    for i, raw in enumerate(raws[:20]):
        row, missing, _, unread = clean.item(raw, connector.gives[table].get("fields") or {})
        for column in [*missing, *(c for c in needed if row.get(c) is None and c not in missing)]:
            problems.append(Problem(f"{path}[{i}]", f'has no value for "{column}".', "Check its \"from\"."))
        for column, why in unread:
            problems.append(Problem(f"{path}[{i}]", f'"{column}" could not be read: {why}'))
    return problems


def _calls(connector: Connector, folder: Path) -> list[Problem]:
    """Os pedidos gravados com que `connector try` prova o `fetch` antes de qualquer login. Os do Racky têm os testes deles."""
    if connector.asks is None or connector.ours:
        return []
    path = "samples/calls.json"
    try:
        calls = json.loads((folder / path).read_text("utf-8"))
    except FileNotFoundError:
        return [Problem(path, "does not exist.", "The requests fetch makes, each with the answer the official documentation shows.")]
    except ValueError as error:
        return [Problem(path, f"is not valid JSON ({error}).")]
    if not isinstance(calls, list) or not calls:
        return [Problem(path, "must be a list with at least one request.")]
    problems = []
    for i, call in enumerate(calls):
        if not isinstance(call, dict) or not all(isinstance(call.get(name), kind) for name, kind in (("method", str), ("url", str), ("status", int))) or "body" not in call:
            problems.append(Problem(f"{path}[{i}]", 'must be {"method", "url", "status", "body"}, and "sent" to look at what goes in the request.'))
        elif not any("{" in host for host in connector.hosts):
            problems += _address(call["url"], f"{path}[{i}].url", connector.hosts)
    return problems


def _words(connector: Connector) -> list[Problem]:
    columns = {column for what in connector.gives.values() for column in what.get("fields") or {}}
    problems = []
    for event, text in connector.says.items():
        for name in _HOLE.findall(text):
            if columns and name not in columns:
                problems.append(Problem(f"connector.json: says.{event}", f'"{name}" is not a column.', f"Columns: {', '.join(sorted(columns))}."))
    if not connector.docs:
        problems.append(Problem("connector.json: docs", "is missing.", "The official pages this connector was written from."))
    elif connector.kind == "site" and not any("{" in host for host in connector.hosts) and not any(within(page, connector.hosts) for page in connector.docs):
        problems.append(Problem("connector.json: docs", "has no page of this site.", "Add the page that shows the data, with its whole address: when the site changes, a repair opens it."))
    if len(connector.title) > 10 and not connector.short:
        problems.append(Problem("connector.json: short", "is missing.", f'"{connector.title}" does not fit under its logo: write up to 10 letters, like "Calendar".'))
    if connector.built and not connector.ours:
        problems.append(Problem("connector.json: built", "is only for the connectors that come with Racky.", "Racky itself writes down when real data arrives."))
    return problems


def brands() -> dict[str, Any]:
    try:
        return json.loads((LOGOS / "brands.json").read_text("utf-8"))
    except FileNotFoundError:
        return {}


def _logo(connector: Connector, folder: Path) -> list[Problem]:
    """Um conector do pipeline não usa o logo de uma marca com que não fala, e um arquivo só vale se `racky pipeline logo` o buscou."""
    known, where, run = brands(), "connector.json: logo", f"Run: racky pipeline logo {connector.app} --from <its official page>."
    if not connector.logo:
        return [Problem(where, "is missing: the screen shows the first letters.", run, kind="note")]
    if connector.logo in known:
        entry = known[connector.logo]
        if connector.ours or entry.get("anywhere") or connector.hosts and all(_belongs(host, entry.get("hosts") or ()) for host in connector.hosts):
            return []
        return [Problem(where, f'is of {entry["title"]}, and this connector talks to {", ".join(connector.hosts) or "nobody"}.', run)]
    file = folder / connector.logo
    if connector.logo not in ("logo.svg", "logo.png") or not file.is_file():
        return [Problem(where, f'"{connector.logo}" is not a logo Racky has.', run)]
    data, about = file.read_bytes(), json.loads((folder / "connector.json").read_text("utf-8"))["logo"]
    if not isinstance(about, dict) or about.get("sha256") != hashlib.sha256(data).hexdigest():
        return [Problem(connector.logo, "was not brought by Racky. A logo is never drawn.", run)]
    if connector.logo == "logo.png":
        return [] if data.startswith(_PNG) and len(data) <= MAX_LOGO else [Problem(connector.logo, "is not a PNG of up to 200 KB.")]
    return [Problem(connector.logo, why) for why in unsafe_svg(data)]


def _belongs(host: str, domains: Iterable[str]) -> bool:
    name = host.partition(":")[0].removeprefix("*.")
    return any(name == domain or name.endswith(f".{domain}") for domain in domains)


def unsafe_svg(data: bytes) -> list[str]:
    """Um SVG é um documento: pode ter script, puxar coisas da rede e travar quem o abre com cópias de cópias. O que não é desenho não entra, nem o
    que o app e a página desenhariam diferente."""
    if len(data) > MAX_LOGO:
        return ["is larger than 200 KB."]
    text = data.decode("utf-8", "replace")
    problems = []
    if not re.search(r"<svg[\s>]", text):
        problems.append("is not an SVG.")
    if re.search(r"<!(DOCTYPE|ENTITY)|<\?xml-stylesheet", text, re.IGNORECASE):
        problems.append("declares entities or a style sheet.")
    if re.search(r"<\s*(script|foreignObject|iframe|image|use|animate\w*|set|style|mask|filter|pattern|text)\b", text, re.IGNORECASE):
        problems.append("has something that is not a plain drawing (script, style, image, copy, mask, filter, letters or animation).")
    if re.search(r"\bon\w+\s*=|javascript:|(href|src)\s*=\s*[\"'](?!#)|url\(\s*[\"']?(?![\"'#])|@import", text, re.IGNORECASE):
        problems.append("points to something outside of the file.")
    if re.search(r"\bclass\s*=|currentColor|rgba\(", text, re.IGNORECASE):
        problems.append("has colors that depend on the page (class, currentColor or rgba).")
    return problems


def _leaks(folder: Path) -> list[Problem]:
    problems = []
    for file in sorted(folder.rglob("*")):
        if not file.is_file() or file.suffix not in (".json", ".py", ".md", ".sql", ".txt", ".csv"):
            continue
        name = file.relative_to(folder).as_posix()
        text = file.read_text("utf-8", "replace")
        if file.suffix in (".json", ".py") and (hidden := _UNSEEN.search(text)):
            line = text.count("\n", 0, hidden.start()) + 1
            problems.append(Problem(f"{name}:{line}", f"has a character nobody can see (U+{ord(hidden[0]):04X}).", "Take it out: the person must see exactly what runs."))
        if _SECRETS.search(text):
            problems.append(Problem(name, "has what looks like a real key.", "Keys live only in the vault. Take it out and cancel that key."))
        for domain in {m[1] for m in _EMAIL.finditer(text) if not _SAFE_MAIL.search(m[1])}:
            if name.startswith("samples/"):
                problems.append(Problem(name, f"has an e-mail address at {domain}.", "Use invented people at example.com."))
    return problems
