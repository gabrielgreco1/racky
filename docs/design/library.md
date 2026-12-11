# Library nova (fase 1: estudo e desenho)

Pedido do dono (dez/2026): a Library está feia e lenta; a mesma skill usada no Codex, no Claude Code e no Cursor aparece duas,
três vezes e tem que virar uma só; quer um lar de skills do Racky do jeito da página de Agentes; memória dos agentes, e skills e
agentes que melhoram sozinhos. Este documento é o estudo, as decisões e o plano da fase 2. O protótipo clicável está em
`docs/design/library.html` (abrir no navegador; os botões de estado ficam abaixo da janela, ou use `#library`, `#differ`,
`#install`, `#search`, `#empty`, `#skill`, `#improve`, `#suggestions`, `#agent`, `#agents` no fim do endereço). Todos os nomes de
skills e agentes do protótipo são inventados.

## 1. Estudo

### 1.1 Duplicação num Mac de verdade (11/12/2026, só leitura)

Pastas que existem nesta máquina e o que tem em cada uma:

| Pasta | Itens | Observação |
|---|---|---|
| `~/.claude/skills` | 25 skills + 2 `.zip` | pastas reais |
| `~/.agents/skills` | 22 | pastas reais; `~/.agents/.skill-lock.json` diz que as 22 vieram do GitHub pelo CLI `skills` (com origem e hash da pasta) |
| `~/.cursor/skills` | 22 | todas symlinks para `~/.claude/skills` |
| `~/.config/opencode/skills` | 22 | todas symlinks para `~/.claude/skills` |
| `~/.cursor/skills-cursor` | 25 | skills que o próprio Cursor traz (pasta reservada) |
| `~/.codex/skills` | 2 + `.system` com 5 | `~/.codex/skills` é legado; `.system` são as do Codex |
| plugin do Claude Code instalado | 4 | `installed_plugins.json`; os clones de marketplace têm mais 62 que não estão instalados |
| `~/.claude/agents` | 21 `.md` | nenhum agente em `~/.codex/agents`, `~/.cursor/agents` ou OpenCode |
| `~/Racky/skills`, `~/Racky/agents` | 0 | o app não está instalado aqui |
| Projetos (`.claude/`, `.agents/`, `.cursor/`, `.opencode/`) | 0 | nenhum repositório desta máquina tem skills próprias |

Contagem por identidade (nome do frontmatter, senão o da pasta):

- 122 linhas de skill em 7 pastas para **56 skills distintas** (2,18 linhas por skill). 22 skills existem em 4 lugares; 34 em um só.
- Das 22 repetidas: as 22 têm **pastas idênticas byte a byte** (árvore inteira, 4.433 arquivos com hash). Nenhuma com só o
  frontmatter diferente, nenhuma com diferença de espaço, nenhuma editada numa cópia, nenhum nome igual com conteúdo diferente.
  O padrão real é: uma cópia física em `~/.claude/skills`, outra cópia física igual em `~/.agents/skills` e dois symlinks.
  As 78 pastas físicas viram 56 skills.
- Em 1 skill o `name` do frontmatter difere do nome da pasta (a identidade tem que usar o frontmatter).
- 2 nomes de agente também são nomes de skill (não juntar agente com skill).
- O que a Library atual mostra hoje: 76 linhas (55 skills, 21 agentes); **24 nomes de skill aparecem duas vezes**
  (`mergedByName` só junta agentes). Ela não lê Cursor nem OpenCode; se lesse do mesmo jeito, seriam 122 linhas.
- O problema também existe dentro das ferramentas: o Cursor lê `~/.claude/skills`, `~/.agents/skills` e `~/.cursor/skills`, e o
  OpenCode lê `~/.claude/skills`, `~/.agents/skills` e `~/.config/opencode/skills`. Cada uma dessas 22 skills chega 3 vezes a
  cada uma delas. A Library deve mostrar isso e oferecer arrumar.

