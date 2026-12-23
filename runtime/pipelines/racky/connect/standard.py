"""O padrão dos conectores, conferido por código. É o que decide se um conector escrito por um agente está pronto para ser usado.

`check(folder)` lê tudo SEM rodar o conector: o JSON, as funções que ele promete, os exemplos, os endereços, o logo e o que não pode estar
ali (segredo, dado de pessoa, outro programa). Devolve a lista de problemas com a dica; vazia = no padrão.
"""

from __future__ import annotations

import ast
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

from racky import clean, model
from racky.model import Connector, Invalid, Problem

LOGOS = Path(__file__).parent.parent.parent / "logos"
_BARRED = {"subprocess": "starts other programs", "socket": "talks to the network without the host list", "ctypes": "runs native code",
           "multiprocessing": "starts other programs", "urllib.request": "talks to the network without the host list",
           "http.client": "talks to the network without the host list", "shutil": "changes files", "pty": "starts other programs"}
_BARRED_CALLS = {"eval", "exec", "compile", "__import__", "open", "input", "breakpoint"}
_SECRETS = re.compile(r"(sk|rk)_live_\w{8,}|xox[abps]-\w{8,}|AKIA[0-9A-Z]{16}|gh[pousr]_\w{20,}|AIza[\w-]{30,}|shp(at|ss|ca)_\w{16,}|-----BEGIN [A-Z ]*PRIVATE KEY|ya29\.[\w-]{20,}")
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
_SAFE_MAIL = re.compile(r"(^|\.)(example\.(com|org|net)|example|test|invalid)$", re.IGNORECASE)
_HOLE = re.compile(r"\{([a-z_][a-z0-9_]*)(?::[a-z]+)?\}")
MAX_LOGO = 200 * 1024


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
    return [*_code(found, folder), *_samples(found, folder), *_words(found), *_logo(found, folder), *_leaks(folder)]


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
        tree = ast.parse(file.read_text("utf-8"))
    except (SyntaxError, ValueError) as error:
        return [Problem("connector.py", f"is not valid Python ({error}).")]
    has = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    problems = [Problem("connector.py", f'has no "{name}" function.', f"It is needed {why}.") for name, why in needs.items() if name not in has]
    hosts = list(connector.hosts)
    if (needs or "rows" in has) and not hosts and connector.app != "sqlite":
        problems.append(Problem("connector.json: hosts", "is missing.", "List every address this connector talks to."))
    for host in hosts:
        if re.fullmatch(r"\*\.[a-z]+|[\d.]+(:\d+)?|localhost(:\d+)?", host):
            problems.append(Problem("connector.json: hosts", f'"{host}" is too wide or is not a name on the internet.'))
    for node in ast.walk(tree):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
        for name in names:
            for barred, why in _BARRED.items():
                if name == barred or name.startswith(barred + "."):
                    problems.append(Problem(f"connector.py:{node.lineno}", f'"{name}" {why}.', "Use ctx.http, ctx.dial or ctx.scratch."))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _BARRED_CALLS:
            problems.append(Problem(f"connector.py:{node.lineno}", f'"{node.func.id}" is not allowed in a connector.'))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(("http://", "https://")):
            problems += _address(node.value, node.lineno, hosts)
    return problems


def _address(text: str, line: int, hosts: list[str]) -> list[Problem]:
    parts = urllib.parse.urlsplit(text)
    where = f"connector.py:{line}"
    if parts.scheme == "http":
        return [Problem(where, f'"{text[:80]}" is not encrypted.', "Use https.")]
    host = parts.netloc.lower()
    if not host or any(host == h or (h.startswith("*.") and host.endswith(h[1:])) for h in hosts):
        return []
    return [Problem(where, f'"{host}" is not in "hosts" of connector.json.')]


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


def _words(connector: Connector) -> list[Problem]:
    columns = {column for what in connector.gives.values() for column in what.get("fields") or {}}
    problems = []
    for event, text in connector.says.items():
        for name in _HOLE.findall(text):
            if columns and name not in columns:
                problems.append(Problem(f"connector.json: says.{event}", f'"{name}" is not a column.', f"Columns: {', '.join(sorted(columns))}."))
    if not connector.docs:
        problems.append(Problem("connector.json: docs", "is missing.", "The official pages this connector was written from."))
    return problems


def brands() -> dict[str, Any]:
    try:
        return json.loads((LOGOS / "brands.json").read_text("utf-8"))
    except FileNotFoundError:
        return {}


def _logo(connector: Connector, folder: Path) -> list[Problem]:
    known = brands()
    if connector.logo in known or (not known and connector.ours):
        return []
    file = folder / "logo.svg"
    if connector.logo != "logo.svg" or not file.is_file():
        return [Problem("connector.json: logo", f'"{connector.logo}" is not a logo Racky has.', 'Save the official one as logo.svg in this folder and write "logo": "logo.svg".')]
    return [Problem("logo.svg", why) for why in unsafe_svg(file.read_bytes())]


def unsafe_svg(data: bytes) -> list[str]:
    """Um SVG é um documento: pode ter script e puxar coisas da rede. O que não é desenho não entra."""
    if len(data) > MAX_LOGO:
        return ["is larger than 200 KB."]
    text = data.decode("utf-8", "replace")
    problems = []
    if not re.search(r"<svg[\s>]", text):
        problems.append("is not an SVG.")
    if re.search(r"<!(DOCTYPE|ENTITY)|<\?xml-stylesheet", text, re.IGNORECASE):
        problems.append("declares entities or a style sheet.")
    if re.search(r"<\s*(script|foreignObject|iframe|image|use[^>]+href\s*=\s*[\"'](?!#)|animate|set)\b", text, re.IGNORECASE):
        problems.append("has something that is not a drawing (script, image or animation).")
    if re.search(r"\bon\w+\s*=|javascript:|(href|src)\s*=\s*[\"'](?!#)|url\(\s*[\"']?(?!#)|@import", text, re.IGNORECASE):
        problems.append("points to something outside of the file.")
    return problems


def _leaks(folder: Path) -> list[Problem]:
    problems = []
    for file in sorted(folder.rglob("*")):
        if not file.is_file() or file.suffix not in (".json", ".py", ".md", ".sql", ".txt", ".csv"):
            continue
        name = file.relative_to(folder).as_posix()
        text = file.read_text("utf-8", "replace")
        if _SECRETS.search(text):
            problems.append(Problem(name, "has what looks like a real key.", "Keys live only in the vault. Take it out and cancel that key."))
        for domain in {m[1] for m in _EMAIL.finditer(text) if not _SAFE_MAIL.search(m[1])}:
            if name.startswith("samples/"):
                problems.append(Problem(name, f"has an e-mail address at {domain}.", "Use invented people at example.com."))
    return problems
