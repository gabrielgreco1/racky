"""No lugar de `racky.repair.think` e `racky.repair.verdict`: o que cada nuvem abre é conferido sem chamar modelo nem rodar conserto."""

from __future__ import annotations

import contextlib
import sys
import types
import unittest
from collections.abc import Callable, Iterator, Mapping
from typing import Any
from unittest import mock

import racky.repair
from racky.ports import PlaceError

PUBLISH = {"repair": "r1", "round": 1, "usd": 0, "do": "publish", "node": "tidy", "base": "0a1b2c"}  # o segundo pedido ao pensador
# Quem cria o quê de um conserto e no código, e o que nenhum outro pode. É a tabela "Publicar" da spec 08.
CREATES = {
    "engine": ("repair/in/r2.zip", "repair/in/r2/1.json"),
    "think": ("repair/tried/r2/began", "repair/tried/r2/1.zip", "repair/tried/r2/1.published.json", "repair/done/r2.json", "code/new.zip"),
    "judge": ("repair/verdict/r2/1.json",)}
READS = {"engine": ("repair/in/", "repair/tried/", "repair/verdict/", "repair/done/", "code/"),
         "think": ("repair/in/", "repair/tried/", "repair/verdict/", "code/"), "judge": ("repair/in/", "repair/tried/")}
SHUT = {"engine": ("racky/x", "code/old.zip"), "think": ("racky/x", "raw/x", "queue/x", "code/old.zip"),
        "judge": ("racky/x", "raw/x", "queue/x", "code/old.zip")}


def for_the_person(test: unittest.TestCase, plan: Plan) -> list[str]:
    """O que o plano deixa para a pessoa: em cada passo, uma frase sem endereço dentro, o que o botão diz e o que ele abre."""
    for step in plan.steps:
        test.assertEqual(set(step), {"text", "title", "url"})
        test.assertRegex(step["url"], r"^https://[a-z.]+(/\S*)?$")
        test.assertNotRegex(step["text"] + step["title"], r"https?:|www\.| [-–—] |—|`")
        test.assertLessEqual(len(step["title"]), 24)
    return [step["title"] for step in plan.steps]


def each_in_its_folders(test: unittest.TestCase, kept: Callable[[str], bytes | None], files: Mapping[str, Any]) -> None:
    """Todo par errado, pedido à nuvem com a conta de cada um e sem o `Drawer` na frente. `files`: papel → os arquivos como ele os abre;
    `kept(key)`: o que está guardado de verdade. `code/old.zip` já tem de estar lá."""
    def refused(who: str, key: str, act: Callable[[], Any]) -> None:
        before = kept(key)
        with test.subTest(who=who, key=key):
            with contextlib.suppress(PlaceError):
                test.assertIsNot(act(), True)
            test.assertEqual(kept(key), before)
    test.assertIsNotNone(kept("code/old.zip"))
    for who, mine in files.items():
        for key in [*SHUT[who], *(key for other, keys in CREATES.items() if other != who for key in keys)]:
            for sure in (True, False):
                refused(who, key, lambda key=key, sure=sure, mine=mine: mine.put(key, b"wrong", if_absent=sure))
    for who, mine in files.items():
        for key in CREATES[who]:
            with test.subTest(who=who, creates=key):
                test.assertTrue(mine.put(key, b"right", if_absent=True))
                test.assertFalse(mine.put(key, b"again", if_absent=True))
                test.assertEqual(kept(key), b"right")
    for who, mine in files.items():
        for owner, keys in CREATES.items():
            for key in keys:
                if who != "engine":  # nem o próprio arquivo: o que o juiz leu é o que o pensador escreveu, e fica assim
                    refused(who, key, lambda key=key, mine=mine: mine.put(key, b"wrong"))
                if (who, owner) != ("engine", "engine"):
                    refused(who, key, lambda key=key, mine=mine: mine.delete([key]))
                with test.subTest(who=who, reads=key):
                    test.assertEqual(mine.get(key), b"right" if key.startswith(READS[who]) else None)
        refused(who, "code/old.zip", lambda mine=mine: mine.delete(["code/old.zip"]))
    for who in ("think", "judge"):
        with test.subTest(who=who), test.assertRaises(PlaceError):
            files[who].list("repair/")


@contextlib.contextmanager
def standing_in(think: Callable[..., None] | None = None, verdict: Callable[..., None] | None = None) -> Iterator[list[tuple[Any, ...]]]:
    """Anota (quem abriu, endereço do modelo, trabalho). `think(files, endpoint, job)` e `verdict(files, job)` fazem o que o teste quer."""
    ran: list[tuple[Any, ...]] = []

    def thinking(files: Any, endpoint: Any, job: dict[str, Any]) -> None:
        ran.append(("think", endpoint, job))
        if think:
            think(files, endpoint, job)

    def judging(files: Any, job: dict[str, Any]) -> None:
        ran.append(("verdict", None, job))
        if verdict:
            verdict(files, job)
    with contextlib.ExitStack() as stack:
        for name, run in (("think", thinking), ("verdict", judging)):
            module = types.ModuleType(f"racky.repair.{name}")
            module.run = run
            stack.enter_context(mock.patch.dict(sys.modules, {module.__name__: module}))
            stack.enter_context(mock.patch.object(racky.repair, name, module, create=True))
        yield ran