Onde cada ferramenta procura skills (documentação de dez/2026): Claude Code só `~/.claude/skills`, `.claude/skills` do projeto e
plugins; Codex `~/.agents/skills` e `.agents/skills` do diretório até a raiz do repo (`~/.codex/skills` só por compatibilidade);
Cursor `~/.cursor/skills`, `.cursor/skills`, `.agents/skills` e também `~/.claude/skills`, `~/.codex/skills`; OpenCode
`~/.config/opencode/skills`, `.opencode/skills` e também `~/.claude/skills`, `~/.agents/skills`. Gemini CLI e outros leem
`~/.agents/skills`. Isso vira uma tabela no código (seção 4) e decide os logos de cada linha: o logo aceso quer dizer "essa
ferramenta carrega a skill", não "existe uma pasta dela lá".

### 1.2 Desempenho

Medido com um harness descartável fora do pacote (cópia de `CatalogScanner`, `Frontmatter` e `LibraryEntry` compilada com
`-O`), nas pastas reais, com a máquina carregada (load 17 a 23, três agentes compilando):

| O quê | Tempo |
|---|---|
| `CatalogScanner.scan` (76 linhas, lê frontmatter e faz SHA-256 do arquivo principal) | 40 a 130 ms, mediana ~60 ms |
| Trabalho da lista por tecla, busca vazia, 55 skills | 1,3 a 21 ms |
| Mesma coisa com busca "re" (53 resultados) | 47 a 83 ms |
| Com Cursor e OpenCode lidos do jeito atual (124 linhas), busca "re" | 300 a 385 ms |
| Biblioteca 5x maior (620 linhas), busca vazia | 250 a 300 ms |
| Layout do maior `SKILL.md` daqui (65 KB) em texto mono de 720 pt | 22 a 47 ms, fora o custo do `Text` do SwiftUI |

A varredura em si não é o problema. O que deixa lento, lendo o código:

1. **Lista quadrática a cada render.** `visibleItems` é uma propriedade calculada (filtra, baixa caixa de nome, descrição e
   rótulo de fonte de cada item, depois `mergedByName`). A view chama uma vez para a lista e mais uma **por linha** em
   `duplicateFolder`; `setQuery` chama mais duas; `presentCategories` recalcula `counts` sete vezes. Com busca, cada tecla
   baixa caixa de dezenas de milhares de strings no main actor. É isso que cresce para 300 ms com 124 itens.
2. **Revarredura ao abrir.** `.task { reload() }` → `loadRows` → `setProjectRoots` → `refresh()` completo (varre tudo, SHA-256,
   transação de reconciliação no SQLite, relê a tabela inteira, refaz a lista de watchers) toda vez que a página aparece.
   Cada mudança vista pelo watch faz `refresh()` e depois `library.reload()`, que chama `setProjectRoots` e varre **de novo**.
3. **Watch largo demais.** Observa `~/.claude` e `~/.codex` inteiros (mudam a cada poucos minutos com histórico, locks e logs
   dos CLIs) e um kqueue por pasta de skill (~60 descritores hoje, mais de 100 com Cursor e OpenCode).
4. **Seleção pisca e trava.** `select` zera o preview (aparece "Loading…" mesmo para um arquivo de 2 KB), lê até 200 KB,
   enumera até 200 arquivos da pasta e põe o corpo inteiro num único `Text` monoespaçado com seleção, animado por
   `.animation(value: selectedID)`. Com 65 KB isso é o soluço que se sente.
5. **Trabalho repetido em outros lugares.** `AgentsController.reload` faz `AgentImporter.discover` (relê todos os agentes por
   inteiro); `rackyAgents()` chama `SkillStore.list()` no main actor, lendo cada `SKILL.md` inteiro a cada reload.
6. **Transcripts são grandes.** 1.259 transcripts do Claude nos últimos 30 dias, 7,2 GB. Qualquer recurso que leia sessões
   (uso de skills, auto-melhoria) tem que ser incremental, por sessão do Racky e por deslocamento salvo, nunca "relê tudo".

