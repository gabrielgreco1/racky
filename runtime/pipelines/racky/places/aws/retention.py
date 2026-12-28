"""O que a AWS exige da conta antes de atender o modelo do conserto: que ela aceite guardar as mensagens por até 30 dias, onde uma pessoa da
AWS pode lê-las. É um ajuste da conta inteira naquela região, e outras coisas podem usá-lo: o Racky liga com o sim da pessoa e não desfaz.

https://docs.aws.amazon.com/bedrock/latest/userguide/data-retention.html
"""

from __future__ import annotations

from collections.abc import Iterator

from racky.places import repair
from racky.places.aws.session import Cli, Refusal
from racky.places.base import CommandFailed, Item

SERVICE, NAME = "Amazon Bedrock", "data retention"
STAYS = "The data retention of Amazon Bedrock stays as it is, because other things in this account may use it."
_WANTED = "aws_review"
_ENOUGH = (_WANTED, "provider_data_share")  # o segundo é o nome antigo e está acima na escala da AWS: trocar por cima não daria nada
_UNSET = "inherit"                          # ninguém escolheu nesta conta
_WAS = {"none": "to keep nothing", "default": "to follow each model"}
_REFUSED, _OLD = "refused", "old"           # não deu para saber: o login não pode perguntar, ou a `aws` deste Mac não conhece a pergunta


def look(cli: Cli) -> str:
    """O modo da conta nesta região."""
    try:
        return str(cli.ask("bedrock", "get-account-data-retention")["mode"])
    except Refusal:
        return _REFUSED
    except CommandFailed as error:
        if "invalid choice" not in error.said.lower():
            raise
        return _OLD


def missing(mode: str) -> bool:
    """`mode` vazio é o conserto desligado: ninguém perguntou."""
    return mode not in ("", *_ENOUGH, _REFUSED, _OLD)


def row(mode: str) -> Iterator[Item]:
    if missing(mode):
        yield Item("aws", SERVICE, NAME, "AWS keeps the messages for 30 days", "create" if mode == _UNSET else "update")


def warnings(mode: str, region: str) -> Iterator[str]:
    if missing(mode):
        yield (f"AWS keeps what goes to {repair.TITLE} for up to 30 days, and a person at AWS may read it. "
               f"This is turned on for the whole account in {region}.")
        if mode in _WAS:
            yield f"Someone had set Amazon Bedrock {_WAS[mode]} in this account. This changes that."


def steps(mode: str) -> Iterator[dict[str, str]]:
    if mode == _OLD:
        yield {"title": "Update the AWS tool", "url": "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html",
               "text": "The AWS tool on this Mac is too old to turn on what Claude needs. Update it, then plan again."}
    if mode == _REFUSED:
        yield {"title": "See what to allow", "url": "https://docs.aws.amazon.com/bedrock/latest/userguide/data-retention.html",
               "text": f"This sign-in cannot see the data retention of Amazon Bedrock, and {repair.TITLE} needs it on. "
                       "Ask whoever runs this AWS account to allow it, then plan again."}


def turn_on(cli: Cli) -> None:
    cli.ask("bedrock", "put-account-data-retention", "--mode", _WANTED, changes=True)
