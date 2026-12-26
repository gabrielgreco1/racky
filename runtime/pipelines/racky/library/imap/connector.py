"""Qualquer caixa de e-mail que fale IMAP: iCloud, Yahoo, Fastmail, a do site, a do servidor da empresa.

A pasta abre só para leitura e o texto vem com PEEK: nada fica marcado como lido. A posição é o número da pasta (UIDVALIDITY) e o maior
UID visto. Quando o servidor numera tudo de novo, o que chegou desde a última visita é procurado por data e `recent` tira o já entregue.
"""

import base64
import contextlib
import datetime as dt
import functools
import hashlib
import imaplib
import re
import ssl

import racky_mail
from racky import http

SPAN = 50_000                  # e-mails por busca: a resposta vem numa linha só, e o Python lê até 1 MB por linha
BATCH = 200                    # cabeçalhos por pedido
MAX_MAIL = 36 * 1024 * 1024    # um arquivo de 25 MB ocupa isto dentro de um e-mail
HEAD = "INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT)]<0.16000>"
LATER = re.compile(r"\[(UNAVAILABLE|INUSE|LIMIT|OVERQUOTA|SERVERBUG|THROTTLED)\]|\* BYE|too many|again later", re.IGNORECASE)
CODE = re.compile(r"\[[A-Z][^\]]*\] ?|^Tunnel connection failed: \d+ ")  # `[AUTHENTICATIONFAILED]`, `[Errno 61]`: não é para quem lê
LISTED = re.compile(rb'\([^)]*\) (?:"(\\?[^"]|\\")"|NIL) ')  # antes do nome de cada pasta, com o sinal que separa: `(\HasNoChildren) "/" INBOX`


def test(ctx):
    with _open(ctx):
        return {"account": ctx.values["user"]}


def fetch(ctx):
    rules = racky_mail.Rules(ctx)
    with _open(ctx) as mail:
        top = _place(ctx, mail)
        yield from racky_mail.deliver(ctx, rules, _new(ctx, mail, rules, top))


def _place(ctx, mail):
    """Continua de onde parou. Pasta nova começa no fim; a mesma pasta numerada de novo, pela data. Devolve o maior UID de agora."""
    here = {"folder": _folder(ctx), "validity": _number(mail, "UIDVALIDITY")}
    top = (_number(mail, "UIDNEXT") or max(_search(mail, "UID *"), default=0) + 1) - 1
    old = ctx.cursor or {}
    if any(old.get(name) != value for name, value in here.items()):
        if old.get("folder") == here["folder"]:
            ctx.cursor = {**old, **here, "since": racky_mail.again(ctx)}
        else:
            ctx.cursor = racky_mail.start(ctx, **here)
        ctx.cursor["uid"] = 0 if ctx.cursor["since"] else top
    return top


def _new(ctx, mail, rules, top):
    """`(posição, id, ler)` de cada e-mail depois da posição, do mais velho ao mais novo.

    O filtro não vai na busca: cada servidor compara `FROM` e `SUBJECT` de um jeito quando o cabeçalho vem cifrado.
    """
    last, since, when = ctx.cursor["uid"], ctx.cursor["since"] or 0, ""
    if since:  # o servidor só compara o dia, no fuso dele: pede um a mais, e a hora certa é conferida aqui
        when = " SINCE " + imaplib.Time2Internaldate(dt.datetime.fromtimestamp(since - racky_mail.DAY, dt.timezone.utc))[1:12]
    for low, high in _spans(mail, last, top):
        uids = sorted(uid for uid in _search(mail, f"UID {low}:{high}{when}") if uid > last)  # "9:*" traz o último, mesmo que ele seja o 5
        for start in range(0, len(uids), BATCH):
            heads = _heads(ctx, mail, uids[start:start + BATCH])
            for last in uids[start:start + BATCH]:
                size, head = heads.get(last) or (0, None)  # apagado depois da busca
                fits = head and head["received_at"].timestamp() >= since and rules.head(head)
                yield {"uid": last}, fits and head["message_id"], functools.partial(_read, ctx, mail, last, size, head)
        if high != "*":  # mesmo sem achar nada: a visita que parar aqui não recomeça a caixa
            last = high
            yield {"uid": last}, None, None
    yield {"uid": max(top, last), "since": None}, None, None


def _spans(mail, last, top):
    """`(do UID, ao UID)`, cada faixa com até SPAN e-mails. Os números têm buracos, às vezes de bilhões: quem diz onde cortar é a posição
    na pasta, que não tem."""
    count, ends = _number(mail, "EXISTS") or 0, []
    if top - last > SPAN and count > SPAN:
        places = ",".join(map(str, range(SPAN, count, SPAN)))
        ends = sorted(int(found[1]) for one in _done(mail, mail.fetch(places, "(UID)")) if (found := re.search(rb"\bUID (\d+)", one)))
    for end in ends:
        if end > last:
            yield last + 1, end
            last = end
    yield last + 1, "*"