### 1.3 O que pegar de outras ferramentas

- **Claude Code** (skills e marketplace de plugins): a `description` é o gatilho; a gente mostra ela como "When it activates",
  separada das instruções. Plugins entram como grupo próprio, só leitura.
- **CLI `skills` e skills.sh**: arquivo de lock com origem e hash da pasta. Lendo o lock dá para dizer "installed from
  owner/repo on GitHub" e, depois, "há versão nova".
- **Cursor Rules**: tipos de ativação explícitos (sempre, automático, manual). Inspirou a linha de ativação e o "turn it on for
  one session" do Racky.
- **Raycast**: lista com teclado primeiro, busca que filtra a cada tecla, detalhe à direita, atalhos no rodapé.
- **Linear**: grupos com contagem, um ponto só quando algo pede ação, pouca cor.
- **Página de Agentes do Racky**: duas colunas, blocos com rótulo pequeno, edição no lugar, criar com o Claude ao lado do
  rascunho. A skill copia esse desenho.

## 2. Decisões de desenho

### 2.1 Onde mora

- **A Library continua uma página do centro, com a estrutura da página de Agentes**: lista de 384 pt à esquerda, a página do item
  à direita. Não vira painel lateral (o detalhe precisa de largura para instruções renderizadas, cópias e diff) e não se funde com
  a seção Agents (skills e agentes são coisas diferentes; 60 skills na barra afogariam os agentes).
- **As skills do Racky ganham uma seção "Skills" na barra, logo abaixo de "Agents"**, igual a ela: recolhível, com `+` que cria
  com o Claude, glifo, ponto azul quando há sugestão. Clicar abre a página da skill em tela cheia (mesma view da Library).
  Na barra só entram as do Racky; o resto fica na Library.
- **Profiles sai da Library** e fica só em Settings › Agents, onde já é editado (`Edit Profiles…` já abre lá).
- O cabeçalho tem `Skills | Agents` com contagem, `Suggestions` (contagem azul, só aparece com algo esperando) e `New Skill`.

### 2.2 Uma linha por skill: regra de identidade

1. **Chave**: tipo + nome do frontmatter (`name`; sem ele, o nome da pasta ou do arquivo), em minúsculas. Plugins mantêm o
   prefixo (`plugin:nome`) e só se juntam a outra cópia se o conteúdo for idêntico. Skills que as ferramentas trazem
   (`~/.cursor/skills-cursor`, `~/.codex/skills/.system`) ficam em grupos próprios, fechados.
2. **Cópias**: cada caminho encontrado, resolvido com `realpath`. Symlinks que apontam para a mesma pasta são a mesma cópia
   ("linked"). Para cada cópia física: hash da árvore (todos os arquivos não ocultos), hash do corpo do `SKILL.md` sem
   frontmatter e com fim de linha e espaço final normalizados, e hash do frontmatter já interpretado.
3. **Estado** do item:
   - `inSync`: árvores iguais (ou a mesma pasta). Nada a mostrar além das cópias.
   - `metaDiffers`: corpo igual, frontmatter ou arquivos de apoio diferentes, ou só espaço. Continua um item, sem ponto azul;
     a diferença aparece no bloco "Installed in".
   - `differs`: corpo diferente e 50% ou mais das linhas em comum. Um item, **ponto azul**, banner, diff e escolha.
   - `clash`: menos de 50% em comum. São duas skills que brigam pelo nome: duas linhas, cada uma com a ferramenta no rótulo, e
     um aviso de que as ferramentas que leem as duas pastas vão escolher uma pela ordem delas.
4. **Cópia principal** (a que a página mostra): a do Racky, se houver; senão a que o usuário escolheu; senão a mais nova por
   `mtime`; empate: `~/.agents` > `~/.claude` > o resto.
