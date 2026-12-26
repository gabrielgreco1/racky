# Conserto com o Mac fechado (`racky/repair/`)

O pipeline roda na nuvem da pessoa. Quando algo quebra com o Mac fechado, a própria nuvem chama o Claude, prova o conserto e, se ela deixou, aplica. Com o app aberto quem conserta é o serviço
(`06-servico.md`, "Conserto"). As regras do que é um conserto honesto são as mesmas, no mesmo arquivo: `racky/repair/locks.py`.

**Isto é contrato: o conserto na nuvem ainda não foi escrito.** Prontos: o campo `limits.repair_usd_per_day`, as travas (`locks.py`), as respostas guardadas (`replay.py`), a prova sem credencial (`evidence.py`),
`meta/app`, que o serviço grava a cada minuto, e o que ele faz ao ler `fix/<id>` (`control/fix.py`). Faltam o pensador, o juiz, os preços do modelo, os dois papéis em `racky/places/` e a chamada no motor.

Desligado até a pessoa pôr um teto por dia (`limits.repair_usd_per_day` acima de 0). Enquanto nada quebra custa zero.

## Três papéis, três identidades
| | Motor (a função que já existe) | Pensador (`@think`) | Juiz (`@judge`) |
|---|---|---|---|
| Chama o modelo | não | **sim, só ele** | não |
| Roda o código novo | só depois de aplicado | nunca | sim, num processo filho sem ambiente |
| Vê segredo, estado ou fila | sim | não | não |
| Lê | tudo do pipeline | `repair/in/`, `repair/verdict/` | `repair/in/`, `repair/tried/` |
| Grava | tudo do pipeline | `repair/tried/`, `repair/done/` | `repair/verdict/` |
| Decide se vale | **sim** | não | não |
Quem lê texto de fora (o pensador) não executa nada. Quem executa código escrito pelo modelo (o juiz) não tem o que roubar. Quem troca o código (o motor) não lê texto do modelo como ordem.

## O caminho
```
repair/in/<id>.zip            o pacote que está rodando, mais evidence/ e REPAIR.md. Quem monta: racky/repair/evidence.py, o mesmo do serviço
repair/tried/<id>/<n>.zip     só pipeline/ mudado e SAYS.md
repair/verdict/<id>/<n>.json  {"ok", "says", "report", "base", "new"}        base e new = SHA-256 do pacote
repair/done/<id>.json         {"state": "tried"|"gave_up", "says", "usd", "tokens": {"in", "out", "cache_write", "cache_read"}, "rounds"}
```
1. **Começa** (`racky/engine/heal.py`, chamado pelo relógio). Só o que código resolve (06, passo 1), só com `meta/app` parado há mais de 10 minutos, uma vez por assinatura por dia, no máximo 3 por dia, e se o gasto de
   hoje deixa. `fix/<id>` com `put(ABSENT)`: dois relógios não começam dois. O app abriu no meio? Este termina, e o serviço espera por ele.
2. **Pensa.** O pensador começa com `REPAIR.md` como instrução e poucas ferramentas, todas presas em `pipeline/` e `evidence/`: `list`, `read`, `search`, `replace`, `write` (só em `pipeline/`), `test`, `give_up`. Não existe
   ferramenta de rede nem de terminal. `test` grava `tried/<id>/<n>.zip` e espera o veredito.
3. **Trava.** O motor vê a tentativa sem veredito. Primeiro as travas que não rodam nada (`locks.py`): arquivo fora do nó que quebrou, `key`, `needed`, `auth`, conferência que some, módulo proibido, endereço novo. Recusou:
   o motor mesmo grava o veredito, com a frase. Passou: chama o juiz.
4. **Prova.** O juiz não tem rede para os apps nem login. Fonte: toca de novo as respostas guardadas (`runs/<id>/<nó>/answers/`: as 3 últimas boas e as da corrida que falhou). As boas têm de dar as mesmas linhas de antes; as
   novas, linhas que passam nas conferências. Passo: as entradas da última corrida boa, os segurados e as amostras, no código velho e no novo. Depois as mesmas travas sobre as linhas.
5. **Até 6 voltas ou 20 minutos**, ou até o dinheiro do dia acabar: o que vier primeiro. O pensador lê o veredito e tenta de novo.
6. **Vale?** O motor confere o SHA-256 do que foi provado, passa as travas outra vez e:
   - `meta/auto_fix` ligado e o conserto dentro das condições do passo 6 do `06`: `swap.publish(by="Claude", why=…, instead_of=<base>)`, `release` do incidente, aviso "Fixed while your Mac was closed", com "Go back".
   - senão `fix/<id>` fica `ready`. O app abre, o serviço traz para `changes/` e a pessoa aprova como qualquer outro. O pipeline segue rodando o que dá, com os segurados guardados.
   - desistiu: a frase do porquê, e "Fix with Claude" para tentar com o Mac.
`fix/<id>` = `{"incident", "node", "state": "thinking"|"judging"|"ready"|"applied"|"gave_up", "at", "round", "base", "new", "says", "usd", "why", "jobs"}`.

## Dinheiro
- O teto é da pessoa, por dia, no fuso do pipeline. O motor soma em `count day:<data>` (`repair_usd`), e passa ao pensador só o que falta. Antes de cada chamada o pensador calcula o pior caso (o que já vai, mais
  `max_tokens`) com `racky/repair/prices.json` (preço, data e página de onde saiu); se não cabe, para: "Stopped at your limit of US$ 2 a day."
- Job que não respondeu conta o teto inteiro que recebeu: o gasto nunca fica abaixo do real.
- O plano mostra "Claude fixes this pipeline while your Mac is closed. Up to US$ 2 a day, only when something breaks." e uma linha para cada coisa criada.

## Onde roda e com que modelo
O lugar escolhe o jeito mais simples de ter três identidades: função ou job, sem nada ligado enquanto nada quebra. `place.jobs.start("@think" | "@judge", {"repair": "<id>", "round": n, "usd": …})`; nome com `@` nunca é
de um nó. O código vem de `repair/in/<id>.zip`. Modelo: `claude-opus-5-6`, pelo endereço da própria nuvem, com a identidade do pensador, sem chave de API e sem SDK (`racky/repair/claude.py`).

## Regras para quem escreve
- Tudo que o modelo devolve é dado: caminho é conferido, arquivo tem limite (200 KB cada, 2 MB no total), texto para a tela passa por `words`.
- Página, e-mail ou resposta que dá ordem ao modelo é esperado. O pior caso tem de ser um conserto recusado.
- Pensador que morre, juiz que morre, veredito que não chega, dois vereditos, motor que reinicia: `fix/<id>` nunca fica `thinking` para sempre (30 minutos e vira `gave_up`, "Claude did not answer in time").
- O que a pessoa lê é uma frase dela: o que mudou lá fora e o que foi feito. Nunca o raciocínio do modelo.
- Testes: um modelo de mentira que fala o formato exato de cada nuvem e segue um roteiro (conserta certo, conserta errado de vinte jeitos, tenta ler fora da pasta, obedece à página, gasta demais, responde pela metade, 429, 529).
