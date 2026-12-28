"""A receita de um pipeline no Google Cloud: cada coisa que tem de existir e o comando exato que a cria ou acerta.

Só pensa, não pergunta nada: a mesma entrada dá sempre a mesma receita. `look.py` sabe o que já existe, `planner.py` compara os dois e
`build.py` roda o que falta.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from racky.model import Node, Pipeline
from racky.places import repair
from racky.places.gcp import containers
from racky.places.gcp.containers import Code, digest
from racky.places.gcp.look import CALLS, MANAGED, PIPELINE, Grant, Thing, World, marks, ready
from racky.places.gcp.names import account, webhook
from racky.places.gcp.session import Order, ordering

APIS = {  # os serviços que o projeto precisa ter ligados, com o nome que a pessoa conhece
    "run": "Cloud Run", "pubsub": "Pub/Sub", "firestore": "Firestore", "storage": "Cloud Storage", "secretmanager": "Secret Manager",
    "cloudscheduler": "Cloud Scheduler", "iam": "Identity and Access Management", "workloadidentity": "Workload Identity",
    "logging": "Cloud Logging", "monitoring": "Cloud Monitoring",
}
IMAGES = {"artifactregistry": "Artifact Registry"}  # só com navegador
MODELS = {"aiplatform": "Agent Platform"}  # só com o conserto na nuvem: é por onde o Google serve o Claude
# Os momentos, na ordem. Entre um e outro o `build.py` põe o que não é comando: o código, os logins, a conferência.
HOME, RIGHTS, RUN, CLOCK, LAST = "home", "rights", "run", "clock", "last"
KEEP = {"raw/": 90, "runs/": 90, "flush/": 90, "queue/": 90, "logs/": 30, "jobs/": 30}  # dias. No resto nada vence sozinho
# Vezes que o Pub/Sub insiste numa mensagem, o máximo que ele aceita. Um contêiner ocupado também conta como uma vez: com 20, uma manhã de muito
# movimento daria por mortas mensagens que ninguém chegou a abrir.
DELIVERIES = 100


@dataclass(frozen=True, slots=True)
class Act:
    """Uma coisa que tem de existir, ou uma permissão nela, e o comando que resolve quando não está certa."""

    stage: str
    kind: str
    name: str
    make: Order  # quando falta
    fix: Order | None = None  # quando existe de outro jeito; None: basta existir
    marks: Mapping[str, str] = field(default_factory=dict)  # os rótulos de quando está certa
    grant: Grant | None = None
    leaves: bool = False  # a permissão não serve mais, e `make` a tira

    @property
    def thing(self) -> Thing:
        return self.kind, self.name

    @property
    def line(self) -> Thing:
        """A coisa que muda na lista da pessoa: uma permissão no projeto é da conta que a recebe."""
        return ("account", self.grant.member.partition(":")[2]) if self.grant and self.kind == "project" else self.thing

    def todo(self, world: World) -> Order | None:
        """O que ainda falta fazer, dado o que existe agora."""
        there = world.get(self.kind, self.name)
        if there is None:
            return None if self.leaves else self.make
        if self.grant:
            return self.make if (self.grant in world.grants(self.kind, self.name)) == self.leaves else None
        return self.fix if self.fix and not (self.marks.items() <= marks(there).items() and ready(there)) else None


class Recipe:
    def __init__(self, pipeline: Pipeline, names: Mapping[str, str], person: str, code: Code):
        self.pipeline, self.names, self.code = pipeline, names, code
        self.order = ordering(names["project"], person)
        self._person, self._region = person, names["region"]
        self._labels = f"{MANAGED}=true,{PIPELINE}={pipeline.name}"
        self.repairs = [role for role in (repair.THINK, repair.JUDGE) if f"job:{role}" in names]
        self.apis = APIS | (IMAGES if "repository" in names else {}) | (MODELS if self.repairs else {})
        self.long = [node for node in pipeline.nodes if node.runs != "function"]
        self.agent = f"serviceAccount:service-{names['number']}@gcp-sa-pubsub.iam.gserviceaccount.com"
        self.files = self._files()
        self.acts = [*self._home(), *self._queue(), *self._rights(), *self._fix_rights(), *self._run(), *self._clock(),
                     *self._old_rights()]

    def turn_on(self, off: list[str]) -> Order:
        return self.order("services", "enable", *(f"{name}.googleapis.com" for name in off), timeout=900)

    def make_agent(self) -> Order:
        """A conta do próprio Pub/Sub, que entrega as mensagens. Num projeto novo ela não existe, e não dá para dar permissão a ela."""
        return ordering(self.names["number"], self._person)(
            "workload-identity", "service-agents", "generate", "--service=pubsub.googleapis.com", "--location=global")

    def _files(self) -> dict[str, str]:
        """As definições, exatas. O nome é o que aparece no comando."""
        keep = KEEP | (repair.KEEP_DAYS if self.repairs else {})
        rules = [{"action": {"type": "Delete"}, "condition": {"age": days, "matchesPrefix": [folder]}} for folder, days in keep.items()]
        made = {"worker.json": containers.worker(self.pipeline, self.names, self.code)}
        if "receiver" in self.names:
            made["receiver.json"] = containers.receiver(self.pipeline, self.names, self.code)
        made |= {f"job-{node.id}.json": containers.job(self.pipeline, self.names, self.code, node) for node in self.long}
        made |= {f"job-{role}.json": containers.fixer(self.pipeline, self.names, self.code, role) for role in self.repairs}
        return {name: containers.text(one) for name, one in {"lifecycle.json": {"rule": rules}, **made}.items()}

    # O que tem de existir ----------------------------------------------------------------------------------------------------------
    def _home(self) -> Iterator[Act]:
        names = self.names
        about = {"work_account": "Runs the pipeline.", "receive_account": "Takes events in.", "call_account": "Wakes the pipeline.",
                 "think_account": "Asks Claude for a fix.", "judge_account": "Tries a fix."}
        for which in filter(names.__contains__, about):
            yield Act(HOME, "account", account(names, which), self.order(
                "iam", "service-accounts", "create", names[which], f"--description={about[which]} {self._labels.replace(',', ' ')}"))
        if "caller" in names:
            yield Act(HOME, "role", names["caller"], self.order(
                "iam", "roles", "create", names["caller"], "--title=Racky calls Claude", f"--permissions={','.join(CALLS)}", "--stage=GA",
                "--description=Calls a model and nothing else. Made by Racky."), self.order("iam", "roles", "undelete", names["caller"]))
        yield self._bucket()
        yield Act(HOME, "database", names["database"], self.order(
            "firestore", "databases", "create", f"--database={names['database']}", f"--location={self._region}", "--type=firestore-native",
            "--edition=standard", timeout=900))
        rule = self.order(*expiry("enable", names))
        yield Act(HOME, "documents", names["base"], rule, rule, {"racky-rule": "on"})
        for key, name in names.items():
            if key.startswith("secret:"):
                yield Act(HOME, "secret", name, self.order(
                    "secrets", "create", name, "--replication-policy=user-managed", f"--locations={self._region}",
                    f"--labels={self._labels}"))
        if "repository" in names:
            yield Act(HOME, "repository", names["repository"], self.order(
                "artifacts", "repositories", "create", names["repository"], f"--location={self._region}", "--repository-format=docker",
                "--mode=remote-repository", "--remote-docker-repo=https://mcr.microsoft.com", f"--labels={self._labels}"))

    def _bucket(self) -> Act:
        shape, address = digest(self.files["lifecycle.json"]), f"gs://{self.names['bucket']}"
        rules = "--lifecycle-file=/dev/stdin"
        make = self.order("storage", "buckets", "create", address, f"--location={self._region}", "--uniform-bucket-level-access",
                          "--public-access-prevention", "--soft-delete-duration=0", rules, f"--labels={self._labels},racky-shape={shape}",
                          stdin="lifecycle.json")
        fix = self.order("storage", "buckets", "update", address, rules, f"--update-labels=racky-shape={shape}", stdin="lifecycle.json")
        return Act(HOME, "bucket", self.names["bucket"], make, fix, {"racky-shape": shape})

    def _queue(self) -> Iterator[Act]:
        """O Pub/Sub chama o serviço fechado com a identidade de `call_account`. O que ele desiste de entregar vai para o tópico `_dead`."""
        names, caller = self.names, account(self.names, "call_account")
        for line in ("dead", "topic"):
            yield Act(HOME, "topic", names[line], self.order(
                "pubsub", "topics", "create", names[line], f"--message-storage-policy-allowed-regions={self._region}",
                f"--labels={self._labels}"))
        yield self._subscription("dead", "dead")
        yield self._subscription("topic", "work", f"--dead-letter-topic={names['dead']}", f"--max-delivery-attempts={DELIVERIES}")
        yield self._allow("account", caller, self.agent, "iam.serviceAccountTokenCreator")
        yield self._allow("topic", names["dead"], self.agent, "pubsub.publisher")
        yield self._allow("subscription", names["topic"], self.agent, "pubsub.subscriber")

    def _subscription(self, line: str, door: str, *more: str) -> Act:
        name, inside, caller = self.names[line], self.names["inside"], account(self.names, "call_account")
        settings = [f"--push-endpoint={inside}/{door}", f"--push-auth-service-account={caller}", f"--push-auth-token-audience={inside}",
                    f"--ack-deadline={containers.SECONDS}", "--expiration-period=never", "--message-retention-duration=31d",
                    "--min-retry-delay=10s", "--max-retry-delay=600s", *more]
        shape = digest(*settings)
        make = self.order("pubsub", "subscriptions", "create", name, f"--topic={name}", *settings,
                          f"--labels={self._labels},racky-shape={shape}")
        fix = self.order("pubsub", "subscriptions", "update", name, *settings, f"--update-labels=racky-shape={shape}")
        return Act(HOME, "subscription", name, make, fix, {"racky-shape": shape})

    def _rights(self) -> Iterator[Act]:
        """O mínimo de cada um. Quem recebe não lê o que chegou, não roda nada e só abre os logins que servem para conferir um aviso. No Firestore
        o mínimo do Google é o banco inteiro."""
        names = self.names
        data = "database", f'resource.name=="projects/{names["project"]}/databases/{names["database"]}"'
        reads = ("storage.objectViewer", "code", self._within("code/", "boot/"))
        files = {"work_account": self._work_files(bool(self.repairs)),
                 "receive_account": [reads, ("storage.objectUser", "queue", self._within("queue/"))]}
        for which in filter(names.__contains__, files):
            who = f"serviceAccount:{account(names, which)}"
            yield self._allow("project", names["project"], who, "datastore.user", *data)
            yield self._allow("topic", names["topic"], who, "pubsub.publisher")
            for one in files[which]:
                yield self._allow("bucket", names["bucket"], who, *one)
            for name in self._opens(which):
                yield self._allow("secret", names[f"secret:{name}"], who, "secretmanager.secretAccessor")
        for name in self._renewed():  # o motor troca o token vencido pelo novo, e apaga o velho
            yield self._allow("secret", names[f"secret:{name}"], f"serviceAccount:{account(names, 'work_account')}",
                              "secretmanager.secretVersionManager")

    def _within(self, *folders: str) -> str:
        return " || ".join(f'resource.name.startsWith("projects/_/buckets/{self.names["bucket"]}/objects/{one}")' for one in folders)

    def _work_files(self, fixes: bool) -> list[tuple[str, str, str]]:
        """Papel, título e condição do motor nos arquivos. `code/`, `boot/` e `racky/` só a pessoa grava. Com o conserto ligado, o que é
        dele o motor lê inteiro, mas só grava os pedidos: um sim do juiz ou código para publicar não pode sair de quem roda o pipeline."""
        shut = [f"!{self._within(one)}" for one in ("code/", "boot/", "racky/", *([repair.ALL] if fixes else []))]
        if not fixes:
            return [("storage.objectViewer", "code", self._within("code/", "boot/")), ("storage.objectUser", "not_code", " && ".join(shut))]
        return [("storage.objectViewer", "code_and_fixes", self._within("code/", "boot/", repair.ALL)),
                ("storage.objectUser", "not_code_or_fixes", " && ".join(shut)),
                ("storage.objectUser", "fix_asks", self._within(repair.ASKED))]

    def _old_rights(self) -> Iterator[Act]:
        """Ligar ou desligar o conserto muda o que o motor alcança, e no Google permissões se somam: a de antes tem de sair. Sai por último,
        quando a nova já teve tempo de valer."""
        name, who = self.names["bucket"], f"serviceAccount:{account(self.names, 'work_account')}"
        for role, title, when in self._work_files(not self.repairs):
            grant = Grant(who, f"roles/{role}", when, title)
            yield Act(LAST, "bucket", name, self.order(*binding("remove", "bucket", name, self.names, grant)), grant=grant, leaves=True)

    def _fix_rights(self) -> Iterator[Act]:
        """Quem conserta: as pastas da tabela da especificação e, para o contêiner começar, o pacote em `boot/`. Sem listar, e só com criar,
        um arquivo que já está lá ninguém troca. Só o pensador chama um modelo."""
        names = self.names
        for role in self.repairs:
            who, reads = f"serviceAccount:{account(names, f'{role[1:]}_account')}", self._within("boot/", *repair.READS[role])
            yield self._allow("bucket", names["bucket"], who, "storage.objectViewer", "fix_reads", reads)
            yield self._allow("bucket", names["bucket"], who, "storage.objectCreator", "fix_writes", self._within(*repair.WRITES[role]))
            if role == repair.THINK:
                grant = Grant(who, f"projects/{names['project']}/roles/{names['caller']}")
                yield self._give("project", names["project"], grant, RIGHTS)

    def _run(self) -> Iterator[Act]:
        names, work = self.names, f"serviceAccount:{account(self.names, 'work_account')}"
        for node in (*(node.id for node in self.long), *self.repairs):
            name = names[f"job:{node}"]
            # Quem começa um conserto não muda nada nele: trocar o comando seria rodar qualquer coisa com a conta do juiz.
            starts = "run.jobsExecutor" if node in self.repairs else "run.jobsExecutorWithOverrides"
            yield self._container("job", name, f"job-{node}.json")
            for role in (starts, "run.viewer"):  # começar e parar, e ver como está
                yield self._allow("job", name, work, role, stage=RUN)
        yield self._container("service", names["worker"], "worker.json")
        caller = f"serviceAccount:{account(names, 'call_account')}"
        yield self._allow("service", names["worker"], caller, "run.servicesInvoker", stage=RUN)
        if "receiver" in names:
            yield self._container("service", names["receiver"], "receiver.json")

    def _clock(self) -> Iterator[Act]:
        names, inside, caller = self.names, self.names["inside"], account(self.names, "call_account")
        settings = ["--schedule=* * * * *", "--time-zone=Etc/UTC", f"--uri={inside}/tick", "--http-method=post",
                    f"--attempt-deadline={containers.SECONDS}s", "--max-retry-attempts=0", f"--oidc-service-account-email={caller}",
                    f"--oidc-token-audience={inside}"]
        shape = digest(*settings)
        about = f"--description=Wakes the pipeline every minute. {self._labels.replace(',', ' ')} racky-shape={shape}"
        make, fix = (self.order("scheduler", "jobs", verb, "http", names["clock"], f"--location={self._region}", *settings, about)
                     for verb in ("create", "update"))
        yield Act(CLOCK, "clock", names["clock"], make, fix, {"racky-shape": shape})

    # Por dentro --------------------------------------------------------------------------------------------------------------------
    def _container(self, kind: str, name: str, file: str) -> Act:
        order = self.order("run", f"{kind}s", "replace", "-", f"--region={self._region}", stdin=file, timeout=900)
        return Act(RUN, kind, name, order, order, {"racky-shape": json.loads(self.files[file])["metadata"]["labels"]["racky-shape"]})

    def _allow(self, kind: str, name: str, who: str, role: str, title: str = "", when: str = "", *, stage: str = RIGHTS) -> Act:
        return self._give(kind, name, Grant(who, f"roles/{role}", when, title), stage)

    def _give(self, kind: str, name: str, grant: Grant, stage: str) -> Act:
        return Act(stage, kind, name, self.order(*binding("add", kind, name, self.names, grant)), grant=grant)

    def _opens(self, which: str) -> list[str]:
        """Os logins de cada conta. Para conferir um aviso basta o da própria fonte."""
        nodes = [node for node in self.pipeline.nodes if node.webhook or which == "work_account"]
        return sorted({node.connection for node in nodes if node.connection} | {webhook(node.id) for node in nodes if node.webhook})

    def _renewed(self) -> list[str]:
        """Só vence o login feito num provedor: uma chave digitada à mão fica como está. O cadastro de um webhook também é refeito."""
        def expires(node: Node) -> bool:
            return "provider" in self.pipeline.connectors[node.connector or ""].auth
        nodes = self.pipeline.nodes
        kept = {node.connection for node in nodes if node.connection and expires(node)}
        return sorted(kept | {webhook(node.id) for node in nodes if node.webhook})


_GROUPS = {  # onde cada tipo mora no `gcloud`
    "account": ("iam", "service-accounts"), "bucket": ("storage", "buckets"), "topic": ("pubsub", "topics"),
    "subscription": ("pubsub", "subscriptions"), "secret": ("secrets",), "repository": ("artifacts", "repositories"),
    "service": ("run", "services"), "job": ("run", "jobs"), "clock": ("scheduler", "jobs"), "project": ("projects",),
}
_WHERE = {"service": "--region", "job": "--region", "repository": "--location", "clock": "--location"}


def binding(verb: str, kind: str, name: str, names: Mapping[str, str], grant: Grant) -> list[str]:
    """`add` ou `remove`."""
    where = [f"{_WHERE[kind]}={names['region']}"] if kind in _WHERE else []
    when = [f"--condition=expression={grant.when},title={grant.title}"] if grant.when else []
    if kind == "project" and not when:  # o projeto já tem permissões com condição, e aí o `gcloud` exige que se diga que esta não tem
        when = ["--condition=None"]
    return [*_GROUPS[kind], f"{verb}-iam-policy-binding", f"gs://{name}" if kind == "bucket" else name, *where, f"--member={grant.member}",
            f"--role={grant.role}", *when]


def expiry(verb: str, names: Mapping[str, str]) -> list[str]:
    """`enable` ou `disable`: o Firestore apaga sozinho o que venceu neste pipeline. Ele responde na hora e leva minutos para fazer."""
    return ["firestore", "fields", "ttls", "update", "expires", f"--collection-group={names['base']}", f"--{verb}-ttl",
            f"--database={names['database']}", "--async"]


def deletion(kind: str, name: str, names: Mapping[str, str]) -> list[list[str]]:
    """Os comandos que apagam uma coisa. O banco e o papel não têm nenhum: são de todos os pipelines do projeto."""
    if kind == "bucket":
        return [["storage", "rm", "--recursive", f"gs://{name}"]]
    if kind == "documents":
        return [expiry("disable", names), ["firestore", "bulk-delete", f"--collection-ids={name}", f"--database={names['database']}"]]
    return [[*_GROUPS[kind], "delete", name, *([f"{_WHERE[kind]}={names['region']}"] if kind in _WHERE else [])]]