5. **Alcance**: para cada ferramenta, o item está "instalado" se alguma cópia está numa pasta que ela lê (tabela da 1.1). Quando
   uma ferramenta lê mais de uma cópia, a linha dela diz "Sees 3 copies" com `Fix` (manter uma e tirar os links extras).
6. **Agentes**: mesma chave por nome. Formatos diferentes (`.md` do Claude, `.toml` do Codex) são comparados pelos campos
   interpretados (descrição e instruções normalizadas). O agente do Racky com o mesmo nome é a cópia principal.

### 2.3 Escrever nas pastas das ferramentas (mudança de princípio)

Hoje o catálogo nunca escreve em `~/.claude`, `~/.agents`, `~/.codex`. O pedido ("instalar onde falta", "sincronizar") exige
escrever. Regras:

- Só com um clique explícito, numa folha que mostra o caminho exato. Nada em segundo plano, nada por sugestão automática.
- Padrão é **link** para a cópia que já existe (uma edição vale nas duas); "cópia separada" é opção. Para Codex, Cursor,
  OpenCode e Gemini o destino é `~/.agents/skills` (todos leem); para o Claude Code, `~/.claude/skills`.
- Antes de substituir qualquer coisa, a versão antiga vai para `~/Racky/library/backups/<data>/<caminho>`; a troca entra no
  histórico com Undo.
- Nunca escreve em pasta de plugin, de marketplace, nem nas pastas reservadas das ferramentas (`skills-cursor`, `.system`).
- Skill que veio do CLI `skills` (está no lock): avisar que `npx skills update` pode sobrescrever; sugerir "Adopt into Racky".
- Verificar na fase 2, com cada CLI, que symlink de pasta de skill é seguido (o scanner atual já segue). Se algum não seguir,
  aquela ferramenta recebe cópia e o Racky acompanha o hash.

### 2.4 Página da skill (o lar de skills do Racky)

Mesma estrutura da página do agente (protótipo `#skill`):

- **Identidade**: glifo de 24 traços sobre um quadrado de cor neutra sorteada pelo nome (sem degradê), nome, descrição, linha
  de meta (versão, onde vale, quantas sessões usaram no mês).
- **When it activates**: a `description`, mostrada como frase, com a dica de que ela decide quando a skill entra.
- **Instructions**: o `SKILL.md` renderizado (títulos, listas, código, código inline), não o arquivo cru. `Edit` (⌘E) troca
  para o editor mono no lugar; grava com pausa como os campos do agente.
- **Used by**: agentes que listam a skill, com `+ Add to agent` (grava no agente).
- **Goes with it**: `references/`, `examples/`, `scripts/` (scripts com aviso "runs commands"), `add file`.
- **Outside Racky**: instalar a skill do Racky em `~/.agents/skills` ou `~/.claude/skills` para valer fora do Racky.
- **History**: versões com autor (você, sugestão aceita, sincronização) e Restore.
- Topo: banner da sugestão pendente, quando houver.
- `Improve with Claude` abre a mesma tela de criar (protótipo `#improve`): conversa à esquerda, rascunho à direita com as
  mudanças marcadas (verde entra, vermelho sai); salvar gera versão nova.
- Para uma skill instalada (não do Racky) a página é a mesma, só leitura, com `Adopt into Racky`: copia para `~/Racky/skills`,
  guarda a origem, e oferece trocar as cópias das ferramentas por links para a do Racky.

### 2.5 Navegar e buscar

- Grupos: **Racky** (com "N agents" no lugar dos logos), **Installed in your tools**, **Plugins**, **This project** (só quando a
  sessão em foco tem skills de projeto), **Built into Cursor** e **Built into Codex** fechados.
- Fichas de filtro: All, Racky, um logo por ferramenta, `Differ` (com ponto azul quando > 0).
- Busca filtra a cada tecla em nome, descrição e instruções (e memória dos agentes na aba Agents), com o trecho que casou e
  grupos "Names" / "Descriptions and instructions" / "Agents" (protótipo `#search`).
