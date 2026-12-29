"""As peças do serviço e o que cada uma promete às outras. Ninguém importa a peça de ninguém: todas chegam por `Parts`.

Cada peça é uma classe `X(parts)` no arquivo dito aqui. Montar não lê disco nem fala com ninguém: isso é em `open`, chamado uma vez quando todas já
estão no lugar (só para quem tem). O que dá errado de um jeito que a pessoa entende é `Problem` (`server.py`), com o que fazer agora.

Regras que valem para todas:
- Qualquer método pode ser chamado de várias threads. Mudar um pipeline é sempre dentro de `with parts.store.of(name).turn:`.
- Nada aqui demora mais que alguns segundos, fora o que diz que demora: isso vai para `parts.jobs`.
- Mudou algo que uma tela mostra: `parts.watch.changed(name)`. É a vigia que refaz os documentos abertos e só manda os que ficaram diferentes.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from racky.control.gate import Gate, Who
from racky.control.jobs import Jobs
from racky.control.look import Look, Seen
from racky.control.store import Change, Planned, Repair, Store
from racky.control.stream import Hub
from racky.engine.core import Engine
from racky.model import Pipeline
from racky.places.base import Account, Approval, Deployer, Deployment, Plan, Thing
from racky.ports import Place

Doc = dict[str, Any]
Files = dict[str, bytes]   # o pacote aberto: `pipeline/steps/clean.py` → bytes


# ---- o que uma peça entrega à outra


@dataclass(frozen=True, slots=True)
class Stage:
    """Em que ponto está a construção de um nó. É fato do serviço, não aviso do agente (`06`, "Falar com o agente")."""

    name: str               # docs, sign-in, code, sample test, real test, ready ou stopped
    progress: float
    by: str = ""            # claude ou codex
    text: str = ""          # "Stopped. Ask Claude to continue."
    at: float = 0.0
    done: bool = False      # não falta mais nada nesta parte: a barra dela está cheia, e ela só espera o sim do plano


@dataclass(frozen=True, slots=True)
class Missing:
    """Um login que falta, um por conexão, seja quantos nós a usem."""

    connection: str         # o nome em pipeline.json
    app: str                # o conector
    title: str              # "LinkedIn Ads"
    nodes: tuple[str, ...]
    why: str                # new, again (o app não aceita mais), allow (existe, falta deixar este pipeline usar), place (falta um só para a nuvem), locked ou denied (Keychain)
    text: str               # "LinkedIn Ads needs you"
    show: bool = True       # falso enquanto o conector ainda não passa no `check`: não se pede login para algo que talvez mude


@dataclass(frozen=True, slots=True)
class Report:
    """O que um teste provou."""

    ok: bool
    checks: tuple[Mapping[str, str], ...]                       # [{"text", "state": ok|bad}]: vão para a tela
    text: str                                                   # o que o agente lê, com a dica do que consertar
    rows: Mapping[str, list[dict[str, Any]]] = field(default_factory=dict)   # nó → as linhas que ele entregou
    says: Mapping[str, list[str]] = field(default_factory=dict)              # destino que fala com gente → os textos que mandaria
    waits: str = ""                                             # `judge`: por que este conserto, mesmo certo, não entra sozinho; "" = pode
    refused: bool = False                                       # o app não aceitou o login; um conector que quebrou por outro motivo não é isto
    inside: Mapping[str, list[str]] = field(default_factory=dict)            # `first_page`: coluna de texto livre → os nomes que ela tem de verdade
    letter: str = ""                                            # o texto do último e-mail que trouxe um arquivo: é nele que o fornecedor explica a planilha


@dataclass(frozen=True, slots=True)
class Rows:
    """Uma página de uma tabela, de um log ou do que está segurado."""

    rows: tuple[Mapping[str, Any], ...]
    more: str = ""                                              # o `after` da próxima; "" = acabou
    total: int | None = None
    types: Mapping[str, str] = field(default_factory=dict)      # coluna → tipo (`02-conectores.md`)


@dataclass(frozen=True, slots=True)
class Dev:
    """Desenvolvimento e teste. Fora disso, tudo falso."""

    automation: bool = False           # o app está sendo dirigido por um programa: nenhum sim vale
    control: bool = False              # RACKY_CONTROL_DEV=1
    programs: Path | None = None       # RACKY_CONTROL_PROGRAMS: de onde saem `aws`, `gcloud` e `az` de mentira


# ---- as peças


class Bridge(Protocol):
    """`bridge.py`. O lado de cá da ponte com o app; `attach`, `answer` e `push` são de `server.Bridge`. O que se pode pedir está em `bridge.OPS`."""

    @property
    def on(self) -> bool:
        """Há um app do outro lado."""

    def ask(self, op: str, args: Mapping[str, Any] | None = None, *, wait: float | None = None) -> Any:
        """Pede ao app e espera: 20 s, ou 5 minutos no que é uma pessoa que responde (`bridge.OPS`): esses, só dentro de um `Job`. `Problem` com o texto
        dele, "Open Racky to use this." sem app, ou o aviso de prazo. Nunca repete. Não chame segurando uma trava."""

    def pushed(self, topic: str) -> Doc | None:
        """O último documento que o app empurrou neste tópico (`bridge.PUSHES`), já com o que não se vê escrito por extenso. Não mude: é de todos."""

    def close(self) -> None:
        """O serviço vai parar: solta o app e quem espera por ele."""


class Vault(Protocol):
    """`vault.py`. O cofre: o Keychain do Racky, pela ponte, ou um arquivo 0600 em desenvolvimento sem app. Serve de `places.mac.ports.Vault`.

    Uma leitura do Keychain vale até o serviço fechar: cada `read` depois da primeira sai da memória daqui.
    """

    def read(self, name: str) -> str | None:
        """None = não existe. Trancado, negado ou sem app = `PlaceError`, e nunca `Unavailable`, que o motor conta como tentativa: a corrida espera, e
        a tela pede um clique."""

    def write(self, name: str, text: str) -> None:
        """`PlaceError` quando não ficou guardado; `Unavailable` quando vale insistir. Trancado: chame `unlock` antes, no clique da pessoa."""

    def delete(self, name: str) -> None: ...

    def state(self, name: str) -> str:
        """ok, missing, locked ou denied. Nunca abre um diálogo."""

    def unlock(self) -> str:
        """A pessoa clicou em Unlock: aqui o macOS pode perguntar, e isto espera por ela até 5 minutos: só dentro de um `Job`. Devolve o estado novo."""


class Reader(Protocol):
    """`reader.py`. O que um painel pede na hora. Lê `State` e `Files` do lugar; `Problem` quando ele não responde."""

    def rows(self, node: str, *, run: int | None = None, after: str = "", limit: int = 50) -> Rows:
        """As linhas que o nó entregou: numa corrida, ou as guardadas de um destino. Cada uma leva `_key`."""

    def source(self, node: str, key: str) -> list[Doc]:
        """De onde veio uma linha: [{"source", "method", "address", "status", "seconds", "at", "by", "columns": [...]}], a mais nova primeiro."""

    def logs(self, node: str = "", *, run: int | None = None, after: str = "", limit: int = 200) -> Rows:
        """[{"at", "level", "text", "node", "run"}], o mais novo primeiro."""

    def alerts(self, id: str, *, after: str = "", limit: int = 100) -> Rows:
        """O que um aviso já disse à pessoa: [{"at", "text"}], o mais novo primeiro."""

    def sample(self, source: str) -> Doc | None:
        """O último aviso como chegou: {"method", "address", "headers", "body", "at"}, sem credencial. Numa fonte que se pergunta, a última página."""

    def held(self, incident: str, *, after: str = "", limit: int = 50) -> Rows:
        """O que este incidente segura: [{"key", "source", "title", "text", "at"}]."""


class Watch(Protocol):
    """`watch.py`. Lê os lugares, sabe o que mudou e refaz os documentos abertos."""

    keeper: Any                                                 # places.mac.keeper.Keeper
    places: Mapping[str, Deployer]

    def seen(self, name: str) -> Seen | None:
        """O que já se sabe, na hora. None = nunca foi lido ou nunca foi criado."""

    def changed(self, name: str = "", *, now: bool = False) -> None:
        """Algo daqui mudou: refaz o que está aberto deste pipeline e o que é de todos (home, conexões). `now` também relê o lugar."""

    def place(self, name: str) -> Place:
        """Para ler ou mexer agora. `Problem` com o botão de entrar quando falta login."""

    def engine(self, name: str) -> Engine:
        """Para `start_run`, `replay`, `resume`, `stop`, `pause`, `release`, `discard`, `test_event`. No Mac é o que está rodando; na nuvem, um daqui, que
        escreve no estado e na fila de lá. Código do pipeline só roda preso no sandbox."""

    def reader(self, name: str) -> Reader: ...
    def look(self, name: str) -> Look: ...
    def looks(self) -> list[Look]:
        """Uma foto de cada pipeline da casa, por nome."""

    def started(self, name: str) -> None:
        """Acabou de ser criado, ligado ou adotado: passa a olhar."""

    def stopped(self, name: str) -> None: ...

    def watching(self, names: frozenset[str]) -> None:
        """De que pipelines há uma tela aberta agora: estes são lidos a cada 2 s. Quem diz é `service.py`."""

    def saw(self, name: str, notice: str) -> None:
        """A pessoa abriu este aviso (`Seen.notices`, pela "key"): ele sai de Needs You."""


class Approvals(Protocol):
    """`approvals.py`. O único lugar onde nasce um `Approval`."""

    def offered(self, who: Who, what: str) -> None:
        """O plano ou a mudança, `<id>/<hash>`, foi entregue a esta sessão (`server.py` avisa)."""

    def take(self, who: Who, what: str, title: str, lines: Sequence[str]) -> Approval:
        """O sim da pessoa. Confere: é gente, não é automação, `what` foi entregue a ela há mais de 1 s, ainda não foi usado. Da página, pede
        `person.confirm` com `title` e `lines`: espera por ela até 5 minutos, só dentro de um `Job`. `Refused` ou `Problem` quando não vale."""

    def confirm(self, who: Who, title: str, lines: Sequence[str]) -> None:
        """O mesmo sim para o que não tem `hash` (voltar uma versão, ligar o conserto automático)."""


class Plans(Protocol):
    """`plans.py`. Planejar, criar, atualizar, apagar, mudar de lugar."""

    def open(self) -> None:
        """O serviço abriu, e nenhum plano anda mais: o que ficou pela metade passa a dizer isso. Antes do primeiro documento."""

    def accounts(self, place: str, *, fresh: bool = False) -> list[Account]:
        """Guardadas por um minuto; depois devolve as de antes na hora e pergunta por fora. Só a primeira vez, e `fresh`, esperam a ferramenta da nuvem.
        `SignInNeeded` ou `PlaceError` ("not installed")."""

    def found(self, place: str) -> list[Thing]: ...

    def make(self, name: str, by: str) -> Planned | Change:
        """O plano do rascunho de agora; quando só mudou código, a mudança. Demora: chame dentro de um `Job`."""

    def removal(self, name: str, by: str, *, keep_data: bool = True, place: str = "") -> Planned:
        """O plano de apagar. `place`: um dos `Look.others` (o de antes de uma mudança, ou dados guardados); vazio = o que vale. Demora."""

    def forget(self, name: str) -> None:
        """Tira da lista o que não existe em lugar nenhum. A pasta com o pipeline.json fica."""

    def approve(self, name: str, id: str, approval: Approval) -> None:
        """Cria, atualiza ou apaga exatamente o que está congelado. Volta já: o andamento aparece em `Planned.rows` e em `terminal`."""

    def discard(self, name: str, id: str) -> None: ...

    def choose(self, name: str, *, place: str = "", account: str = "", region: str = "") -> None:
        """Muda o rascunho. Um pipeline que já roda só muda de lugar pelo plano."""

    def step(self, name: str, node: str, runs: str, why: str, who: Who) -> None: ...

    def use(self, name: str, choice: str) -> None:
        """Os botões de "Where it runs": "today" = lugar e passos como rodam agora, "claude" = como o agente escolheu, "mine" = como a pessoa escolheu."""

    def signed_in(self, name: str) -> None:
        """Entrou mais uma conta. Se era a última que faltava, o plano na tela é feito de novo: agora ele sabe para onde cada login vai."""

    def late(self, name: str) -> int:
        """Traz os avisos que ainda chegaram ao endereço de antes de uma mudança de lugar. Quem chama é a vigia, de minuto em minuto."""

    def terminal(self, name: str) -> list[Doc]:
        """Os comandos de verdade do último plano: [{"who", "logo", "text", "tone"}], sem segredo."""

    def adopt(self, place: str, account: str, name: str) -> None:
        """Assume um pipeline criado de outro Mac."""

    def adoptable(self) -> list[Deployment]: ...


class Changes(Protocol):
    """`changes.py`. O código no ar e as trocas dele, sempre congeladas num zip."""

    def live(self, name: str) -> Pipeline | None:
        """O pipeline do pacote que está rodando, de uma cópia daqui. Guardado: uma tela pergunta quatro vezes por segundo."""

    def running(self, name: str) -> Files: ...

    def propose(self, name: str, content: Files, *, kind: str, title: str, why: str, by: str, node: str = "", incident: str = "",
                tested: Sequence[Mapping[str, str]] = (), auto: str = "") -> Change:
        """Congela e compara com o que roda. `content` é o pacote inteiro. Uma proposta aberta do mesmo nó e tipo dá lugar a esta."""

    def approve(self, name: str, id: str, approval: Approval | None) -> None:
        """Publica, solta os segurados, junta na pasta. `None` só vem de `fix.py`, para um conserto que pode valer sozinho; aqui se confere de novo."""

    def discard(self, name: str, id: str) -> None: ...
    def rollback(self, name: str, version: int, who: Who) -> None: ...

    def settings(self, name: str, node: str, values: Mapping[str, Any], who: Who, sure: Callable[[], None] = ...) -> Doc:
        """A pessoa: vale na hora. O agente: muda o rascunho e vira proposta. Nó `start` = horário; `pipeline` = o pipeline inteiro. `sure`: a última
        pergunta antes de valer no que roda; um erro dela não muda nada."""

    def told(self, base: Files, content: Files, agent: str) -> tuple[tuple[Doc, ...], tuple[Doc, ...]]:
        """O que a pessoa lê antes de um plano: cada arquivo diferente e cada endereço novo. `base` vazio = o primeiro plano."""

    def undoes(self, name: str, content: Files) -> tuple[str, ...]:
        """"Undoes the fix of Dec 23 to shopify", para cada arquivo que voltaria a um conteúdo antigo."""

    def keep(self, name: str) -> None:
        """"Keep the fix": os arquivos que voltariam a um conteúdo antigo ficam, na pasta, como no que roda. Depois, `plans.make`."""

    def absorb(self, name: str, code: Mapping[str, Any]) -> None:
        """`meta/code` mudou sem a gente: conserto feito na nuvem. Baixa, registra a versão e junta na pasta."""

    def record(self, name: str, content: Files, *, by: str, why: str, kind: str, change: str = "", node: str = "") -> None:
        """Escreve uma linha em `versions.jsonl`. `plans.py` chama quando a criação termina."""


class Harness(Protocol):
    """`harness.py`. Roda código de pipeline para PROVAR algo, sempre no processo preso do Mac. Todos demoram: chame dentro de um `Job`."""

    def story(self, folder: Path, *, until: str = "", story: Path | None = None) -> Report:
        """A história inteira pelo motor de verdade, três vezes (`07`, "O que check, try e test provam")."""

    def connector(self, folder: Path, app: str, *, live: Mapping[str, Any] | None = None) -> Report:
        """`connector try`: com as amostras, ou de verdade com a conexão `live` (só ela): a linha dela em `connections.saved()`, sem segredo, ou `{}` para
        um app que não pede login. O que o nó pede (`config`, `tables`) é o do primeiro nó que usa o app. Sem `id`, `live` é o documento inteiro de um
        login que a pessoa acabou de digitar e ainda não está no cofre (`signin.py`): usa ele mesmo, e não o guarda nem o repete em `Report`."""

    def first_page(self, name: str, node: str) -> Report:
        """Depois do login: uma página de verdade, comparada com `gives`. É a etapa `real test`."""

    def judge(self, name: str, node: str, new: Files, incident: str) -> Report:
        """As travas de um conserto, do código que roda para `new` (`06`, "Conserto", passo 4)."""


class Computers(Protocol):
    """`computers.py`. O navegador deste Mac: um computador do Racky, que o app liga pela ponte (`computers.start`, `poll`, `stop`)."""

    def run(self, job: Mapping[str, Any], wanted: Callable[[], bool] = lambda: True) -> Iterable[Doc]:
        """Para o `Keeper` e o `Harness`: um nó com `runs: browser`. Recebe o pedido do motor e devolve as mensagens dele, igual a `Sandboxed.run`:
        `PlaceError` quando a culpa é deste Mac, e `wanted` False interrompe com um erro `stop`."""

    def site(self, name: str, node: str, address: str) -> Report:
        """`racky pipeline site`: abre a página com o login guardado e conta que pedidos trouxeram dado. Demora."""

    def page(self, name: str, node: Node, connector: Connector, zone: str, address: str, kept: Path) -> Report:
        """A mesma visita, para a pasta de um conserto, com o conector que está rodando. O que a página mostrou fica em `kept/evidence/`. Nunca lança:
        o motivo de não ter aberto vem no texto."""


class Fix(Protocol):
    """`fix.py`."""

    def notice(self, name: str, seen: Seen) -> None:
        """A vigia viu o lugar mudar: começa um conserto se for o caso. Volta já."""

    def start(self, name: str, incident: str, by: str) -> Repair:
        """`by` = "person": um clique, e o conserto ganha uma sessão só dele. "claude" ou "codex": `racky pipeline fix start`, no terminal da pessoa. Aí
        só prepara a pasta: quem conserta é quem chamou."""

    def attempt(self, name: str, id: str) -> Report:
        """`fix try`. Demora."""

    def propose(self, name: str, id: str, says: str) -> Change: ...
    def heard(self, session: str, state: Doc) -> bool:
        """A sessão de um conserto mudou de estado. Falso: não é de conserto."""

    def auto(self, name: str, on: bool, who: Who) -> None: ...


class Agents(Protocol):
    """`agents.py`. Pastas, sessões, etapas, perguntas e recados."""

    def new(self, *, ask: str, place: str, who: Who, client: str = "", name: str = "", agent: str = "claude") -> str:
        """Da folha "New pipeline": cria a pasta e abre a sessão que constrói. Devolve o nome."""

    def create(self, name: str, *, place: str, region: str = "", client: str = "", folder: str = "", session: str = "") -> str:
        """`racky pipeline new`: só a pasta. Quem chamou já é a sessão."""

    def say(self, name: str, text: str) -> None:
        """A pessoa escreveu no campo do agente: vai sem cabeçalho, e abre uma sessão se não houver."""

    def tell(self, name: str, text: str) -> None:
        """O serviço chama o agente de volta. Junta o que acontecer em 5 s e manda uma mensagem só, começando por `Racky: `."""

    def ask(self, name: str, text: str, options: Sequence[str], node: str) -> str: ...
    def answer(self, name: str, question: str, text: str) -> None: ...

    def stages(self, name: str) -> dict[str, Stage]: ...
    def proved(self, name: str, node: str, stage: str, text: str = "") -> None:
        """Um fato: `sample test` ou `real test` passou, para a pasta como está agora."""

    def state(self, name: str) -> Doc | None:
        """{"state", "text", "said"} da sessão deste pipeline."""

    def heard(self, session: str, state: Doc) -> None:
        """A ponte trouxe um `session/<id>` novo."""

    def worker(self, name: str, app: str, *, agent: str, brief: str) -> None: ...
    def claim(self, name: str, node: str, stage: str, text: str) -> None:
        """O que só o agente sabe: `docs` (lendo a documentação) ou `failed`."""

    def made(self, name: str, app: str) -> None:
        """O Racky acabou de criar `connectors/<app>/`."""

    def news(self, name: str, *, all: bool = False) -> list[str]:
        """O que a pessoa fez na tela desde o último comando, uma frase cada: chamar é o sinal de vida do agente. `all`: desde o começo, sem marcar nada e
        sem as respostas, que `show` põe ao lado das perguntas."""

    def digest(self, name: str) -> str:
        """O resumo da pasta como está agora, sem `tests/`: um teste e um plano valem para ele."""

    def commit(self, name: str, why: str) -> None:
        """Guarda a pasta no repositório do Racky. Fora dele, não faz nada."""


class SignIns(Protocol):
    """`signin.py`. Cada login em andamento é um `SignInDoc`."""

    def missing(self, name: str) -> list[Missing]:
        """Barato: roda a cada foto."""

    def over(self, name: str, connection: str) -> None:
        """O site não reconhece mais quem entrou: `connect` volta a pedir."""

    def begin(self, who: Who, *, pipeline: str = "", node: str = "", connection: str = "", provider: str = "", place: str = "") -> str:
        """Devolve o id. O mesmo pedido em andamento devolve o mesmo. De um agente só cria o aviso; quem abre o navegador é o clique da pessoa."""

    def document(self, id: str) -> Doc | None: ...
    def step(self, id: str, body: Doc, who: Who) -> Doc: ...

    def secrets(self, name: str, place: str) -> dict[str, dict[str, Any]]:
        """Os documentos para `Deployer.create`: cópia do que não troca de token, login próprio do que troca. `Problem` se faltar um."""

    def allow(self, name: str, connection: str) -> None:
        """A pessoa deixou este pipeline usar uma conexão que já existe."""

    def gone(self, name: str) -> None:
        """Nada mais existe deste pipeline: o que ele podia usar deixa de valer para o próximo com este nome."""


class Connections(Protocol):
    """`connections.py`. O que já está ligado: `connections.json`, sem segredo."""

    def saved(self) -> list[Doc]:
        """[{"id", "provider", "app", "account", "scopes", "at", "for": [{"pipeline", "app", "hosts"}], "places": [{"place", "pipeline"}]}], e o que
        `signin.py` precisa sem abrir o cofre. `places`: as nuvens que têm uma cópia ou um login próprio, e de que pipeline. Não mude: é de todos."""

    def save(self, id: str, about: Doc) -> None: ...
    def fresh(self, place: str) -> None:
        """A pessoa acabou de entrar nesta nuvem: o que se sabia dela não vale mais."""

    def document(self) -> Doc: ...
    def do(self, id: str, args: Doc, who: Who) -> Doc: ...


class Chat(Protocol):
    """`chat.py`. O que é do app e a página espelha: conversa, sessões, computadores."""

    def talk(self, session: str) -> list[Doc]:
        """As últimas falas, da memória: [{"id", "who": "user"|"agent", "text", "at"}], a mais antiga primeiro."""

    def document(self, topic: str, query: Mapping[str, str]) -> Doc | None:
        """`chat/<id>`, `sessions` e `computers`, já com `rev`. Quando o app muda um deles, `heard` mesmo o publica no `hub`."""

    def send(self, session: str, text: str) -> Doc: ...
    def stop(self, session: str) -> Doc: ...
    def picture(self, computer: str) -> tuple[str, bytes] | None: ...
    def heard(self, topic: str, doc: Doc) -> None:
        """A ponte trouxe um documento novo."""


class Apps(Protocol):
    """`apps.py`. A biblioteca e os conectores de um pipeline."""

    def logo(self, name: str, dark: bool) -> bytes | None:
        """`shopify`, ou `customer-360/carrier_portal` para o que está na pasta."""

    def library(self) -> Doc: ...
    def add(self, name: str, kind: str, after: str, words: str) -> Doc: ...
    def new(self) -> Doc:
        """A folha "New pipeline"."""

    def about(self, words: str, name: str) -> str:
        """`racky pipeline apps`."""

    def make(self, name: str, app: str, site: str) -> str:
        """`racky pipeline connector new`: cria a pasta e diz o que fazer com ela."""

    def drop(self, name: str, app: str) -> str: ...
    def bring(self, name: str, app: str, address: str) -> Doc:
        """`racky pipeline logo`. Demora: chame dentro de um `Job`."""

    def found(self, name: str, those: Iterable[Connector]) -> list[Connector]:
        """Os sites que a pessoa citou: entram na tela já, e o logo de cada um vem atrás. Devolve os que ainda não estavam."""


class Actions(Protocol):
    """`actions.py`. A tabela de `06`, "Ações": confere quem pode e chama a peça certa."""

    def do(self, name: str, id: str, args: Doc, who: Who) -> Doc: ...


class Cli(Protocol):
    """`cli.py`."""

    def due(self, name: str) -> str:
        """O que o agente ainda tem a fazer sem a pessoa, ou ""."""

    def run(self, args: Sequence[str], cwd: str, terminal: str, who: Who) -> Doc:
        """{"out", "err", "code"}. Nunca lança por culpa de quem chamou."""


@dataclass
class Parts:
    """Onde tudo se encontra. Quem monta é `service.py`; nos testes, `tests/helpers_control.py`."""

    home: Path                                                  # $RACKY_HOME/pipelines
    store: Store
    work: Path                                                  # ~/Racky/pipelines: o repositório onde nascem as pastas
    hub: Hub = field(default_factory=Hub)
    jobs: Jobs = field(default_factory=Jobs)
    dev: Dev = field(default_factory=Dev)
    now: Callable[[], float] = time.time
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("racky.control"))
    version: str = ""
    gate: Gate | None = None                                    # para a tela Connections contar e fechar as páginas abertas
    screens: Callable[[str], None] = lambda name: None          # `service.py`: refaz as telas abertas deste pipeline ("" = todas). Só a vigia chama

    bridge: Bridge = field(init=False)
    vault: Vault = field(init=False)
    watch: Watch = field(init=False)
    approvals: Approvals = field(init=False)
    plans: Plans = field(init=False)
    changes: Changes = field(init=False)
    harness: Harness = field(init=False)
    computers: Computers = field(init=False)
    fix: Fix = field(init=False)
    agents: Agents = field(init=False)
    signin: SignIns = field(init=False)
    connections: Connections = field(init=False)
    chat: Chat = field(init=False)
    apps: Apps = field(init=False)
    actions: Actions = field(init=False)
    cli: Cli = field(init=False)


PIECES: dict[str, type] = {"bridge": Bridge, "vault": Vault, "watch": Watch, "approvals": Approvals, "plans": Plans, "changes": Changes, "harness": Harness, "computers": Computers, "fix": Fix, "agents": Agents,
                           "signin": SignIns, "connections": Connections, "chat": Chat, "apps": Apps, "actions": Actions, "cli": Cli}

__all__ = ["PIECES", "Actions", "Agents", "Approvals", "Apps", "Bridge", "Changes", "Chat", "Cli", "Computers", "Connections", "Dev", "Doc", "Files", "Fix", "Harness", "Missing", "Parts", "Plan", "Plans",
           "Reader", "Report", "Rows", "SignIns", "Stage", "Vault", "Watch"]
