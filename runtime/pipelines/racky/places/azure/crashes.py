"""O que o motor não conseguiu registrar: a função não subiu, faltou memória, o contêiner caiu. Vem do log do Azure, minutos depois."""

from __future__ import annotations

import datetime as dt
from typing import Any

from racky.places.azure.ports import Service
from racky.places.azure.session import Session
from racky.places.azure.sign import LOGS
from racky.places.base import Deployment

# Uma tabela, e uma coluna das que acabam em `_s`, só existe depois da primeira linha dela: por isso `isfuzzy`, a tabela vazia no começo (se
# nenhuma existe a consulta é um erro) e `column_ifexists`.
_QUERY = """
union isfuzzy=true
 (datatable(TimeGenerated:datetime, Origin:string, Kind:string, Text:string) []),
 (AppExceptions | project TimeGenerated, Origin=OperationName, Kind=ExceptionType, Text=coalesce(InnermostMessage, OuterMessage)),
 (AppTraces | where SeverityLevel >= 3 | project TimeGenerated, Origin=OperationName, Kind="", Text=Message),
 (ContainerAppSystemLogs_CL | where column_ifexists("Type_s", "Normal") != "Normal"
  | project TimeGenerated, Origin="job", Kind=column_ifexists("Reason_s", ""), Text=Log_s),
 (ContainerAppConsoleLogs_CL | sort by TimeGenerated asc
  | summarize TimeGenerated=max(TimeGenerated), Text=strcat_array(make_list(Log_s, 200), "\\n") by ContainerGroupName_s
  | where Text has "Traceback" or Text has "ERROR" | project TimeGenerated, Origin="job", Kind="", Text)
| sort by TimeGenerated desc | take 100
"""


def crashes(session: Session, deployment: Deployment, since: float) -> list[dict[str, Any]]:
    """`{"at", "where", "kind", "text"}`, o mais novo primeiro. `where` é a função, ou `job`."""
    if "workspace" not in deployment.names:
        return []  # nunca chegou a ter log
    service = Service("Azure logs", session.addresses("", "").logs, session.signer(deployment.account.id).bearer(LOGS))
    ask = {"query": _QUERY, "timespan": f"{_iso(since)}/{_iso(session.now())}"}
    table = service.ask("POST", f"/v1/workspaces/{deployment.names['workspace']}/query", json=ask, repeat=True).json()["tables"][0]
    columns = [column["name"] for column in table["columns"]]
    rows = [dict(zip(columns, row, strict=True)) for row in table["rows"]]
    return [{"at": dt.datetime.fromisoformat(row["TimeGenerated"]).timestamp(), "where": row["Origin"] or "", "kind": row["Kind"] or "",
             "text": row["Text"] or ""} for row in rows]


def _iso(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