- Teclado: ⌘F foca a busca, ↑↓ movem, ↩ abre, ⌘↩ liga na sessão em foco, ⌘E edita, esc limpa. O rodapé da lista mostra isso.
- Vazio com busca: diz onde procurou e oferece "Create '<texto>' with Claude" (`#empty`). Primeira vez sem nada: uma frase
  sobre o que é uma skill e os dois botões (criar com o Claude, importar um `.md`).
- Arrastar uma linha para a sessão ou para o campo de mensagem continua (agentes e skills).

### 2.6 Memória dos agentes

A memória continua sendo do agente e continua na página dele (`AgentMemoryStore`, FTS5, `racky memory`). Muda:

- Cada entrada mostra a **origem** (tarefa N, você, nota do Hand Back, sugestão aceita) e pode ser **fixada** (fixadas sempre
  entram no índice do prompt; as outras vêm por busca, como hoje).
- **Move to <skill>**: quando a lição é de procedimento ("a API limita página a 200"), ela vira uma sugestão de mudança na
  skill certa, com diff; aceita, a entrada fica marcada como movida. Assim todo agente que usa a skill aprende junto, e a
  memória não vira um segundo `SKILL.md` escondido.
- Na Library › Agents, os agentes do Racky mostram quantas memórias têm; a busca da aba procura também na memória.
- Fora de escopo agora: as memórias nativas do Claude Code (`~/.claude/projects/*/memory`, 31 projetos aqui) e do Codex. Uma
  versão futura pode mostrá-las só leitura na página do projeto.

### 2.7 Auto-melhoria de skills e agentes

**Sinais que o Racky já tem ou consegue ter barato:**

| Sinal | De onde | Fase |
|---|---|---|
| Skills usadas na sessão | `tool_use` com `name: "Skill"` nos transcripts do Claude (36 chamadas em 400 sessões recentes daqui); skills que o Racky injeta no lançamento | v1 |
| Pergunta repetida ao usuário | turno do agente que termina em pergunta + resposta do usuário, a mesma em sessões diferentes | v1 |
| Take Over e nota do Hand Back | `ComputerViewerModel.handBack(note:)` e o diário do computador | v1 |
| Entradas novas de memória | `racky memory add` durante a tarefa | v1 |
| Avaliação explícita | novo: "Good / Not good" e uma linha no cartão de fim de sessão | v1 |
| Edições suas depois do agente | diff no worktree da sessão nos arquivos que o agente escreveu, até 30 min depois do fim | depois |
| Falhas | validador de resultado, smoke, erro de ferramenta, sessão interrompida, veredito do orquestrador (backlog 18 b) | depois |

**Quando:** com o modo "After each session" (padrão para agentes e skills do Racky), 10 minutos depois de uma sessão que usou
um agente ou skill do Racky ficar parada. Antes de chamar qualquer modelo, um filtro sem LLM: só segue se houver pelo menos um
sinal acima; senão registra "no signals" de graça. No máximo uma execução por alvo por dia. "When I ask" só roda pelo
`Improve with Claude`; "Off" desliga.

**Como:** o mesmo caminho que criar agente/skill já usa (`claude -p`, `AgentAuthoring`), com modelo de custo médio (Sonnet);
se o usuário não tiver Claude, `codex exec` ou `opencode run`. Entrada: o texto atual da skill ou das instruções do agente,
só os trechos de transcript ao redor de cada sinal (teto de 8k tokens), as sugestões recusadas antes (com o motivo) e as regras
do protocolo de autoria. Saída em JSON: `change`, `reason`, `evidence[] {session, quote}`, `patch` (diff unificado contra o
hash base), `memoryMoves[]`. O Racky valida: o patch aplica no hash base, não apaga mais de 30% do texto, não mexe no `name`,
não contém segredo do cofre. Custo estimado: 6 a 10k tokens de entrada e até 1k de saída, US$ 0,02 a 0,05 por execução;
teto semanal configurável (padrão US$ 1), mostrado no rodapé de Suggestions. Pelo CLI, conta no plano do usuário.

