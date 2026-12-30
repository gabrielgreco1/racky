# Conserto com o Mac fechado (`racky/repair/`)

O pipeline roda na nuvem da pessoa. Quando algo quebra com o Mac fechado, a própria nuvem chama o Claude, prova o conserto e, se ela deixou, aplica. Com o app aberto quem conserta é o serviço
(`06-servico.md`, "Conserto"). As regras do que é um conserto honesto são as mesmas, no mesmo arquivo: `racky/repair/locks.py`.

**Escrito e testado com um modelo de mentira e nuvens de mentira; ainda não rodou numa nuvem de verdade.** O motor (`racky/engine/heal.py`), o pensador (`repair/think.py`), o juiz (`repair/verdict.py`), os dois papéis
(`racky/places/repair.py` e cada nuvem), os preços (`repair/prices.json`) e o que a pessoa vê (`control/away.py`, `control/fix.py`, `control/changes.py`).

Desligado até a pessoa pôr um teto por dia (`limits.repair_usd_per_day` acima de 0). Enquanto nada quebra não há nada ligado. No Azure as olhadas nas duas filas custam uns US$ 0,07 por mês.

## Três papéis, três identidades
| | Motor (a função que já existe) | Pensador (`@think`) | Juiz (`@judge`) |
|---|---|---|---|
| Chama o modelo | não | **sim, só ele** | não |
| Roda o código novo | só depois de aplicado | nunca | sim, num processo filho sem ambiente |
| Vê segredo, estado ou fila | sim | não | não |
| Lê | tudo do pipeline | `repair/in/`, `repair/verdict/`, `repair/tried/`, `code/`; no Google e no Azure também `boot/`, o código do próprio Racky | `repair/in/`, `repair/tried/`; no Google e no Azure também `boot/` |
| Grava | o do pipeline, menos `code/`, `boot/`, `racky/` e, de `repair/`, só `repair/in/` | cria em `repair/tried/`, `repair/done/` e `code/` | cria em `repair/verdict/` |
| Decide se vale | **sim** | não | não |

No Google e no Azure o pedido de cada execução fica em `repair/in/jobs/`. No Azure cada papel conta ali perto que começou e que acabou: `repair/tried/jobs/<pedido>.began.json` e `.ended.json` (o pensador),
`repair/verdict/jobs/…` (o juiz).

Quem lê texto de fora (o pensador) não executa nada. Quem executa código escrito pelo modelo (o juiz) não tem o que roubar. Quem troca o código (o motor) não lê texto do modelo como ordem.

## O caminho
```
repair/in/<id>.zip            o pacote que está rodando, mais evidence/ e REPAIR.md. Quem monta: o motor, com racky/repair/case.py
repair/tried/<id>/began       o pensador começou: o mesmo pedido entregue duas vezes acha isto e sai sem gastar
repair/tried/<id>/<n>.zip     só pipeline/ mudado e SAYS.md
repair/in/<id>/<n>.json       a recusa do próprio motor, com o mesmo formato e `ok` sempre falso
repair/verdict/<id>/<n>.json  {"ok", "says", "report", "waits", "over", "base", "new"}        base e new = SHA-256 do pacote
repair/done/<id>.json         {"state": "tried"|"gave_up", "says", "usd", "tokens": {"in", "out", "cache_write", "cache_read"}, "rounds"}
```
`waits` = por que este só vale com um sim da pessoa; vazio quando pode entrar sozinho. `over` = nenhum outro código passaria: o pensador para de gastar. `<id>` é o `repair` da ficha: o incidente e o dia.

1. **Começa** (`racky/engine/heal.py`, chamado pelo relógio). Só o que código resolve (06, passo 1), só com `meta/app` parado há mais de 10 minutos, uma vez por assinatura por dia, no máximo 3 por dia, e se o gasto de
   hoje deixa. Um de cada vez por pipeline. `fix/<id>` com `put(ABSENT)`: dois relógios não começam dois. O app abriu no meio? Este termina, e o serviço espera por ele.
   Não começa para destino, banco, caixa de e-mail nem fonte que usa navegador: sem rede e sem login não há como prová-los. Esses esperam o Mac.
2. **Pensa.** O pensador começa com `REPAIR.md` como instrução e poucas ferramentas, todas presas em `pipeline/` e `evidence/`: `list`, `read`, `search`, `replace`, `write` (só em `pipeline/`), `test`, `give_up`. Não existe
   ferramenta de rede nem de terminal. `test` grava `tried/<id>/<n>.zip` e espera o veredito.
