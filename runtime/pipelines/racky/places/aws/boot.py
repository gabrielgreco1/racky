"""O primeiro programa do contêiner: baixa o código do pipeline do S3 e passa a vez para `entry.py`.

Vai inteiro no comando da tarefa (`python3 -c`), quando ainda não há nenhum arquivo nosso na máquina. Por isso usa só o que vem com o Python
e repete em poucas linhas a assinatura de `sign.py`; um teste confere que as duas dão o mesmo resultado. A imagem do Playwright traz os
navegadores mas não o pacote `playwright`: ele é instalado aqui, na mesma versão da imagem.
"""
import hashlib
import hmac
import io
import json
import os
import subprocess
import sys
import time
import urllib.request
import zipfile

ROLE = "http://169.254.170.2"
HOME = "/tmp/racky"


def signed(host, path, region, keys, now):
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    scope = f"{stamp[:8]}/{region}/s3/aws4_request"
    empty = hashlib.sha256(b"").hexdigest()
    headers = {"host": host, "x-amz-content-sha256": empty, "x-amz-date": stamp, "x-amz-security-token": keys["Token"]}
    names = ";".join(headers)
    asked = "\n".join(["GET", path, "", *(f"{name}:{value}" for name, value in headers.items()), "", names, empty])
    key = f"AWS4{keys['SecretAccessKey']}".encode()
    for part in (*scope.split("/"), f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{hashlib.sha256(asked.encode()).hexdigest()}"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    who = f"Credential={keys['AccessKeyId']}/{scope}, SignedHeaders={names}, Signature={key.hex()}"
    return {**headers, "authorization": f"AWS4-HMAC-SHA256 {who}"}


def code():
    region, host = os.environ["AWS_REGION"], f"{os.environ['RACKY_BUCKET']}.s3.{os.environ['AWS_REGION']}.amazonaws.com"
    path = f"/code/{os.environ['RACKY_VERSION']}-aws.zip"
    with urllib.request.urlopen(ROLE + os.environ["AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"], timeout=10) as answer:
        keys = json.load(answer)
    request = urllib.request.Request(f"https://{host}{path}", headers=signed(host, path, region, keys, time.time()))
    with urllib.request.urlopen(request, timeout=60) as answer:
        return answer.read()


def main():
    for wait in (1, 3, 9, 0):
        try:
            zipfile.ZipFile(io.BytesIO(code())).extractall(HOME)
            break
        except OSError:
            if not wait:
                raise
            time.sleep(wait)
    version = os.environ.get("RACKY_PLAYWRIGHT")
    if version:
        pip = [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", f"playwright=={version}"]
        subprocess.run(pip, check=True, timeout=300)
    sys.path.insert(0, HOME)
    os.chdir(HOME)
    from racky.places.aws.entry import main as work
    return work("job")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        line = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "level": "ERROR", "errorType": type(error).__name__,
                "message": f"The container did not start: {error}"}
        print(json.dumps(line))
        sys.exit(1)