def _heads(ctx, mail, uids):
    """`{uid: (tamanho, e-mail ainda sem texto)}`. A hora é a do servidor: a do cabeçalho `Date` é escrita por quem manda."""
    found = {}
    for about, text in _fetched(mail, ",".join(map(str, uids)), HEAD):
        uid, size, when = (re.search(what, about) for what in (rb"\bUID (\d+)", rb"RFC822\.SIZE (\d+)", rb'INTERNALDATE "([^"]+)"'))
        if not uid or not size:
            continue  # aviso solto do servidor, como um e-mail que alguém marcou agora
        head = racky_mail.parse(text)
        try:
            at = dt.datetime.strptime(when[1].decode().strip(), "%d-%b-%Y %H:%M:%S %z")
        except (TypeError, ValueError):
            at = dt.datetime.fromtimestamp(ctx.now, dt.timezone.utc)
        # O Message-ID é de quem manda: falta, repete e pode copiar o de outro e-mail. Com a hora do servidor junto, um não apaga o outro.
        # Sem ele, o tamanho separa os dois relatórios que um robô mandou no mesmo segundo.
        mine = b"" if (head["message-id"] or "").strip() else b"%d " % int(size[1])
        id = hashlib.sha256(b"%d " % at.timestamp() + mine + text).hexdigest()[:32]
        found[int(uid[1])] = int(size[1]), racky_mail.mail(id, *racky_mail.sender(head["from"]), head["subject"], at)
    return found


def _read(ctx, mail, uid, size, head):
    """O e-mail inteiro. De um grande demais vem só o começo, onde está o texto, e os arquivos ficam com o aviso."""
    large = size > MAX_MAIL
    raw = next((text for _, text in _fetched(mail, uid, "BODY.PEEK[]<0.262144>" if large else "BODY.PEEK[]") if text), None)
    if raw is None:
        return None  # apagado depois da busca
    head["text"], files = racky_mail.open_mime(ctx, raw)
    if large:
        files = [(name, None, f"came in an e-mail of {size // 1048576} MB, which is too large.") for name, *_ in files]
    return head, files


# Conexão -------------------------------------------------------------------------------------------------------------------------
class _Mailbox(imaplib.IMAP4):
    """O cliente do Python saindo pela porta do motor, que confere o endereço, com o TLS do sistema, que confere o certificado."""

    def __init__(self, ctx, host, port):
        self._ctx = ctx
        super().__init__(host, port, timeout=30)

    def _create_socket(self, timeout):
        return http.tls().wrap_socket(self._ctx.dial(self.host, self.port, timeout), server_hostname=self.host)

    def __exit__(self, *_):
        for end in (self.logout, self.shutdown):  # o servidor pode já ter desligado: isso não pode esconder o erro de verdade
            with contextlib.suppress(OSError, self.error):
                end()


@contextlib.contextmanager
def _open(ctx):
    """A caixa aberta na pasta pedida. Todo erro sai dito como o motor entende: vale repetir, entrar de novo ou parar."""
    host, _, port = ctx.values["host"].strip().lower().partition(":")
    try:
        with _Mailbox(ctx, host, int(port or 993)) as mail:
            _sign_in(ctx, mail, host)
            _choose(ctx, mail)
            yield mail
    except ssl.SSLCertVerificationError as error:
        ctx.stop(f"{host} did not prove who it is ({error.verify_message}), so nothing was sent to it. Check the name of the mail server.")
    except (OSError, imaplib.IMAP4.abort) as error:
        ctx.retry(f"{host} is not answering: {_why(error)}. If this goes on, check the name of the mail server.")
    except imaplib.IMAP4.error as error:
        (ctx.retry if LATER.search(_said(error)) else ctx.stop)(f"{host} refused a request: {CODE.sub('', _said(error))}")


