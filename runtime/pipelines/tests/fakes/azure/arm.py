"""Azure Resource Manager de mentira: aqui os jobs do Container Apps, e o resto da assinatura em `account.py`. E a consulta de log."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from tests.fakes.azure.account import HOME, SUBSCRIPTION
from tests.fakes.azure.wire import Answer, Asked, Refused

JOB = f"{HOME}/resourceGroups/racky-shop/providers/Microsoft.App/jobs/racky-shop-job"

__all__ = ["Arm", "JOB", "Logs", "SUBSCRIPTION"]


@dataclass
class Arm:
    cloud: Any
    executions: dict[str, str] = field(default_factory=dict)  # nome da execução → estado, com as palavras do Azure
    later: int = 0                                            # quantas vezes responder 202 sem corpo antes de dizer o nome

    def answer(self, asked: Asked) -> Answer:
        if not re.fullmatch(r"20\d\d-\d\d-\d\d(-preview)?", asked.query.get("api-version", "")):
            raise Refused(400, "MissingApiVersionParameter")
        job = re.fullmatch(rf"({HOME}/resourceGroups/[^/]+/providers/Microsoft\.App/jobs/([^/]+))/"
                           r"(start|operations|executions)(?:/([a-z0-9-]+)(/stop)?)?",
                           "/" + asked.path, re.IGNORECASE)
        if not job:
            return self.cloud.account.answer(asked)
        return self._job(asked, *job.groups())

    def _job(self, asked: Asked, job: str, name: str, what: str, execution: str | None, stop: str | None) -> Answer:
        if (asked.method, what) == ("POST", "start"):
            execution = f"{name}-{len(self.executions):07x}"
            self.executions[execution] = "Processing"
            if self.later:
                later = f"{self.cloud.url}/arm{job}/operations/{execution}?api-version={asked.query['api-version']}"
                return Answer(202, headers={"location": later})
        elif (asked.method, what) == ("GET", "operations"):
            self.later -= 1
            if self.later > 0:
                return Answer(202)
        elif what != "executions" or execution not in self.executions:
            raise Refused(404, "JobExecutionNotFound")
        elif stop:
            self.executions[execution] = "Stopped"
            return Answer(202)
        else:
            return Answer(200, {"name": execution,
                                "properties": {"status": self.executions[execution], "startTime": "2026-12-23T20:00:00Z"}})
        return Answer(200, {"id": f"{job}/executions/{execution}", "name": execution})


@dataclass
class Logs:
    """O Log Analytics: devolve o que o teste puser em `rows`, com as colunas da nossa consulta."""

    rows: list[list[str]] = field(default_factory=list)
    columns: tuple[str, ...] = ("TimeGenerated", "Origin", "Kind", "Text")

    def answer(self, asked: Asked) -> Answer:
        if asked.method != "POST" or not re.fullmatch(r"v1/workspaces/[0-9a-f-]{36}/query", asked.path) or "query" not in asked.json():
            raise Refused(400, "BadArgumentError", asked.path)
        return Answer(200, {"tables": [{"name": "PrimaryResult", "columns": [{"name": name} for name in self.columns], "rows": self.rows}]})
