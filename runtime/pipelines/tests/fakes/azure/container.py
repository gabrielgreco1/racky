"""O Container Apps de mentira: roda o texto que está no molde, com as variáveis que ele dá, e depois o código que esse texto baixou."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest import mock

from racky.places.azure import entry


def run(cloud: Any, folder: Path) -> list[list[str]]:
    """Uma vez cada execução que está esperando. Devolve o que cada uma mandou o `pip` instalar."""
    asked = []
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
    job = next(one for one in cloud.account.resources.values() if one["type"] == "Microsoft.App/jobs")
    container = job["properties"]["template"]["containers"][0]
    program: dict[str, Any] = {"__name__": "step"}
    exec(compile(container["args"][0], "job.py", "exec"), program)
    program |= {"HOME": str(home), "STORAGE": f"{cloud.url}/blob/files/"}
    env = {**{one["name"]: one["value"] for one in container["env"]}, "CONTAINER_APP_JOB_EXECUTION_NAME": name,
           **{name: value for name, value in cloud.identity.items() if name != "AZURE_CLIENT_ID"}}
    with mock.patch.dict(os.environ, env), mock.patch("os.execv") as execv, mock.patch("subprocess.run") as pip:
        program["main"]()
        started, env = execv.call_args.args[1], dict(os.environ)
    if started[1:] != ["-m", "racky.places.azure.entry", "job"] or not env["PYTHONPATH"].startswith(f"{home}/app:"):
        raise AssertionError(started)
    with mock.patch.object(entry, "ROOT", home / "app"):
        entry.job(env, cloud.now)
    return pip.call_args.args[0] if pip.called else []