3. **Trava.** O motor vê a tentativa sem veredito. Primeiro as travas que não rodam nada (`locks.py`): `key`, `needed`, `auth`, conferência que some, módulo proibido. Recusou: o motor mesmo grava a recusa, com a frase.
   Passou: chama o juiz. Endereço novo e arquivo fora da parte que quebrou não são recusados: o conserto é provado e espera a pessoa.
4. **Prova.** O juiz não tem rede para os apps nem login. Fonte: toca de novo as respostas guardadas (`runs/<id>/<nó>/answers/`: as 3 últimas boas e as da corrida que falhou). As boas têm de dar as mesmas linhas de antes; as
   novas, linhas que passam nas conferências. Passo: as entradas da última corrida boa, os segurados e as amostras, no código velho e no novo. Depois as mesmas travas sobre as linhas.
5. **Até 6 voltas ou 20 minutos**, ou até o dinheiro do dia acabar: o que vier primeiro. O pensador lê o veredito e tenta de novo.
6. **Vale?** O motor confere o SHA-256 do que foi provado, passa as travas outra vez e:
   - `meta/auto_fix` ligado e o conserto dentro das condições do passo 6 do `06`: `swap.publish(by="Claude", why=…, instead_of=<base>)`, `release` do incidente, aviso "Fixed while your Mac was closed", com "Go back".
   - o motor nunca grava em `code/`: o código que roda não troca a si mesmo. Quem publica é o `@think`, que só roda código do Racky ("Publicar", abaixo). A nuvem recusou: `ready`, "only you can change the code in this account".
   - senão `fix/<id>` fica `ready`, com o motivo em `why`. O app abre, o serviço traz para `changes/` e a pessoa aprova como qualquer outro. O pipeline segue rodando o que dá, com os segurados guardados.
   - desistiu: a frase do porquê, e "Fix with Claude" para tentar com o Mac.
`fix/<id>` = `{"incident", "node", "state": "thinking"|"judging"|"ready"|"applied"|"gave_up", "at", "round", "base", "new", "says", "usd", "why", "jobs", "repair", "day"}`. `repair` = o nome dos arquivos em `repair/`; `day` = o
dia em que começou, no fuso do pipeline; `usd` = o que ele pode gastar enquanto anda, e o que custou de verdade depois.

## Publicar
O motor decide se entra sozinho (o veredito, as travas, `auto_fix` ligado e as outras condições do passo 6 do `06`) e só então chama
`place.jobs.start("@think", {"repair", "round", "usd": 0, "do": "publish", "base": "<versão que roda>"})`. Este trabalho curto não chama o modelo e não roda nada do pipeline. Do pedido só acredita em `base`, e confere sozinho:
- o veredito do `@judge` desta volta diz `ok`, e `waits` está vazio;
- o resumo do pacote é o que foi julgado, sobre `code/<base>.zip`;
- as travas (`locks.py`) passam de novo.

Então grava `code/<versão nova>.zip`, que ele cria e nunca troca, e `repair/tried/<id>/<n>.published.json` = `{"ok", "version", "why"}`. O motor lê esse arquivo, confere o pacote e as condições outra vez e faz a troca em `meta/code`, com
`instead_of`. `@think` não vê o estado, então quem confere `auto_fix` é o motor. Não respondeu: é chamado mais uma vez, e depois o conserto espera a pessoa.

As permissões da nuvem garantem isto, só com o teto acima de 0. Um arquivo que o `@think` ou o `@judge` criou, nenhum dos dois troca:
| | Cria | Lê |
|---|---|---|
| Motor | `repair/in/` | tudo de `repair/`, `code/` |
| `@think` | `repair/tried/`, `repair/done/`, `code/` | `repair/in/`, `repair/verdict/`, `repair/tried/`, `code/` |
| `@judge` | `repair/verdict/` | `repair/in/`, `repair/tried/` |

O motor nunca cria, muda nem apaga em `code/`, nas três nuvens. `meta/code` só o motor e o login da pessoa trocam: o `@think` e o `@judge` não veem o estado.
A recusa que o próprio motor escreve (uma trava, ou um juiz que morreu) fica em `repair/in/<id>/<n>.json`, sempre com `ok` falso: um `ok` verdadeiro ali é ignorado. Um sim só vem de `repair/verdict/`, e o serviço só lê veredito dali.

## O que a pessoa vê
| `fix/<id>` | Na tela |
|---|---|
| `thinking` `judging` | "Being fixed in the cloud" no selo, na caixa e na aba Fix, que diz se entra sozinho ou espera por ela. "Fix with Claude" some, e o serviço recusa começar outro |
| `ready` | igual a um conserto feito neste Mac: "Fix ready", notificação, a aba Fix com a diferença e o que foi provado, e em `warnings` cada motivo de ter esperado |
| `applied` | Needs You: "Fixed while your Mac was closed", com "See" e "Go back". A aba Fix, por último, mostra a diferença e "Go back" enquanto é ele que roda, por 7 dias |
| `gave_up` | "Claude tried in the cloud and could not fix it.", o porquê, e "Fix with Claude" |

