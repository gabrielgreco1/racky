"""A lista que a pessoa aprova: uma linha por coisa de verdade, em linguagem de gente, com os endereços do Azure que ela cobre.

Quem diz o que nasce ou muda é o próprio Azure (`what-if`). Aqui a resposta dele é conferida contra a nossa lista: se ele fosse criar algo
que não está nela, ou apagar qualquer coisa, o plano para ali.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from racky.model import Connector, Node, Pipeline
from racky.places import repair
from racky.places.azure import fix
from racky.places.azure.names import address
from racky.places.azure.ports import StorageQueue
from racky.places.base import Item
from racky.ports import PlaceError

# Os papéis que `infra/main.bicep` dá. Outro qualquer na resposta do Azure para o plano.
BLOB_OWNER, BLOB = "b7e6dc6d-f1e8-4753-8033-0f276bb0955b", "ba92f5b4-2d11-453d-a403-e96b0029c9fe"
QUEUE, TABLE = "974c5e8b-45b9-4653-ba55-5f855dd0fb88", "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"
SECRETS, METRICS = "b86a8fe4-44ce-4948-aee5-eccb2c155cd7", "3913510d-42f4-4e42-8a64-420c390055eb"
JOBS = "b9a307c4-5aa3-4b52-ba60-2b17c136cd7b"
# O que a identidade do pipeline recebe, e em quê.
GRANTS = (("storage", BLOB_OWNER), ("storage", QUEUE), ("storage", TABLE), ("vault", SECRETS), ("insights", METRICS), ("job", JOBS))
_GRANT = "/providers/microsoft.authorization/roleassignments/"


@dataclass(frozen=True, slots=True)
class Person:
    id: str     # no Entra
    kind: str   # User ou ServicePrincipal
    name: str   # como ela entra: ana@acme.com


@dataclass(frozen=True, slots=True)
class Part:
    item: Item
    ids: tuple[str, ...]                              # em minúscula; o primeiro é o principal
    grants: frozenset[tuple[str, str]] = frozenset()  # (onde, papel), quando a linha é de permissões

    def there(self, found: Collection[str]) -> bool:
        """`found` só diz as coisas inteiras do grupo: um contêiner, uma fila ou uma permissão está lá se está lá o dono."""
        return all("/".join(id.split("/")[:9]) in found for id in self.ids[:1])


def long_nodes(pipeline: Pipeline) -> list[Node]:
    return [node for node in pipeline.nodes if node.runs != "function"]


def receives(pipeline: Pipeline) -> bool:
    return any(node.webhook for node in pipeline.nodes)


def parts(pipeline: Pipeline, subscription: str, names: Mapping[str, str], person: Person, memory: int, instances: int) -> list[Part]:
    """`names` só traz os do conserto (`names.FIX`) quando ele está ligado."""
    at = {what: address(subscription, names, what) for what in names}
    heavy, fixes = long_nodes(pipeline), fix.JOBS.values() if "queues" in names else ()
    does = ["Reads and writes its own data and sign-ins", *(["starts the container job"] if heavy else []),
            *(["leaves orders for the two jobs of the fix, which it cannot start or change"] if fixes else [])]
    return [
        _part("azure", "Resource group", names["group"], "Holds everything below", at["group"]),
        _part("azure_functions", "Function App", names["app"], _does(pipeline), at["app"],
              *(f"{at['app']}/basicPublishingCredentialsPolicies/{one}" for one in ("scm", "ftp"))),
        _part("azure_functions", "Functions plan", names["plan"],
              f"Pay per use. At most {instances} machines of {memory:,} MB per function", at["plan"]),
        *([_part("azure_container_apps", "Container job", names["job"],
                 f"Runs {_steps(heavy)}, then stops. Starts from the public {_image(heavy)} image", at["job"]),
           _part("azure_container_apps", "Container environment", names["environment"],
                 "Where the job runs. Free while it is empty", at["environment"])] if heavy else ()),
        *(_fixing(pipeline.name, subscription, names, at) if fixes else ()),
        *_stored(names["storage"], at["storage"]),
        _part("azure_keyvault", "Key Vault", names["vault"], "Holds the sign-ins this pipeline uses", at["vault"]),
        _part("azure_logs", "Log store", names["logs"], "Errors, for 30 days. At most 1 GB a day", at["logs"]),
        _part("azure_monitor", "Monitoring", names["insights"],
              "Sends errors to the log store. Azure may add its own free alert to it", at["insights"]),
        _part("azure_identity", "Identity", names["identity"], "How the pipeline proves who it is, without a password", at["identity"]),
        _part("azure_identity", "Permissions", "This pipeline", ", and ".join(does), at["identity"],
              grants=[*((at[what], role) for what, role in GRANTS if what != "job" or heavy),
                      *((fix.queue(subscription, names, job), fix.ASKS) for job in fixes)]),
        _part("azure_identity", "Permissions", person.name,
              "Lets you see and change the data and sign-ins of this pipeline", at["storage"],
              grants=[(at["storage"], BLOB), (at["storage"], QUEUE), (at["storage"], TABLE), (at["vault"], SECRETS)]),
    ]


def _fixing(pipeline: str, subscription: str, names: Mapping[str, str], at: Mapping[str, str]) -> list[Part]:
    """O conserto com o Mac fechado. A linha de cada identidade leva as permissões dela nos arquivos e na fila, com o endereço exato."""
    id, title = fix.role(subscription, pipeline)
    order = f"An order for the job of the same name waits here. Azure looks every {fix.POLL} seconds"
    return [
        _part("azure_container_apps", "Container job", names["think"], "Asks Claude for the fix when something breaks, then turns off",
              at["think"]),
        _part("azure_container_apps", "Container job", names["judge"], "Tries the fix on data you already have, with no sign-in, "
              "then turns off. Azure does not close the internet for it", at["judge"]),
        _part("azure_container_apps", "Container environment", names["fix"], "Where these two jobs run. Free while it is empty", at["fix"]),
        _part("azure_storage", "Storage account", names["queues"],
              f"Only the two queues of the fix. An order that does not start in {repair.WAITS // 60} minutes is erased", at["queues"],
              f"{at['queues']}/queueServices/default"),
        *(_part("azure_queue", "Queue", job, order, fix.queue(subscription, names, job)) for job in fix.JOBS.values()),
        _part("azure_identity", "Identity", names["think_identity"], f"Calls Claude. {repair.ADDS}, and takes orders from its own queue",
              at["think_identity"], *fix.of_job(subscription, pipeline, names, "think")),
        _part("azure_identity", "Identity", names["judge_identity"],
              "Reads and writes only the files of a fix, and takes orders from its own queue", at["judge_identity"],
              *fix.of_job(subscription, pipeline, names, "judge")),
        # O Azure pode citar o papel pela assinatura ou pelo grupo do pedido.
        _part("azure_identity", "Role", title, "Lets who has it read files and add new ones, and nothing else",
              fix.role_at(subscription, pipeline), f"{at['group']}/providers/Microsoft.Authorization/roleDefinitions/{id}"),
    ]


def _stored(name: str, at: str) -> list[Part]:
    blobs, queues, tables = (f"{at}/{kind}/default" for kind in ("blobServices", "queueServices", "tableServices"))
    return [
        _part("azure_storage", "Storage account", name, "Files, queue and state of this pipeline. None of it is public",
              at, blobs, queues, tables, f"{at}/managementPolicies/default", keeps=True),
        _part("azure_storage", "Blob container", "files", "What arrived and the rows of each run, for 90 days",
              f"{blobs}/containers/files", keeps=True),
        _part("azure_storage", "Blob container", "deploy", "The published code", f"{blobs}/containers/deploy"),
        _part("azure_queue", "Queue", "work", "Each event waits here until it is done", f"{queues}/queues/work", keeps=True),
        _part("azure_queue", "Queue", "work-poison", f"What was not done in {StorageQueue.LIVES} tries, so you can send it again",
              f"{queues}/queues/work-poison", keeps=True),
        _part("azure_table", "Table", "state", "The rows and events already seen", f"{tables}/tables/state", keeps=True),
    ]


def compare(said: Mapping[str, Any], parts: Sequence[Part], person: Person, there: Collection[str]) -> list[Item]:
    """`said` é a resposta do `what-if`, e `there` o que já existe no grupo. Devolve as linhas com o que muda em cada uma.

    O que falta no grupo e o Azure não citou também nasce: às vezes ele responde sem abrir o molde inteiro.
    """
    found: dict[int, list[tuple[str, str]]] = {}
    for one in [*(said.get("changes") or ()), *(said.get("potentialChanges") or ())]:
        change, where = _change(one), one["resourceId"].lower()
        if change == "keep" or "/providers/microsoft.resources/deployments/" in where:
            continue
        place = _whose(one, where, parts, person)
        if change == "delete" or place is None:
            what = one["resourceId"].partition("/providers/")[2] or one["resourceId"]
            raise PlaceError(f"Azure would also {change} {what}, which is not in this plan. Nothing was changed.")
        found.setdefault(place, []).append((change, where))
    return [dataclasses.replace(part.item, change=_sum(part, found.get(place, ()), there)) for place, part in enumerate(parts)]


def _whose(one: Mapping[str, Any], where: str, parts: Sequence[Part], person: Person) -> int | None:
    """A linha de que este recurso faz parte. Uma permissão é da linha de quem a recebe, e só se o papel é um dos que ela diz."""
    exact = next((place for place, part in enumerate(parts) if not part.grants and where in part.ids), None)
    if exact is not None or _GRANT not in where:
        return exact
    given = (one.get("after") or {}).get("properties") or {}
    grant = where.partition(_GRANT)[0], str(given.get("roleDefinitionId", "")).rpartition("/")[2].lower()
    whose = person.name if given.get("principalId") == person.id else "This pipeline"
    return next((place for place, part in enumerate(parts) if grant in part.grants and part.item.name == whose), None)


def _change(one: Mapping[str, Any]) -> str:
    if one["changeType"] == "Modify":
        return "update" if _real(one.get("delta") or ()) else "keep"
    return {"Create": "create", "Delete": "delete", "Deploy": "update"}.get(one["changeType"], "keep")


def _real(delta: Iterable[Mapping[str, Any]]) -> bool:
    """O `what-if` conta como apagado todo valor padrão que o molde não repete, e como mudado o que ele só sabe na hora de criar."""
    for one in delta:
        after = one.get("after")
        if one.get("children"):
            if _real(one["children"]):
                return True
        elif one["propertyChangeType"] not in ("NoEffect", "Delete") and not (isinstance(after, str) and after.startswith("[")):
            return True
    return False


def _sum(part: Part, changes: Sequence[tuple[str, str]], there: Collection[str]) -> str:
    """Nasce quem ainda não tem o principal, ou nenhuma das permissões; um pedaço novo em algo que já existe é uma mudança."""
    new = {where for change, where in changes if change == "create"}
    if not part.there(there) or (len(new) == len(part.grants) if part.grants else part.ids[0] in new):
        return "create"
    return "update" if changes else "keep"


def _part(logo: str, service: str, name: str, detail: str, *ids: str, grants: Iterable[tuple[str, str]] = (), keeps: bool = False) -> Part:
    return Part(Item(logo, service, name, detail, keeps=keeps), tuple(id.lower() for id in ids),
                frozenset((where.lower(), role) for where, role in grants))


def connections(pipeline: Pipeline) -> dict[str, list[Connector]]:
    """Cada credencial que o pipeline usa, e os apps que a recebem."""
    found: dict[str, list[Connector]] = {}
    for node in sorted(pipeline.nodes, key=lambda node: node.id):
        if node.connection and node.connector:
            apps = found.setdefault(node.connection, [])
            apps += [app for app in [pipeline.connectors[node.connector]] if app not in apps]
    return dict(sorted(found.items()))


def sign_ins(pipeline: Pipeline, copied: Collection[str]) -> list[Item]:
    """Uma linha por conexão que vai para o cofre deste pipeline, com todo endereço para onde ela pode ir."""
    found = []
    for name, apps in connections(pipeline).items():
        goes = sorted({_goes(host) for app in apps for host in app.hosts})
        text = f"goes only to {_and(goes)}" if goes else "only checks what arrives and goes nowhere"
        found.append(Item(apps[0].logo, "Sign-in", name, f"Your {_and([app.title for app in apps])} sign-in, {text}",
                          change="keep" if name in copied else "create"))
    return found


def doors(pipeline: Pipeline, opened: Collection[str]) -> list[Item]:
    """Uma linha por endereço aberto para a internet."""
    return [Item(app.logo, "Web address", f"/in/{node.id}", f"Open to the internet, for what {app.title} sends. Its key is in the address",
                 change="keep" if node.id in opened else "create", public=True)
            for node in pipeline.nodes if node.webhook for app in [pipeline.connectors[node.connector or ""]]]


def _goes(host: str) -> str:
    """O plano não recebe as conexões: do endereço que muda com a conta (`{shop}.myshopify.com`) ele só sabe o pedaço fixo."""
    fixed = re.sub(r"\{\w+\}\.?", "", host)
    return host if fixed == host else f"your {fixed} address" if fixed else "the address you typed when you signed in"


def _does(pipeline: Pipeline) -> str:
    if pipeline.mode == "live":
        start = "Receives the events and works on them" if receives(pipeline) else "Asks the apps for new data and works on it"
        return f"{start}. Wakes up every minute"
    when = pipeline.schedule.words() if pipeline.schedule else "When an event arrives" if receives(pipeline) else "At the times of each source"
    return f"Runs the steps. {when}. Checked every minute"


def _image(heavy: Sequence[Node]) -> str:
    return "Playwright" if any(node.runs == "browser" for node in heavy) else "Python"


def _steps(nodes: Sequence[Node]) -> str:
    return f"{len(nodes)} steps" if len(nodes) > 4 else _and([node.title for node in nodes])


def _and(words: Sequence[str]) -> str:
    return " and ".join(filter(None, (", ".join(words[:-1]), words[-1])))
