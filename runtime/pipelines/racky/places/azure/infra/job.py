"""O começo de um nó longo ou com navegador. Roda numa imagem pública, a do Python ou a do Playwright, onde ainda não existe nenhum código
nosso: espera o pedido, baixa o código da versão que ele diz e começa. Vai inteiro dentro do molde, então só usa biblioteca padrão."""

import email.utils
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

HOME = "/tmp/racky"
STORAGE = "https://{}.blob.core.windows.net/files/"


def fetch(url, headers):
    """O conteúdo, ou None quando não existe. Tropeço do Azure tenta de novo."""
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as answer:
                return answer.read()
        except urllib.error.HTTPError as error:
            error.close()
            if error.code == 404:
                return None
            if error.code < 500 and error.code != 429 or attempt == 5:
                raise
        except OSError:
            if attempt == 5:
                raise
        time.sleep(2 ** attempt)


def token():
    query = {"resource": "https://storage.azure.com/", "api-version": "2019-08-01", "client_id": os.environ["AZURE_CLIENT_ID"]}
    address = os.environ["IDENTITY_ENDPOINT"] + "?" + urllib.parse.urlencode(query)
    return json.loads(fetch(address, {"x-identity-header": os.environ["IDENTITY_HEADER"]}))["access_token"]


def main():
    headers = {"authorization": "Bearer " + token(), "x-ms-version": "2023-11-03", "x-ms-date": email.utils.formatdate(usegmt=True)}
    files = STORAGE.format(os.environ["RACKY_STORAGE"])
    order = None
    for _ in range(60):  # quem começou este contêiner grava o pedido logo depois de saber o nome dele
        order = fetch(files + "jobs/" + os.environ["CONTAINER_APP_JOB_EXECUTION_NAME"] + ".json", headers)
        if order:
            break
        time.sleep(2)
    if not order:
        sys.exit("No order came for this job.")
    version = json.loads(order)["version"]
    code = fetch(files + "code/" + version + ".zip", headers)
    if not code:
        sys.exit("The code " + version + " is gone. Publish the pipeline again.")
    app = HOME + "/app"
    packages = app + "/pipeline/packages"
    zipfile.ZipFile(io.BytesIO(code)).extractall(app)
    if os.environ.get("PLAYWRIGHT"):
        # A imagem do navegador traz outro Python, e nem o pacote do Playwright nem os fusos: os que vieram no código não servem nela.
        shutil.rmtree(packages, ignore_errors=True)
        wanted = ["playwright==" + os.environ["PLAYWRIGHT"], "tzdata"]
        if os.path.exists(app + "/pipeline/requirements.txt"):
            wanted += ["-r", app + "/pipeline/requirements.txt"]
        install = [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", "--only-binary", ":all:", "--target", packages]
        subprocess.run(install + wanted, check=True)
    os.environ.update(PYTHONPATH=app + ":" + packages, RACKY_VERSION=version)
    os.execv(sys.executable, [sys.executable, "-m", "racky.places.azure.entry", "job"])


if __name__ == "__main__":
    main()
