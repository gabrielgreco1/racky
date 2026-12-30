"""`racky pipeline guide`: as páginas de `agents/skill/reference/`, uma por assunto. O agente que errou o nome da página recebe a que ele queria."""

from __future__ import annotations

from pathlib import Path

from racky.control import words

TEXTS = Path(__file__).parents[2] / "agents" / "skill"
PAGES = {"pipeline": "pipeline.json, line by line", "modes": "live or runs, and how two sources meet", "alerts": '"Tell me when ..."', "steps": "cleaning, joining and checking, in steps/",
         "connector": "a new app: connector.json, connector.py and samples/", "site": "a website without an API", "cloud": "AWS, Google Cloud and Azure", "repair": "something that worked stopped"}
# O que se procura com outro nome
_ALSO = {"pipeline": "json nodes node draw drawing design tables keep add key", "modes": "mode live runs run schedule cron when time join", "alerts": "alert notice notify warn late email", "site": "sites scraper scraping scrape website web browser page crawler",
         "steps": "step clean cleaning code python check checks rules rule match test tests story", "connector": "connectors app apps api auth login logo samples calls hosts gives webhook",
         "cloud": "clouds aws gcp azure google amazon region account where job function plan place", "repair": "repairs fix fixes broken error incident"}


def page(asked: str) -> str | None:
    """O texto da página, ou None quando não é nenhuma delas."""
    name = asked.strip().lower().removesuffix(".md")
    found = name if name in PAGES else next((page for page, others in _ALSO.items() if name in others.split()), None)
    if name in ("skill", "start", "how"):
        return (TEXTS / "SKILL.md").read_text("utf-8").split("---", 2)[2].strip()
    return (TEXTS / "reference" / f"{found}.md").read_text("utf-8").strip() if found else None


def contents(missed: str = "") -> str:
    lines = [f"- {name}: {about}" for name, about in PAGES.items()]
    return "\n".join([*([f"There is no page called {words.short(missed, 40)}."] if missed else []), "Pages, each with: racky pipeline guide <page>", *lines, "An app that Racky connects: racky pipeline guide shopify"])
