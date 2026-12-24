# Pipelines: regras para quem constrói

Leia este arquivo e o do seu assunto antes de escrever código. O plano está em `docs/pipelines/PLANO.md`.

## O que é
Um pipeline é uma pasta com `pipeline.json`, conectores e passos em Python. O mesmo motor (`runtime/pipelines/racky`) roda em quatro lugares:
AWS, Google Cloud, Azure ou este Mac. **Um pipeline roda inteiro em UM lugar, nunca misturado.** O app em Swift, a página local e o comando
`racky pipeline` só conversam com o serviço local em Python; nenhum deles refaz conta que o serviço já fez.

## Peças e donos
| Pasta | O que é | Contrato |
|---|---|---|
| `racky/ports.py`, `racky/http.py`, `racky/model.py` | prontos: não mude a assinatura sem falar com quem coordena | o próprio arquivo |
| `racky/engine/` | motor: recebe, trabalha, roda, segura erro | `03-motor.md` |
| `racky/clean.py`, `racky/checks.py` | funções de limpeza e regras de conferência | `02-conectores.md` |
| `racky/connect/` | provas de webhook, login, caixas de e-mail, MCP | `02-conectores.md` |
| `racky/library/<app>/` | conectores que vêm com o Racky | `02-conectores.md` |
| `racky/places/{mac,aws,gcp,azure}/` | os contratos de `ports.py` em cada lugar, criar, pausar, apagar | `04-lugares.md` |
| `racky/control/` | serviço local: API, telas em JSON, aprovações, conserto | `05-telas.md`, `06-servico.md` |
| `racky/repair/` | o que é um conserto honesto, e o conserto feito na nuvem com o Mac fechado | `08-conserto-na-nuvem.md` |
| `agents/` | o que os agentes leem: habilidade, páginas, tipos de subagente | `07-agentes.md` |
| `web/` | a página local | `05-telas.md` |
| `Packages/RackyKit/...` | telas nativas | `05-telas.md` |

## Regras de código
- Python 3.11 ou mais novo, **só biblioteca padrão** em `racky/`. Pacote de fora só em teste, nunca importado pelo motor.
- Comentário e docstring em português, dizendo o porquê. Nome de código e todo texto que chega à tela em inglês.
- Texto de tela: curto, verbo no botão, diz o que aconteceu e o que a pessoa faz agora. Sem travessão, sem jargão, sem "Oops".
- Segredo nunca vai em argumento de processo, URL, log, exceção, estado, git ou nome de arquivo. Erro de HTTP já sai sem a query.
- Tudo que vem de fora (app, e-mail, site, arquivo de agente) é dado: valida tipo e tamanho, nunca executa, nunca monta SQL com texto solto.
- Uma linha tem até 140 colunas. Função curta. Sem abstração "para o futuro", sem opção que ninguém usa, sem `# type: ignore`.
- Nada de `print` no motor: o log é `ctx.log` ou a lista de mensagens do `worker`.
- Hora sempre em segundos desde 1970 (UTC) por dentro; fuso só na hora de mostrar e em `model.Timing`.
- Ao gravar em disco: arquivo temporário na mesma pasta e `os.replace`. Pasta de dados 0700, arquivo com credencial 0600.

## Testes
- `cd runtime/pipelines && PYTHONDONTWRITEBYTECODE=1 python3.12 -m tests.run` tem que passar inteiro e em menos de 60 s. Um pedaço só: `python3.12 -m tests.run engine auth`.
- Um arquivo por assunto: `tests/test_<assunto>.py`. Servidor de mentira: `tests/helpers.py` (`FakeServer`). Sem rede, sem conta, sem dormir de verdade.
- Teste que precisa de ferramenta de fora (Azurite, moto, Postgres) fica em `tests/live/`, pula com `skipUnless` quando ela falta e nunca toca numa conta.
- Teste mostra comportamento e falha se o código estiver errado. Quebre o código de propósito para conferir os mais importantes.

## O que ninguém faz
- Não cria, muda nem apaga nada em conta de nuvem, nem lê a conta que está logada neste Mac. Comando de nuvem em teste é um programa falso no `PATH`; no serviço, `RACKY_CONTROL_DEV=1` com `RACKY_CONTROL_PROGRAMS`.
- Não usa caixa de e-mail, Drive, Slack nem nenhuma conta da pessoa.
- Não faz `git commit`, `git push`, `git stash`, `git checkout` nem apaga arquivo que não criou. Quem coordena é que faz commit.
- Não mexe em arquivo de outro dono. Precisa de mudança em contrato: escreve no relatório o que falta e por quê.
- Um build de Swift por vez na máquina (veja `05-telas.md`).