**Como chega:** ponto azul no agente ou skill da barra, contagem azul em `Suggestions` no cabeçalho da Library, banner na
página. Não vai para o Inbox (não é urgente). A revisão (`#suggestions`) mostra o motivo, as provas (sessão, citação, data), o
diff, quem propôs, tokens e custo. `Accept` grava versão nova; `Edit, then Accept` abre o rascunho; `Reject…` pede uma linha
de motivo, guardada para não repetir a ideia. Se o texto mudou depois, a sugestão fica "stale" e pode ser refeita. **Nada muda
sozinho**; tudo fica no histórico com Restore.

**v1 realista:** `Improve with Claude` sob demanda para skills e agentes do Racky; sugestões depois da sessão só para itens do
Racky, com os sinais marcados v1; aceitar, editar, recusar, histórico e undo; teto de gasto. **Depois:** sinais de edição e
falha; sugestões para skills instaladas (como PR para o repositório de origem quando houver lock); testar a mudança
reexecutando uma tarefa antiga num computador com a versão velha e a nova antes de sugerir; mover memória para skill
automaticamente quando o mesmo aprendizado aparece em dois agentes.

### 2.8 Metas de desempenho (a fase 2 tem que cumprir)

| Medida | Meta |
|---|---|
| Abrir a Library (lista visível) | ≤ 100 ms a partir do índice; nenhuma varredura ao abrir |
| Primeira varredura no lançamento | em segundo plano, ≤ 150 ms para esta máquina; a lista aparece com o índice salvo antes |
| Revarredura | incremental por `(caminho, mtime, tamanho)`: só refaz hash do que mudou; uma varredura por evento, nunca duas |
| Busca por tecla | ≤ 8 ms para 1.000 itens em nomes e descrições (chave em minúsculas pré-calculada, uma passada, sem O(n²)); instruções via FTS5 no banco, assíncrona, ≤ 30 ms |
| Selecionar | página em ≤ 50 ms; o item anterior fica até o novo estar pronto (sem "Loading…" abaixo de 150 ms); cache das últimas 16 páginas |
| Renderizar instruções | por blocos, preguiçoso; acima de 64 KB mostra o começo e "Show all" |
| Memória residente da Library | ≤ 15 MB com 1.000 itens; só o corpo do item aberto fica em memória |
| Watch | um stream FSEvents para as pastas de skill e agente (não `~/.claude` e `~/.codex` inteiros); debounce de 1 s |
| Auto-melhoria | transcripts lidos por deslocamento salvo, só das sessões do Racky; nada roda com o filtro sem sinal |

### 2.9 Mudanças no modelo de dados

- `catalog_item` (uma linha por cópia, como hoje) ganha colunas anuláveis: `real_path`, `size`, `tree_hash`, `body_hash`,
  `meta_hash`, `provenance_json` (do lock: origem, URL, hash).
- Nova `library_choice`: `entity_key` (tipo:nome), `chosen_copy_id`, `updated_at` (qual cópia vence quando o usuário escolhe).
- Nova `library_change`: `id`, `entity_key`, `kind` (install, sync, edit, adopt, suggestion, undo), `paths_json`,
  `backup_path`, `before_hash`, `after_hash`, `author` (user, claude), `created_at`.
- Nova `improvement_suggestion`: `id`, `target_kind` (skill, agent), `target_name`, `base_hash`, `patch`, `reason`,
  `evidence_json`, `memory_moves_json`, `status` (waiting, accepted, rejected, stale, no_signals), `reject_note`, `cli`, `model`,
  `tokens_in`, `tokens_out`, `cost_usd`, `created_at`, `decided_at`.
