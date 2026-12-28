"""O Container Apps de mentira: olha as filas dos jobs que esperam mensagem, roda o texto que está no molde, com as variáveis que ele dá, e
depois o código que esse texto baixou."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest import mock

from racky.places.azure import entry


def look(cloud: Any) -> list[str]:
    """Uma olhada do Azure em cada fila: abre no máximo `maxExecutions` contêineres, menos os que ainda estão abertos. Sem o direito de
    contar as mensagens, dado à identidade que a regra diz, ele não abre nenhum. Devolve os que abriu."""
    opened = []
    for job in [one for one in cloud.account.resources.values() if one["type"] == "Microsoft.App/jobs"]:
        set_ = job["properties"]["configuration"]
        if set_["triggerType"] != "Event":
            continue
        scale = set_["eventTriggerConfig"]["scale"]
        rule, = scale["rules"]
        about = rule["metadata"]
        if rule["type"] != "azure-queue" or rule["identity"] not in job["identity"]["userAssignedIdentities"] or "auth" in rule:
            raise AssertionError(rule)
        if about["accountName"] != cloud.lines.split("/")[8] or about["queueLengthStrategy"] != "visibleonly":
            raise AssertionError(about)
        _, who = cloud.account.who(rule["identity"].rpartition("/")[2])
        if not all(cloud.on_queue(who, f"{cloud.lines}{about['queueName']}", does) for does in ("peek", "count")):
            continue
        now = cloud.now()
        seen = sum(one.shown <= now and (one.ends is None or one.ends > now) for one in cloud.orders.queues[about["queueName"]])
        mine = [state for name, state in cloud.arm.executions.items() if name.rpartition("-")[0] == job["name"]]
        most = min(scale["maxExecutions"], -(-seen // int(about["queueLength"])))
        for _ in range(most - sum(state in ("Processing", "Running") for state in mine)):
            opened.append(f"{job['name']}-{len(cloud.arm.executions):07x}")
            cloud.arm.executions[opened[-1]] = "Processing"
    return opened


def run(cloud: Any, folder: Path) -> list[list[str]]:
    """Olha as filas, e roda uma vez cada execução que está esperando. Devolve o que cada uma mandou o `pip` instalar."""
    asked = []
    look(cloud)
    for name in [name for name, state in cloud.arm.executions.items() if state == "Processing"]:
        cloud.arm.executions[name] = "Running"
        try:
            asked.append(_one(cloud, folder / name, name))
        except BaseException:
            cloud.arm.executions[name] = "Failed"
            raise
        cloud.arm.executions[name] = "Succeeded"
    return asked


def _one(cloud: Any, home: Path, name: str) -> list[str]:
    jobs = {one["name"]: one for one in cloud.account.resources.values() if one["type"] == "Microsoft.App/jobs"}
    job = jobs[name.rpartition("-")[0]]
    container = job["properties"]["template"]["containers"][0]
    program: dict[str, Any] = {"__name__": "step"}
    exec(compile(container["args"][0], "job.py", "exec"), program)
    program |= {"HOME": str(home), "STORAGE": f"{cloud.url}/blob/files/", "QUEUES": f"{cloud.url}/orders/"}
    env = {**{one["name"]: one["value"] for one in container["env"]}, "CONTAINER_APP_JOB_EXECUTION_NAME": name,
           **{name: value for name, value in cloud.identity.items() if name != "AZURE_CLIENT_ID"}}
    with mock.patch.dict(os.environ, env), mock.patch("os.execv") as execv, mock.patch("subprocess.run") as pip:
        program["main"]()
        if not execv.called and "RACKY_FIX" in os.environ:
            return []  # não havia pedido, ou ele não servia
        started, env = execv.call_args.args[1], dict(os.environ)
    does = env.get("RACKY_FIX", "job")
    if started[1:] != ["-m", "racky.places.azure.entry", does] or env["PYTHONPATH"].split(":")[0] != f"{home}/app":
        raise AssertionError(started)
    if does != "job":
        entry.fixer(f"@{does}", {name: value for name, value in env.items() if name != "CONTAINER_APP_JOB_EXECUTION_NAME"}, cloud.now)
        return []
    with mock.patch.object(entry, "ROOT", home / "app"):
        entry.job(env, cloud.now)
    return pip.call_args.args[0] if pip.called else []