def _sign_in(ctx, mail, host):
    """Senha de app, ou o token de um login OAuth. PLAIN aceita qualquer letra na senha; LOGIN é para o servidor que só tem ele."""
    user, password, token = (str(ctx.values.get(name) or "") for name in ("user", "password", "access_token"))
    try:
        if token:
            proof = iter([f"user={user}\1auth=Bearer {token}\1\1"])
            mail.authenticate("XOAUTH2", lambda _: next(proof, ""))  # ao recusar, o servidor manda o motivo e espera uma linha vazia
        elif "AUTH=PLAIN" in mail.capabilities or not (user + password).isascii():
            mail.authenticate("PLAIN", lambda _: f"\0{user}\0{password}")
        else:
            mail.login(_quoted(user), password)
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error as error:
        said = _said(error).replace(token or password or "\0", "...")
        text = CODE.sub("", said)
        if LATER.search(said):
            ctx.retry(f"{host} is not taking sign-ins now: {text}")
        hint = "" if token else " (Most mailboxes want an app password here. For Outlook, use its own connector.)"
        ctx.sign_in(f"{host} did not accept the sign-in: {text}{hint}")


def _choose(ctx, mail):
    """O nome como a pessoa o escreve nas outras caixas: sem ligar para maiúscula, com `/`, e com ou sem a INBOX na frente."""
    folder = _folder(ctx)
    how, said = mail.select(_quoted(_coded(folder)), readonly=True)
    if how != "OK" and not LATER.search(_text(said)):
        alike = {one.casefold().removeprefix("inbox/"): name for one, name in _folders(mail).items()}
        if name := alike.get(folder.casefold().removeprefix("inbox/")):
            how, said = mail.select(_quoted(name), readonly=True)
    if how != "OK":
        if LATER.search(_text(said)):
            ctx.retry(f"The mail server cannot open the folder now: {CODE.sub('', _text(said))}")
        ctx.stop(f'There is no folder "{folder[:60]}" in this mailbox. It has: {", ".join(list(_folders(mail))[:30]) or "none"}.')


def _folders(mail):
    """`{"INBOX/Suppliers": "INBOX.Suppliers"}`: o nome para gente, com o separador trocado por `/`, e o nome no servidor."""
    found = {}
    for one in filter(None, mail.list()[1]):
        head, name = one if isinstance(one, tuple) else (one, LISTED.sub(b"", one).strip(b'"').replace(b'\\"', b'"').replace(b"\\\\", b"\\"))
        between, name = LISTED.match(head), name.decode("utf-8", "replace")
        shown = racky_mail.words(_decoded(name))
        found[shown.replace(between[1].decode()[-1], "/") if between and between[1] else shown] = name
    return found


def _folder(ctx):
    return str(ctx.config.get("folder") or "INBOX").strip()


# Protocolo -----------------------------------------------------------------------------------------------------------------------
def _number(mail, name):
    found = mail.response(name)[1][0]
    return int(found) if found else None


def _search(mail, asked):
    return [int(uid) for line in _answer(mail, "SEARCH", asked) for uid in line.split() if uid.isdigit()]


def _fetched(mail, uids, items):
    """`[(atributos, texto)]`. O texto chega separado dos atributos: nada escrito num e-mail consegue se passar por um."""
    found = []
    for piece in _answer(mail, "FETCH", str(uids), f"({items})"):
        if isinstance(piece, tuple):
            found.append(piece)
        elif re.match(rb"\d+ \(", piece):
            found.append((piece, b""))
        elif found:  # o que vem depois do texto: alguns servidores põem o UID aqui
            found[-1] = found[-1][0] + piece, found[-1][1]
    return found


def _answer(mail, *asked):
    return _done(mail, mail.uid(*asked))


def _done(mail, answer):
    how, data = answer
    if how != "OK":
        raise mail.abort(_text(data))
    return [one for one in data if one]


def _why(error):
    error = error.__cause__ or error  # no Mac quem disca é o intermediário, e a frase dele vem na causa
    if "not known" in str(error):  # "nodename nor servname provided, or not known" no Mac, "Name or service not known" no Linux
        return "the address was not found"
    if isinstance(error, ssl.SSLError) or "EOF" in str(error):  # o `imaplib` diz `command: UID => socket error: EOF`
        return "the connection was cut"
    return CODE.sub("", _said(error)).rstrip(".")


def _said(error):
    return _text(error.args) if error.args and isinstance(error.args[0], bytes) else str(error)


def _text(lines):
    return b" ".join(one for one in lines if one).decode("utf-8", "replace")[:300]


def _quoted(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _coded(name):
    """`Relatórios` vira `Relat&APM-rios`: o IMAP escreve nome de pasta num UTF-7 só dele (RFC 3501, 5.1.3)."""
    def one(found):
        return "&" + base64.b64encode(found[0].encode("utf-16-be")).decode().rstrip("=").replace("/", ",") + "-"
    return re.sub(r"[^\x20-\x7e]+", one, name.replace("&", "&-"))


def _decoded(name):
    def one(found):
        return base64.b64decode(found[1].replace(",", "/") + "===").decode("utf-16-be", "replace") if found[1] else "&"
    return re.sub(r"&([^-]*)-", one, name)