- Nova `transcript_cursor`: `path`, `offset`, `session_id`, `updated_at`; e `skill_usage`: `skill`, `session_id`, `at`.
- `~/Racky/skills/<nome>/`: `skill.json` (glifo, versão, origem se adotada, modo de melhoria) e `.versions/<n>/` com a pasta de
  cada versão. `~/Racky/agents/<nome>/.versions/<n>/agent.md` para o histórico dos agentes.
- `AgentMemoryStore` (schema 2): colunas `pinned`, `source`, `session_id`, `moved_to` (com `ALTER TABLE ADD COLUMN`, padrão
  que não quebra o `racky memory` antigo).
- `LibraryClient` ganha `.cursor`.

## 3. O que não muda

Ligar um item numa sessão (`SessionActivationStore`, plugin gerado no lançamento), a aba Context do painel direito, o "Insert
in Prompt" e a paleta continuam como estão; só passam a receber um item por skill em vez de um por pasta.

## 4. Plano da fase 2

Quatro entregas, cada uma pode ir para a main sozinha. Tamanhos em linhas de Swift novas ou trocadas, sem contar testes.

### Passo 1: uma skill por linha e Library rápida (~900 linhas + ~600 de teste; 2 a 3 dias)

- `RackyCore/Catalog/CatalogScanner.swift`: novas fontes (`~/.cursor/skills`, `~/.cursor/agents`, `~/.config/opencode/skills`,
  `.cursor/skills` e `.opencode/skills` de projeto, `~/.cursor/skills-cursor` e `~/.codex/skills/.system` como "built in");
  `realpath`; hashes de árvore, corpo e meta (árvore limitada: acima de 2 MB usa tamanho + mtime); reaproveita o hash guardado
  quando `mtime` e tamanho não mudaram.
- Novo `RackyCore/Catalog/ToolReach.swift`: tabela de pastas que cada ferramenta lê; `reach(of: path) -> Set<LibraryClient>`.
- Novo `RackyCore/Catalog/SkillLock.swift`: lê `~/.agents/.skill-lock.json` (tolerante; só leitura).
- Novo `RackyCore/Library/LibraryIdentity.swift`: `LibraryItem { key, kind, name, copies: [LibraryCopy], state, primary,
  reach, provenance }`, `LibraryCopyState`, classificação com razão de linhas em comum (`CollectionDifference` por linha).
- `CatalogService`: `refresh` só quando a varredura muda algo ou as raízes mudam; `loadRows` não chama mais `setProjectRoots`
  ao abrir; watch por FSEvents só nas pastas de skill e agente (novo `RackyPlatform/FSEventsWatcher.swift`, `// LOCK:` se
  precisar); a página recebe o diff em vez de recarregar tudo.
- `RackyStore`: migração com as colunas novas de `catalog_item`.
- `LibraryController`: `items` vira `[LibraryItem]`; `visibleItems` guardado e recalculado só quando `items`, busca ou filtro
  mudam; chave de busca pré-calculada; some o `duplicateFolder`; o preview anterior fica até o novo chegar; cache de 16.
  `rackyAgents` passa a vir de um `SkillStore.list()` feito fora do main actor.
- Testes: `CatalogScannerTests` (Cursor, OpenCode, symlink, cópia real, `.system`, nome do frontmatter diferente da pasta);
  `LibraryIdentityTests` (inSync, metaDiffers, espaço, differs, clash, symlink que vira uma cópia, agente `.md` × `.toml`);
  `ToolReachTests`; teste de tempo com 1.000 itens sintéticos (agrupar + filtrar ≤ 8 ms em release, com folga no debug);
  snapshots `LibraryUITests` atualizados. Tudo em `RACKY_HOME`/home temporário; nenhum teste lê o home de verdade.

### Passo 2: página nova e lar de skills (~2.000 linhas + ~800 de teste; 5 a 7 dias)

- `RackyUI/Library/LibraryViews.swift` reescrito: cabeçalho, grupos, fichas, teclado, rodapé de atalhos; detalhe vira
  `SkillPageView` (novo arquivo, usado pela Library e pela barra). Aba Profiles sai (`library.setSection` aceita só
  skills|agents; regenerar `docs/automation-ids.md` com `scripts/gen-automation-ids.py`).
