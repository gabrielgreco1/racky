"""O certificado da caixa de e-mail, feito na hora com o openssl que já está no computador."""

from __future__ import annotations

import secrets
import shutil
import subprocess
from pathlib import Path

HOST = "mail.northwindbikes.localhost"
_PAPERS = f"""[req]
distinguished_name = name
prompt = no
[name]
CN = Northwind Bikes Mail
[authority]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:{HOST}, DNS:localhost, IP:127.0.0.1
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
"""


def openssl() -> str | None:
    return shutil.which("openssl") or shutil.which("openssl", path="/usr/bin:/opt/homebrew/bin:/usr/local/bin")


def certificate(folder: Path) -> tuple[Path, Path] | None:
    """Certificado do servidor (com a chave) e o de quem o assinou, feitos agora. None quando este computador não tem openssl.

    A chave de quem assina é apagada em seguida: quem confiar neste `ca.pem` confia só neste servidor, e nele por um mês.
    """
    tool = openssl()
    if not tool:
        return None
    folder.mkdir(mode=0o700)
    (folder / "papers").write_text(_PAPERS)

    def run(*words: str) -> None:
        done = subprocess.run([tool, *words], cwd=folder, env={"PATH": "/usr/bin:/bin", "HOME": str(folder)}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError(f"openssl could not make the certificate: {done.stderr.strip()[-300:]}")
    for name in ("ca", "mail"):
        run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", f"{name}.key")
    month = ("-sha256", "-days", "30")
    run("req", "-x509", "-new", "-key", "ca.key", *month, "-config", "papers", "-extensions", "authority", "-out", "ca.pem")
    run("req", "-new", "-key", "mail.key", "-config", "papers", "-subj", f"/CN={HOST}", "-out", "mail.csr")
    run("x509", "-req", "-in", "mail.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-set_serial", str(secrets.randbits(63)), *month,
        "-extfile", "papers", "-extensions", "server", "-out", "mail.crt")
    both = folder / "mail.pem"
    both.touch(0o600)
    both.write_bytes((folder / "mail.crt").read_bytes() + (folder / "mail.key").read_bytes())
    for name in ("ca.key", "mail.key", "mail.csr", "mail.crt", "papers"):
        (folder / name).unlink()
    return both, folder / "ca.pem"
