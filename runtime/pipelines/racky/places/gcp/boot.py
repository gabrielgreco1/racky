"""O começo de todo contêiner no Google Cloud.

A imagem é a pública do Python, ou a do Playwright, e não tem nada nosso: o pacote aprovado é baixado do bucket, conferido e ligado aqui. Este
arquivo vai inteiro na definição de cada serviço e job (`python3 -c`), por isso só usa a biblioteca padrão.
"""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.parse
import urllib.request
import zipfile

ADDRESSES = {"metadata": "http://metadata.google.internal", "storage": "https://storage.googleapis.com",
             **json.loads(os.environ.get("RACKY_ADDRESSES", "{}"))}


def fetch(url, headers):
    """Insiste por três minutos: a permissão que acabou de ser dada costuma levar dois para valer, e o Cloud Run espera quatro."""
    for wait in (0.5, 1, 2, 4, 8, 15, *[30] * 5, None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as answer:
                return answer.read()
        except OSError as error:
            if wait is None:
                raise RuntimeError(f"{urllib.parse.urlsplit(url).hostname} did not give this container what it needs to start: {error}") from None
            time.sleep(wait)


def download(key):
    bucket = json.loads(os.environ["RACKY_NAMES"])["bucket"]
    account = f"{ADDRESSES['metadata']}/computeMetadata/v1/instance/service-accounts/default/token"
    token = json.loads(fetch(account, {"metadata-flavor": "Google"}))["access_token"]
    path = f"storage/v1/b/{bucket}/o/{urllib.parse.quote(key, safe='')}?alt=media"
    return fetch(f"{ADDRESSES['storage']}/{path}", {"authorization": f"Bearer {token}"})


def digest(archive):
    """A mesma conta de `racky.places.package.digest`, que ainda não está aqui para ser usada."""
    total = hashlib.sha256()
    for name in sorted(archive.namelist()):
        data = archive.read(name)
        total.update(f"{name}\0{len(data)}\0".encode())
        total.update(data)
    return total.hexdigest()


def main(role):
    home = tempfile.mkdtemp(prefix="racky-")
    with zipfile.ZipFile(io.BytesIO(download(f"boot/{os.environ['RACKY_VERSION']}.zip"))) as archive:
        if digest(archive) != os.environ["RACKY_CODE_SHA256"]:
            raise RuntimeError("The code in the bucket is not the code that was approved. Update the pipeline from Racky.")
        archive.extractall(home)
    sys.path.insert(0, home)
    if os.environ.get("RACKY_PIP"):  # a imagem do Playwright traz os navegadores, mas não o pacote de Python
        browser = tempfile.mkdtemp(prefix="racky-")
        sys.path.append(browser)
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", "--target", browser, *os.environ["RACKY_PIP"].split()],
                       check=True, stdout=sys.stderr)
    from racky.places.gcp import entry
    entry.main(role)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception:
        print(json.dumps({"severity": "ERROR", "message": traceback.format_exc()}), flush=True)
        sys.exit(1)