- Novo `RackyDesignSystem/MarkdownBlocksView.swift`: divide o markdown em blocos e renderiza cada um com
  `AttributedString(markdown:)` e estilos `DS.*`, em `LazyVStack`.
- Novo `RackyUI/Skills/SkillsController.swift` e `SkillsActions.swift` (`skills.open`, `skills.create`, `skills.delete`,
  `skills.setField`, `skills.setGlyph`, `skills.addFile`, `skills.removeFile`, `skills.addToAgent`, `skills.restoreVersion`),
  seguindo `AgentsController`. Seção Skills na barra (`Sidebar*`), com `+` abrindo `AgentCreateController` no modo skill.
- `RackyCore/Agents/SkillStore.swift`: `update`, versões em `.versions/`, `skill.json`, lista de arquivos, glifo.
- Novo `RackyCore/Library/LibraryInstaller.swift`: instalar (link ou cópia), escolher cópia vencedora, `Fix` de cópias
  extras, adotar no Racky, backup em `~/Racky/library/backups`, registro em `library_change`, undo. Recusa qualquer destino
  fora da tabela de pastas conhecidas e qualquer pasta de plugin ou reservada. `FileManager` só aqui (RackyCore), nunca na UI.
- Folhas de confirmação com o caminho exato; strings no `Localizable.xcstrings`; botões pelo `ActionRegistry`.
- Testes: `LibraryInstallerTests` em home temporário (link, cópia, backup, undo, destino proibido, symlink quebrado),
  `SkillStoreVersionTests`, navegação por teclado no controller, snapshots de cada estado do protótipo.

### Passo 3: memória coerente (~600 linhas + ~300 de teste; 2 dias)

- `RackyPlatform/AgentMemoryStore.swift`: schema 2 (`pinned`, `source`, `session_id`, `moved_to`) com migração no `init`.
- `racky memory add --source`; o índice do prompt (`RackyAgentLaunch`, `AgentCLIGenerator`) põe as fixadas primeiro.
- `AgentPageView`: bloco de memória com fixar, origem, filtros e "Move to <skill>" (gera uma sugestão do passo 4; até lá, abre
  o editor da skill com o texto pronto para colar).
- Testes: migração de um banco do schema 1, índice com fixadas, mover para skill.

### Passo 4: auto-melhoria (~1.800 linhas + ~900 de teste; 5 a 7 dias)

- Novo `RackyCore/Improve/`: `ImprovementSignals.swift` (lê transcripts de uma sessão do Racky por deslocamento, reaproveitando
  `JSONLReader` e `TranscriptParsers`; extrai uso de skill, perguntas repetidas, notas do Hand Back, memória nova, avaliação),
  `ImprovementRunner.swift` (monta o prompt, roda `claude -p` pelo mesmo runner de `AgentAuthoring`, lê o JSON, valida o patch),
  `ImprovementBudget.swift` (teto semanal), `SuggestionStore` em `RackyStore+Improve.swift` com a migração.
- Gatilho: fim de sessão (o redutor de hooks já sabe quando a sessão para) + 10 min parado; fila de um por vez, prioridade
  baixa, cancelada se o app fechar.
- UI: vista Suggestions na Library, banner nas páginas, ponto na barra; "Good / Not good" no cartão de fim de sessão;
  Settings › Library (modo padrão, teto, CLI e modelo).
- Testes: extração com transcripts sintéticos (sem dados reais), runner com CLI falso, validação (base velha, apagar demais,
  segredo, mexer no nome), aceitar/recusar/undo, teto de gasto.

Total estimado: ~5.300 linhas de Swift e ~2.600 de teste, 14 a 19 dias de um agente, com o passo 1 entregando sozinho o que
mais incomoda hoje (duplicatas e lentidão).
