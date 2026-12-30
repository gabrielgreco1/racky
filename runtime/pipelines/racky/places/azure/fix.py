"""O conserto com o Mac fechado, no Azure: dois jobs do Container Apps que só existem quando a pessoa põe um teto por dia. O que cada um
alcança, como entram no molde, nas linhas do plano e no código publicado, e o que precisa sair quando ela desliga.

O modelo é um recurso do Foundry da própria pessoa: só ela pode aceitar os termos dele. O Racky acha esse recurso e deixa o pensador usá-lo.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from racky.places import repair
from racky.places.azure import names as named
from racky.places.azure.arm import Arm
from racky.places.base import Item
from racky.ports import PlaceError

JOBS = {repair.THINK: "think", repair.JUDGE: "judge"}  # a chave de cada um em `names.fix`
FILE = "fixes.json"  # no código publicado, ao lado de version.txt: por onde o motor acha as filas dos dois jobs
POLL = 30            # segundos entre uma olhada do Azure e outra em cada fila, como está em `infra/repair.bicep`
BOOT = "boot/"       # em Files: o Racky que eles rodam
CALLS_MODELS = "a97b65f3-24c7-4388-baec-2e87135dc908"  # Cognitive Services User, o que a Microsoft pede para chamar o Claude sem chave
MISSING = f"Claude cannot fix this pipeline while your Mac is closed yet: this subscription has no {repair.MODEL}."
STEP = {"title": "Open Foundry", "url": "https://ai.azure.com",
        "text": f"Create a Foundry project, find {repair.MODEL} in the models, press Deploy, accept its terms and keep the name it gives. "
                "Then plan again."}
# Os papéis prontos da Microsoft para uma fila: pôr mensagem é o do motor; tirar mensagem e contar quantas há, os de cada job na sua.
ASKS, TAKES = "c6a89b2d-59bc-44d0-9896-0f6e12d7b80a", ("8a0f0c08-91a1-4084-bc3d-661d67233fed", "19e7f393-937e-4f77-808e-94535e297925")
_LOGOS = {"Microsoft.App": "azure_container_apps", "Microsoft.Storage": "azure_storage"}
_START = 300  # segundos a mais, para o contêiner abrir e baixar o código
_SIZE = {repair.THINK: ("0.5", "1Gi"), repair.JUDGE: ("1.0", "2Gi")}
_BLOBS = "Microsoft.Storage/storageAccounts/blobServices/containers"
# Tudo que muda um arquivo
_CHANGES = ("write", "add/action", "delete", "deleteBlobVersion/action", "permanentDelete/action", "move/action", "tags/write",
            "manageOwnership/action", "modifyPermissions/action", "runAsSuperUser/action", "immutableStorage/runAsSuperUser/action")


@dataclass(frozen=True, slots=True)
class Fix:
    claude: str  # o endereço do recurso do Foundry na conta
    host: str    # o nome dele na internet


def role(subscription: str, pipeline: str) -> tuple[str, str]:
    """O GUID e o nome do papel que os dois recebem nos arquivos. O nome é único no diretório inteiro da empresa."""
    id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"racky/{subscription.lower()}/{pipeline}/fix"))
    return id, f"racky-{pipeline}-fix-{id[:8]}"


def role_at(subscription: str, pipeline: str) -> str:
    return f"/subscriptions/{subscription}/providers/Microsoft.Authorization/roleDefinitions/{role(subscription, pipeline)[0]}"


def condition(who: str) -> str:
    """O papel deixa ler e criar arquivo; isto diz em que pastas. Listar cai na última regra, que nunca é verdade: o contêiner é `files`."""
    def within(folders: Collection[str]) -> str:
        return " OR ".join(f"@Resource[{_BLOBS}/blobs:path] StringLike '{folder}*'" for folder in folders)
    read, add = f"ActionMatches{{'{_BLOBS}/blobs/read'}}", f"ActionMatches{{'{_BLOBS}/blobs/add/action'}}"
    listing = "SubOperationMatches{'Blob.List'}"
    return (f"((!({read} AND NOT {listing})) OR ({within((*repair.READS[who], BOOT))})) AND ((!({add})) OR ({within(repair.WRITES[who])})) "
            f"AND ((!({read} AND {listing})) OR (@Resource[{_BLOBS}:name] StringNotEquals 'files'))")


def engine_condition() -> str:
    """O motor é dono dos arquivos da conta, porque a Microsoft pede isso para as funções. Com o conserto ligado ele continua lendo tudo, e
    não muda mais o código, o Racky que os dois rodam nem o que é deles: do conserto, só grava os pedidos."""
    changes = " AND ".join(f"!(ActionMatches{{'{_BLOBS}/blobs/{one}'}})" for one in _CHANGES)
    path = f"@Resource[{_BLOBS}/blobs:path]"
    shut = " AND ".join(f"{path} StringNotLike '{one}*'" for one in (repair.CODE, BOOT, "racky/", repair.ALL))
    return f"(({changes}) OR (@Resource[{_BLOBS}:name] StringNotEquals 'files' OR {path} StringLike '{repair.ASKED}*' OR ({shut})))"


def _hold(main: dict[str, Any]) -> None:
    """Põe a condição do motor na permissão que o molde já lhe dá. Uma lista só dá três papéis, e a condição é do que abre os arquivos."""
    given, roles = main["resources"]["appOnStorage"], "createArray(variables('roles').blobOwner,"
    if roles not in given["name"]:
        raise ValueError("stack.json does not give the files to the engine")

    def only(value: str) -> str:
        which = f"{given['name'][given['name'].index(roles):].partition('[copyIndex()]')[0]}[copyIndex()]"
        return f"[if(equals({which}, variables('roles').blobOwner), '{value.replace(chr(39), chr(39) * 2)}', null())]"
    given["properties"] |= {"conditionVersion": only("2.0"), "condition": only(engine_condition())}


def stacked(stack: str, extra: str, fix: Fix, subscription: str, pipeline: str, region: str, names: Mapping[str, str], python: str) -> str:
    """O molde de sempre com mais um pedaço no fim, a regra que apaga os arquivos de um conserto e o que o motor deixa de poder gravar. Sem
    o conserto o molde é o de sempre, letra por letra: desligar é mandar aquele de novo."""
    days = "'raw', 90, "
    if days not in stack:
        raise ValueError("stack.json does not say how long files live")
    whole = json.loads(stack.replace(days, days + "".join(f"'{folder.rstrip('/')}', {age}, " for folder, age in repair.KEEP_DAYS.items())))
    _hold(whole["resources"]["main"]["properties"]["template"])
    mine, (id, title) = named.fix(subscription, pipeline), role(subscription, pipeline)
    given = {
        "location": region, "pipeline": pipeline, "tags": {"racky-managed": "true", "racky-pipeline": pipeline}, "python": python,
        "names": {"engine": names["identity"], "storage": names["storage"], "queues": mine["queues"], "logs": names["logs"],
                  "environment": mine["fix"]},
        "role": {"id": id, "name": title},
        "fixes": [{"does": job, "job": mine[job], "identity": mine[f"{job}_identity"], "condition": condition(who),
                   "timeout": repair.SECONDS[who] + _START, "cpu": _SIZE[who][0], "memory": _SIZE[who][1],
                   "claude": fix.host if who == repair.THINK else ""} for who, job in JOBS.items()]}
    whole["resources"]["repair"] = {
        "type": "Microsoft.Resources/deployments", "apiVersion": "2025-04-01", "name": "racky-repair", "resourceGroup": names["group"],
        "properties": {"expressionEvaluationOptions": {"scope": "inner"}, "mode": "Incremental",
                       "parameters": {name: {"value": value} for name, value in given.items()}, "template": json.loads(extra)},
        "dependsOn": ["main"]}
    return json.dumps(whole, indent=1, ensure_ascii=False) + "\n"


def told(queues: str) -> dict[str, bytes]:
    """O arquivo que diz ao motor onde estão as filas."""
    return {FILE: json.dumps({"queues": queues}).encode()}


# Permissões --------------------------------------------------------------------------------------------------------------------------
def _files(subscription: str, names: Mapping[str, str]) -> str:
    return f"{named.address(subscription, names, 'storage')}/blobServices/default/containers/files"


def on_files(subscription: str, pipeline: str, names: Mapping[str, str], job: str) -> str:
    """O endereço da permissão de um dos dois nos arquivos."""
    scope, identity = _files(subscription, names), named.address(subscription, names, f"{job}_identity")
    return f"{scope}/providers/Microsoft.Authorization/roleAssignments/{named.grant(scope, identity, role(subscription, pipeline)[0])}"


def queue(subscription: str, names: Mapping[str, str], job: str) -> str:
    return f"{named.address(subscription, names, 'queues')}/queueServices/default/queues/{job}"


def on_queue(subscription: str, names: Mapping[str, str], job: str, who: str, role: str) -> str:
    """O endereço de uma permissão na fila de um dos dois. `who` é a identidade que a recebe, uma chave de `names`."""
    scope = queue(subscription, names, job)
    name = named.grant(scope, named.address(subscription, names, who), role)
    return f"{scope}/providers/Microsoft.Authorization/roleAssignments/{name}"


def of_job(subscription: str, pipeline: str, names: Mapping[str, str], job: str) -> list[str]:
    """As permissões que a identidade de um dos dois recebe do molde: nos arquivos, e na fila dele."""
    return [on_files(subscription, pipeline, names, job), *(on_queue(subscription, names, job, f"{job}_identity", role) for role in TAKES)]


def on_claude(subscription: str, names: Mapping[str, str], claude: str) -> str:
    """O endereço da permissão do pensador no recurso da pessoa."""
    name = named.grant(claude, named.address(subscription, names, "think_identity"), CALLS_MODELS)
    return f"{claude}/providers/Microsoft.Authorization/roleAssignments/{name}"


# O plano -----------------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Seen:
    """O que a conta já tem do conserto."""

    model: Fix | None          # None: desligado, ou a pessoa ainda não publicou o modelo
    granted: bool              # o pensador já pode usar o modelo
    orphans: tuple[str, ...]   # permissões de uma identidade que alguém apagou: o Azure recusa dar as mesmas à nova
    gone: Mapping[str, Any]    # o que não serve mais: {"grants", "role", "ids"}, na ordem de apagar. Vazio quando não há nada
    role: str                  # o endereço do papel, quando ele existe


def look(arm: Arm, subscription: str, pipeline: str, on: bool, have: Mapping[str, str], there: Collection[str]) -> Seen:
    """`have` são os nomes do registro, e `there` o que há no grupo. O conserto só nasce inteiro: sem o modelo da pessoa, não cria nada."""
    if on and not arm.gives_permissions("roleDefinitions"):
        raise PlaceError("You cannot create a role in this subscription, and the fix with the Mac closed needs one. "
                         "Ask for the Owner role, or set its limit to 0.")
    found = arm.claude(repair.MODEL, have.get("claude", "")) if on else None
    model = Fix(*found) if found else None
    every, at = named.names(subscription, pipeline) | named.fix(subscription, pipeline), role_at(subscription, pipeline)
    ids = [id for id in (named.address(subscription, every, what) for what in named.FIX) if id.lower() in there]
    role = at if arm.role(at) else ""
    if not (model or role or ids or "claude" in have):
        return Seen(None, False, (), {}, "")
    grants = _grants(arm, subscription, pipeline, every, have.get("claude", ""), model, there)
    if model is None:
        return Seen(None, False, (), {"grants": list(grants), "role": role, "ids": ids} if grants or role or ids else {}, role)
    whose = {"engine": "identity", **{job: f"{job}_identity" for job in JOBS.values()}}
    lost = {who for who, identity in whose.items() if named.address(subscription, every, identity).lower() not in there}
    old = [id for id in grants if "/microsoft.cognitiveservices/" in id.lower() and not _inside(id, model.claude)]
    orphans = tuple(id for id, job in grants.items() if job in lost and id not in old)
    granted = any(_inside(id, model.claude) for id in grants if id not in orphans)
    return Seen(model, granted, orphans, {"grants": old, "role": "", "ids": []} if old else {}, role)


def _grants(arm: Arm, subscription: str, pipeline: str, names: Mapping[str, str], used: str, model: Fix | None, there: Collection[str]
            ) -> dict[str, str]:
    """As permissões do conserto: endereço → de qual dos dois, ou `engine`. Sem o registro, procura em cada recurso do Foundry."""
    homes = list(dict.fromkeys([*([used] if used else arm.foundries()), *([model.claude] if model else [])]))
    ours = {id.lower(): job for job in JOBS.values() for id in of_job(subscription, pipeline, names, job)}
    ours |= {on_queue(subscription, names, job, "identity", ASKS).lower(): "engine" for job in JOBS.values()}
    ours |= {on_claude(subscription, names, home).lower(): "think" for home in homes}
    inside = {"storage": [_files(subscription, names)], "queues": [queue(subscription, names, job) for job in JOBS.values()]}
    scopes = [scope for what, some in inside.items() if named.address(subscription, names, what).lower() in there for scope in some]
    return {id: ours[id.lower()] for scope in (*scopes, *homes) for id in arm.permissions(scope) if id.lower() in ours}


def _inside(id: str, scope: str) -> bool:
    return id.lower().startswith(f"{scope}/".lower())


def lines(seen: Seen) -> Iterator[Item]:
    """O que não vem do molde: a permissão no recurso da pessoa, e o que sai."""
    if seen.model:
        yield Item("azure_identity", "Permission", seen.model.claude.rpartition("/")[2], "Lets the job that asks Claude use this Foundry "
                   f"resource of yours, where {repair.MODEL} is", change="keep" if seen.granted else "create")
    for id in leaving(seen.gone):
        kind = id.rpartition("/providers/")[2].partition("/")[0]
        yield Item(_LOGOS.get(kind, "azure_identity"), "Not used any more", called(id), "Of the fix with the Mac closed", change="delete")


def leaving(gone: Mapping[str, Any]) -> list[str]:
    """O que tem linha própria na lista. A permissão nos arquivos ou numa fila vai com a identidade dela, e a do recurso da pessoa não."""
    abroad = [id for id in gone.get("grants", ()) if "/microsoft.cognitiveservices/" in id.lower()]
    return [*abroad, *filter(None, [gone.get("role", "")]), *gone.get("ids", ())]


def called(id: str) -> str:
    scope, granted, _ = id.partition("/providers/Microsoft.Authorization/roleAssignments/")
    return f"Permission on {scope.rpartition('/')[2]}" if granted else id.rpartition("/")[2]
