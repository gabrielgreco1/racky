"""O nome de cada recurso de um pipeline no Google Cloud. A mesma entrada dá sempre os mesmos nomes: é assim que repetir não cria de novo.

O resultado de `names` vai inteiro para `Deployment.names` e, em `RACKY_NAMES`, para os contêineres. O que muda de pipeline para pipeline
tem a chave com dois-pontos: `secret:<conexão>` e `job:<nó>`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping

from racky.model import Pipeline
from racky.places import repair


DATABASE = "(default)"  # o único banco do Firestore com cota grátis: todos os pipelines do projeto moram nele, cada um sob `racky/<pipeline>/`
# O papel que só chama um modelo: os prontos do Google também criam e apagam coisas. É um só no projeto, para todos os pipelines, porque o
# nome de um papel apagado fica preso por semanas. Sozinho ele não dá nada a ninguém.
CALLER = "rackyCallsClaude"


def names(pipeline: Pipeline, project: str, number: str, region: str) -> dict[str, str]:
    """`number` é o número do projeto: entra no nome do bucket, que é único no mundo inteiro."""
    found = common(pipeline.name, project, number, region)
    base = found["base"]
    if any(node.webhook for node in pipeline.nodes):
        receiver = short(f"{base}-in", 49)
        found |= {"receiver": receiver, "address": _address(receiver, number, region), "receive_account": short(f"{base}-in", 30)}
    if any(node.runs == "browser" for node in pipeline.nodes):
        found["repository"] = base
    kept = [node.connection for node in pipeline.nodes if node.connection] + [webhook(node.id) for node in pipeline.nodes if node.webhook]
    found |= {f"secret:{name}": secret(base, name) for name in kept}
    found |= {f"job:{node.id}": _job(base, node.id) for node in pipeline.nodes if node.runs != "function"}
    if repair.cap(pipeline):
        found |= {f"job:{role}": _job(base, role) for role in (repair.THINK, repair.JUDGE)}
        found |= {"think_account": short(f"{base}-think", 30), "judge_account": short(f"{base}-judge", 30), "caller": CALLER}
    return found


def common(name: str, project: str, number: str, region: str) -> dict[str, str]:
    """O que todo pipeline tem: dá para saber só pelo nome dele, sem a pasta."""
    base = f"racky-{name}"
    worker = short(f"{base}-work", 49)
    return {
        "project": project, "number": number, "region": region, "base": base,
        "bucket": bucket(number, name), "database": DATABASE,
        "topic": base, "dead": f"{base}_dead",  # a assinatura de cada tópico tem o mesmo nome dele
        "worker": worker, "inside": _address(worker, number, region),
        "clock": base,
        "work_account": short(f"{base}-work", 30), "call_account": short(f"{base}-call", 30),
    }


def webhook(source: str) -> str:
    """O nome que o motor (`engine/door.py`) dá à ficha do endereço de uma fonte: a chave do endereço e o segredo que o app deu."""
    return f"webhook-{source}"


def bucket(number: str, name: str) -> str:
    """O Cloud Storage recusa nome com "google" ou parecido, e um pipeline pode se chamar google-ads."""
    looks = re.search(r"g[o0]{2}g", name)
    return f"{number}-racky-{_digest(name) if looks else name}"


def secret(base: str, connection: str) -> str:
    """Com `_` no meio, que nome de pipeline não tem: o segredo `google-main` de `ads` não vira o `main` de `ads-google`."""
    clean = connection.replace(".", "_")  # o Secret Manager não aceita ponto
    return f"{base}_{clean}" if clean == connection else f"{base}_{clean}_{_digest(connection)}"


def _job(base: str, node: str) -> str:
    """O Cloud Run só aceita hífen, então quem separa `ads` + `eu-maps` de `ads-eu` + `maps`, e o `@think` de um nó `think`, é o resumo."""
    shown = f"{base}-{node.removeprefix('@')}"[:40].rstrip("-")
    return f"{shown}-{_digest(f'{base} {node}')}"


def account(names_: Mapping[str, str], which: str) -> str:
    """O endereço de uma conta de serviço do pipeline."""
    return f"{names_[which]}@{names_['project']}.iam.gserviceaccount.com"


def short(text: str, limit: int) -> str:
    """Cabe no limite sem virar o nome de outro: o que foi cortado vira resumo."""
    return text if len(text) <= limit else f"{text[:limit - 9].rstrip('-')}-{_digest(text)}"


def _address(service: str, number: str, region: str) -> str:
    """O Cloud Run dá este endereço a todo serviço de nome curto: dá para saber antes de criar, e ele volta igual se o serviço for refeito."""
    return f"https://{service}-{number}.{region}.run.app"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]
