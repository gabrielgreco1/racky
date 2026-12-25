"""A página de verdade num navegador de verdade, com os documentos de exemplo. Base de todo `tests/test_web_*.py`.

    class Data(WebCase):
        def test_rows(self):
            page = self.open("/data")                      # já com sessão; `size=(700, 900)`, `show={"data": "data.empty"}`
            self.change("data", rows=[])                   # o serviço manda o mesmo documento com isto trocado
            self.until(page, "!document.querySelector('.row')")

Um erro de JavaScript, uma recusa da política da página ou um pedido para fora derruba o teste no fim dele. Precisa de Playwright com o Chromium:
onde não há (o python3.12 deste Mac), os testes são pulados.
"""

from __future__ import annotations

import base64
import copy
import json
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fixtures.serve import WEB, Examples
from racky.control.gate import Who
from racky.control.server import Server

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

PICTURES = Path(__file__).resolve().parents[3] / "docs/pipelines/telas"

# Os pixels que mudaram mais de 40 em alguma cor, fora dos retângulos de `skip`. O próprio navegador abre os dois PNG.
COMPARE = """async ([mine, theirs, [left, top, right, bottom], skip]) => {
  const read = async (text) => {
    const image = await createImageBitmap(await (await fetch("data:image/png;base64," + text)).blob()),
        paper = new OffscreenCanvas(image.width, image.height).getContext("2d");
    paper.drawImage(image, 0, 0);
    return paper.getImageData(0, 0, image.width, image.height);
  };
  const [a, b] = [await read(mine), await read(theirs)];
  if (a.width !== b.width || a.height !== b.height) return [["size", a.width, a.height]];
  const found = [];
  for (let y = top; y < bottom; y++) for (let x = left; x < right; x++) {
    const at = 4 * (y * a.width + x);
    if (Math.max(...[0, 1, 2].map((i) => Math.abs(a.data[at + i] - b.data[at + i]))) > 40 && !skip.some(([l, t, r,
        d]) => x >= l && x < r && y >= t && y < d)) found.push([x, y]);
  }
  return found;
}"""


class WebCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if sync_playwright is None:
            raise unittest.SkipTest("Playwright is not here: run with the python3 that has it")
        play = sync_playwright().start()
        cls.addClassCleanup(play.stop)
        cls.browser = play.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self) -> None:
        self.examples, self.wrong = Examples(), []
        self.server = Server(self.examples, WEB, log=lambda line: None).start()
        self.addCleanup(self.server.stop)
        self.addCleanup(self.examples.close)
        self.home = f"http://localhost:{self.server.port}"

    def tearDown(self) -> None:
        self.assertEqual(self.wrong, [], "the page complained")

    def open(self, path: str = "/", *, size: tuple[int, int] = (1440, 900), show: dict[str, str] | None = None, code: bool = True,
             wait: str = "document.querySelector('nav.side section')", **more: Any) -> Any:
        """Uma aba nova, num navegador sem nada guardado. `show` = {tópico: exemplo}; `more` vai para o Playwright (`reduced_motion="reduce"`)."""
        self.examples.topics.update(show or {})
        context = self.browser.new_context(viewport={"width": size[0], "height": size[1]}, **more)
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: self.wrong.append(str(error)))
        page.on("console", lambda said: self.wrong.append(said.text) if said.type in ("error", "warning") else None)
        page.on("request", lambda asked: None if asked.url.startswith((self.home + "/", "blob:" + self.home)) else self.wrong.append(f"asked {asked.url}"))
        page.goto(self.home + path + (f"#code={self.server.gate.code()}" if code else ""))
        if wait:
            self.until(page, wait)
            page.evaluate("document.fonts.ready.then(() => null)")
        return page

    def until(self, page: Any, true: str) -> None:
        page.wait_for_function(f"() => {{ return {true} }}")

    def document(self, topic: str) -> dict[str, Any]:
        found = self.examples.document(topic, {}, Who("app"))
        assert found is not None, topic
        return copy.deepcopy(found)

    def send(self, topic: str, doc: dict[str, Any]) -> None:
        """O serviço publica este documento agora."""
        self.examples.hub.publish(topic, doc | {"rev": next(self.examples._rev)})

    def change(self, topic: str, **keys: Any) -> dict[str, Any]:
        doc = self.document(topic) | keys
        self.send(topic, doc)
        return doc

    def asked(self, id: str) -> list[dict[str, Any]]:
        """As ações com este id que chegaram ao serviço: {path, args, ...}."""
        return [{"path": one["path"], **one["body"]} for one in self.examples.asked if one["body"].get("id") == id]

    def unlike(self, page: Any, picture: str, area: tuple[int, int, int, int], skip: Sequence[str] = ()) -> list[list[int]]:
        """Os pixels de `area` diferentes da imagem aprovada. `skip` = seletores do que muda de propósito.

        Os logos são sempre pulados (os oficiais entraram depois).
        """
        page.wait_for_timeout(700)      # os logos chegaram e as caixas pararam
        rects = page.evaluate("(all) => [...document.querySelectorAll(all)].map((el) => el.getBoundingClientRect())"
                              ".map((r) => [r.left - 1, r.top - 1, r.right + 1, r.bottom + 1])", ", ".join([".logo", *skip]))
        blank = self.browser.new_page()
        try:
            mine, theirs = (base64.b64encode(png).decode() for png in (page.screenshot(), (PICTURES / f"{picture}.png").read_bytes()))
            return blank.evaluate(COMPARE, [mine, theirs, area, rects])
        finally:
            blank.close()


def example(name: str) -> dict[str, Any]:
    return json.loads((WEB.parent / "fixtures/views" / f"{name}.json").read_text("utf-8"))
