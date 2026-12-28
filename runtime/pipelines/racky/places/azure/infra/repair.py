"""O começo de quem conserta com o Mac fechado, numa imagem pública do Python. O Azure abre este contêiner porque há uma mensagem na fila
dele: tira a mensagem, baixa o Racky e começa. Vai inteiro dentro do molde, então só usa biblioteca padrão. Aqui não entra código do
pipeline: o juiz o tira do pedido, e roda à parte."""

import base64
import email.utils
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as xml
import zipfile

HOME = "/tmp/racky"
STORAGE = "https://{}.blob.core.windows.net/files/"
QUEUES = "https://{}.queue.core.windows.net/"
HOLD = 120  # segundos que a mensagem fica comigo: o bastante para baixar o Racky
TRIES = 3   # vezes que um pedido pode falhar antes de começar


def fetch(url, headers, missing=(), method="GET"):
    """O conteúdo, ou None quando o Azure responde um dos status de `missing`. Tropeço do Azure tenta de novo."""
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers, method=method), timeout=120) as answer:
                return answer.read()
        except urllib.error.HTTPError as error:
            error.close()
            if error.code in missing:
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


def take(queue, headers):
    """(o número do pedido, quantas vezes já foi entregue, por onde apagar), ou None sem mensagem. O que não é um número vira ""."""
    said = xml.fromstring(fetch(queue + "?numofmessages=1&visibilitytimeout=" + str(HOLD), headers)).find("QueueMessage")
    if said is None:
        return None
    try:
        order = json.loads(base64.b64decode(said.findtext("MessageText") or ""))["order"]
    except (ValueError, KeyError, TypeError):
        order = ""
    where = queue + "/" + said.findtext("MessageId") + "?" + urllib.parse.urlencode({"popreceipt": said.findtext("PopReceipt")})
    good = isinstance(order, str) and re.fullmatch("[0-9a-f]{32}", order)
    return order if good else "", int(said.findtext("DequeueCount")), where


def main():
    headers = {"authorization": "Bearer " + token(), "x-ms-version": "2023-11-03", "x-ms-date": email.utils.formatdate(usegmt=True)}
    files = STORAGE.format(os.environ["RACKY_STORAGE"])
    taken = take(QUEUES.format(os.environ["RACKY_QUEUES"]) + os.environ["RACKY_FIX"] + "/messages", headers)
    if taken is None:
        return print("There is no order.")
    order, count, message = taken
    if count > TRIES or not order or fetch(files + "repair/in/jobs/" + order + ".json", headers, (404,)) is None:
        fetch(message, headers, (400, 404), "DELETE")
        return print("This order was dropped: it cannot be read, or it did not start in " + str(TRIES) + " tries.")
    code = fetch(files + "boot/racky.zip", headers, (404,))
    if not code:
        sys.exit("The code of Racky is gone. Publish the pipeline again.")
    zipfile.ZipFile(io.BytesIO(code)).extractall(HOME + "/app")
    # Até aqui, quem morre deixa a mensagem voltar. Daqui em diante o pedido não se repete: recomeçar pagaria o mesmo conserto duas vezes.
    if fetch(message, headers, (400, 404), "DELETE") is None:
        return print("Another one has this order.")
    os.environ.update(PYTHONPATH=HOME + "/app", RACKY_ORDER=order)
    os.execv(sys.executable, [sys.executable, "-m", "racky.places.azure.entry", os.environ["RACKY_FIX"]])


if __name__ == "__main__":
    main()