O serviço não acredita em nada disso: abre `repair/tried/<repair>/<round>.zip` com os limites de `box.py`, monta o pacote sobre o que está rodando, exige o SHA-256 da ficha e passa `locks.py` outra vez. Nunca roda. O que não serve fica em
`service.log` e não aparece. O que a pessoa descartou não volta.

**Ela voltou de um que entrou sozinho.** O serviço grava o não em `meta/auto_fix`, no campo `asks` (`06`, passo 6), e o motor o lê junto com `on`: antes de pedir o `publish` e de novo antes de trocar `meta/code`. A nuvem ainda conserta aquela parte,
mas o conserto fica `ready`, e aparece mesmo se for igual ao que ela desfez.

## Dinheiro
- O teto é da pessoa, por dia, no fuso do pipeline. O motor soma em `count day:<data>` (`repair_usd`, em dólares, no dia em que o conserto começou), e passa ao pensador só o que falta. Antes de cada chamada o pensador calcula o pior caso (o que já vai, mais
  `max_tokens`) com `racky/repair/prices.json` (preço, data e página de onde saiu); se não cabe, para: "Stopped at your limit of US$ 2 a day."
- Job que não respondeu conta o teto inteiro que recebeu: o gasto nunca fica abaixo do real.
- O plano mostra "Claude fixes this pipeline while your Mac is closed. Up to US$ 2 a day, only when something breaks.", "A fix that passes every check can go live by itself. To stop that, turn off "Apply fixes without asking"." e uma linha para cada coisa criada.

## Onde roda e com que modelo
O lugar escolhe o jeito mais simples de ter três identidades: função ou job, sem nada ligado enquanto nada quebra. `place.jobs.start("@think" | "@judge", {"repair": "<id>", "round": n, "usd": …})`; nome com `@` nunca é
de um nó. O código vem de `repair/in/<id>.zip`. Modelo: `claude-opus-5-6`, pelo endereço da própria nuvem, com a identidade do pensador, sem chave de API e sem SDK (`racky/repair/claude.py`).

**Limites conhecidos.**
- No Azure ninguém do pipeline começa o `@think` nem o `@judge`: quem pode começar um job do Container Apps pode também trocar o comando dele. Cada um tem uma fila, numa conta de armazenamento só para as duas; o motor só
  pode pôr mensagem nelas, e a mensagem só leva o número do pedido. O Azure olha cada fila a cada 30 segundos e abre o contêiner. Por isso cada passo do conserto espera até 30 segundos a mais, fora o tempo de abrir o
  contêiner. Um pedido que não começa em 10 minutos é apagado, e o conserto acaba com um motivo.
- No Azure o motor também não pode olhar nem parar esses jobs. Ele sabe do fim por arquivos que cada papel cria. Um juiz que morre sem dizer nada (por exemplo, por falta de memória) só é dado como perdido 11 minutos depois
  de começar, e um pensador, 22.
- A permissão de criar em `code/` é da identidade, não do trabalho: o `@think` que conversa com o modelo também a tem. As ferramentas dele não alcançam `code/`, e nada ali roda antes de o motor trocar `meta/code`.
- No Azure o pensador tem o papel "Cognitive Services User" no recurso do Foundry: alcança todos os modelos dele e lê as chaves dele. Não achamos na documentação um papel mais estreito.
- No Google e no Azure o juiz tem internet; na AWS não. Nos três, quem barra a rede do código novo é o Python do processo filho (`cage.py`); na AWS há também a falta de rota.

## Regras para quem escreve
- Tudo que o modelo devolve é dado: caminho é conferido, arquivo tem limite (200 KB cada, 2 MB no total), texto para a tela passa por `words`.
- Página, e-mail ou resposta que dá ordem ao modelo é esperado. O pior caso tem de ser um conserto recusado.
- Pensador que morre, juiz que morre, veredito que não chega, dois vereditos, motor que reinicia: `fix/<id>` nunca fica `thinking` para sempre (30 minutos e vira `gave_up`, "Claude did not answer in time").
- O que a pessoa lê é uma frase dela: o que mudou lá fora e o que foi feito. Nunca o raciocínio do modelo.
- Testes: um modelo de mentira que fala o formato exato de cada nuvem e segue um roteiro (conserta certo, conserta errado de vinte jeitos, tenta ler fora da pasta, obedece à página, gasta demais, responde pela metade, 429, 529).
