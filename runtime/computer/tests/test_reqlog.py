import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from racky_egress import reqlog as rl  # noqa: E402


def make(tmp, secrets=(), quota=rl.DEFAULT_BODY_QUOTA):
    return rl.ReqLog(Path(tmp), rl.Redactor(secrets), quota)


class Redaction(unittest.TestCase):
    def test_headers_by_name(self):
        r = rl.Redactor()
        out = dict((k, v) for k, v in r.headers([("Authorization", "Bearer abc"), ("Cookie", "s=1"), ("Set-Cookie", "s=2"),
                                                 ("Proxy-Authorization", "Basic xxx"), ("X-Api-Key", "k"), ("X-Auth-Token", "t"),
                                                 ("Accept", "text/html")]))
        for name in ["Authorization", "Cookie", "Set-Cookie", "Proxy-Authorization", "X-Api-Key", "X-Auth-Token"]:
            self.assertEqual(out[name], rl.REDACTED)
        self.assertEqual(out["Accept"], "text/html")

    def test_configured_header_names(self):
        r = rl.Redactor(extra_headers=["X-Custom-Secret"])
        self.assertEqual(r.headers([("x-custom-secret", "v")])[0][1], rl.REDACTED)

    def test_query_and_tokens(self):
        r = rl.Redactor()
        u = r.url("http://x.test/a?q=1&api_key=SUPERSECRET&token=abc123&page=2&sig=zzz")
        self.assertNotIn("SUPERSECRET", u)
        self.assertNotIn("abc123", u)
        self.assertNotIn("zzz", u)
        self.assertIn("q=1", u)
        self.assertIn("page=2", u)
        for secret in ["sk-ant-api03-abcdefghijkl", "ghp_abcdefghijklmnopqrstuv", "github_pat_11ABCDEFG0abcdefghijklmn", "AKIAABCDEFGHIJKLMNOP",
                       "Bearer abcdef123456", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"]:
            self.assertNotIn(secret.split(" ")[-1], r.text(f"x {secret} y"), secret)

    def test_prose_not_destroyed(self):
        r = rl.Redactor()
        text = "Basic information about Bearer authentication and tokens"
        self.assertEqual(r.text(text), text)

    def test_userinfo_in_url(self):
        r = rl.Redactor()
        self.assertEqual(r.url("http://user:pass@host.test/p"), f"http://{rl.REDACTED}@host.test/p")

    def test_configured_secret_values(self):
        r = rl.Redactor(["hunter2-password", "apikey123"])
        self.assertEqual(r.text("pw=hunter2-password and apikey123 ok"), f"pw={rl.REDACTED} and {rl.REDACTED} ok")

    def test_short_secrets_ignored(self):
        self.assertEqual(rl.Redactor(["a"]).text("banana"), "banana")


class BodyKeys(unittest.TestCase):
    """Senha digitada num login nunca fica no log: a chave decide, em JSON, formulário, multipart, GraphQL e XML (12/2026).
    A regra é a do app (SensitiveBody.swift) ou mais dura; `HostParity` repete os casos de SensitiveBodyTests.swift."""

    def body(self, text, secrets=()):
        return rl.Redactor(secrets).body(text.encode()).decode()

    def test_key_rule(self):
        sensitive = ["password", "Password", "PASSWORD", "user_password", "newPassword", "passwd", "pwd", "userPwd", "pass", "user_pass",
                     "loginPass", "pw", "secret", "client_secret", "token", "csrfToken", "access_token", "api_key", "apiKey", "x-api-key",
                     "otp", "otp_code", "smsOtp", "totp", "pin", "newPIN", "card[pin]", "cardNumber", "card_number", "ccnum", "cc_number",
                     "cvv", "cvv2", "cardCvc", "csc", "securityCode", "verification_code", "pan", "mfa", "auth", "authorization",
                     "credentials", "sessionId", "private_key", "passphrase", "passcode", "signature", "session", "cookie", "jwt", "ssn",
                     # palavras curtas valem em qualquer posição, como no app
                     "pass_rate", "pin_count", "auth_url", "mfa_enabled", "has_password", "max_tokens",
                     # só deste lado: sigla colada, dígitos no fim, outros idiomas
                     "OTPCode", "pin2", "2fa", "cvn", "twoFactorCode", "pincode", "senha", "txtSenha", "senhaAtual", "confirmasenha",
                     "contrasena", "contraseña", "clave", "passwort", "kennwort"]
        for name in sensitive:
            self.assertTrue(rl.sensitive_key(name), name)
        harmless = ["email", "username", "passenger", "bypass", "compass", "pinned", "pinterest", "shipping", "opinion", "expand", "author",
                    "oauth", "keyword", "key", "monkey", "footprint", "hotpotato", "design", "sessions", "code", "country_code", "number",
                    "card", "title", "desenho", "id", "name", "q", "page", ""]
        for name in harmless:
            self.assertFalse(rl.sensitive_key(name), name)
        self.assertTrue(rl.sensitive_key("x" * 300 + "_password"))  # sem teto de tamanho
        # Campo de formulário e de query: também a lista antiga, por pedaço do nome (mais larga que a do app).
        for name in ("key", "api-key", "sig", "X-Amz-Signature", "sessions", "authuser"):
            self.assertTrue(rl.sensitive_field(name), name)
        self.assertFalse(rl.sensitive_field("page"))

    def test_json_login_body(self):
        out = self.body('{"email":"ana@x.test","password":"hunter2"}')
        self.assertEqual(out, '{"email":"ana@x.test","password":"[redacted]"}')

    def test_json_nested_case_insensitive_and_any_value_type(self):
        source = json.dumps({"user": {"name": "ana", "Password": "p\"w}1", "profile": {"newPIN": 4321, "otp_code": "998877", "cvv": 123,
                                                                                     "cardNumber": "4111 1111 1111 1111"}},
                             "items": [{"Token": "tok-1"}, {"secret": None, "has_password": True, "pass": ""}],
                             "usage": {"max_tokens": 4096, "page": 2}, "credentials": {"u": "ana", "p": ["x", {"y": "}"}]},
                             "after": "kept"})
        out = json.loads(self.body(source))
        self.assertEqual(out["user"], {"name": "ana", "Password": rl.REDACTED, "profile": {
            "newPIN": rl.REDACTED, "otp_code": rl.REDACTED, "cvv": rl.REDACTED, "cardNumber": rl.REDACTED}})
        # Como no app, o tipo do valor não importa: número, true/false, null e "" também somem.
        self.assertEqual(out["items"], [{"Token": rl.REDACTED}, {"secret": rl.REDACTED, "has_password": rl.REDACTED, "pass": rl.REDACTED}])
        self.assertEqual(out["usage"], {"max_tokens": rl.REDACTED, "page": 2})
        self.assertEqual((out["credentials"], out["after"]), (rl.REDACTED, "kept"))

    def test_json_pretty_printed_truncated_and_inside_other_text(self):
        self.assertNotIn("hunter2", self.body('{\n  "password" : \n    "hunter2",\n  "a": 1\n}'))
        self.assertEqual(self.body('{"a":1,"password":"hunter2hunter2 cut at the 64 KiB lim'), '{"a":1,"password":"[redacted]"')
        self.assertEqual(self.body('{"a":1,"credentials":{"u":"ana","p":"hunter2'), '{"a":1,"credentials":"[redacted]"')
        page = self.body('<script>window.__DATA__ = {"csrfToken":"abc123","title":"Login"};</script>')
        self.assertEqual(page, '<script>window.__DATA__ = {"csrfToken":"[redacted]","title":"Login"};</script>')
        # Uma string que contém `":` não desalinha a leitura: o que vem depois continua sendo lido como chave e valor.
        self.assertEqual(self.body('{"note":"say \\"hi\\": no","pin":"1234","z":"a\\\\"}'), '{"note":"say \\"hi\\": no","pin":"[redacted]","z":"a\\\\"}')

    def test_json_inside_a_json_string(self):
        inner = json.dumps({"password": 'hu"nter2', "pin": 4321, "n": 1})
        out = json.loads(self.body(json.dumps({"payload": inner, "k": 2})))
        self.assertEqual(json.loads(out["payload"]), {"password": rl.REDACTED, "pin": rl.REDACTED, "n": 1})

    def test_form_first_field_and_others(self):
        self.assertEqual(self.body("password=hunter2&user=ana"), "password=[redacted]&user=ana")
        self.assertEqual(self.body("user=ana&pin=1234&next=%2Fhome"), "user=ana&pin=[redacted]&next=%2Fhome")
        self.assertEqual(self.body("user%5Bpassword%5D=hunter2&user%5Bemail%5D=a%40x.test"), "user%5Bpassword%5D=[redacted]&user%5Bemail%5D=a%40x.test")
        self.assertEqual(self.body("otp=123456"), "otp=[redacted]")
        self.assertEqual(self.body("card%5Bnumber%5D=4111111111111111&card%5Bcvc%5D=123&card%5Bexp_month%5D=12"),
                         "card%5Bnumber%5D=[redacted]&card%5Bcvc%5D=[redacted]&card%5Bexp_month%5D=12")
        # A lista antiga da query continua valendo para os outros campos, e agora também para o primeiro.
        self.assertEqual(self.body("key=abc&q=1"), "key=[redacted]&q=1")
        # JSON dentro de um campo: o campo inteiro some.
        self.assertEqual(self.body("payload=%7B%22password%22%3A%22hunter2%22%7D&a=1"), "payload=[redacted]&a=1")
        self.assertEqual(self.body("q=hello+world&page=2"), "q=hello+world&page=2")
        # text/plain, um campo por linha, e a query de uma URL citada no corpo.
        self.assertEqual(self.body("user=ana\npassword=hunter2\n"), "user=ana\npassword=[redacted]\n")
        self.assertEqual(self.body("see https://x.test/cb?state=1&pin=4321 now"), "see https://x.test/cb?state=1&pin=[redacted] now")

    def test_multipart_fields(self):
        boundary = "----WebKitFormBoundaryAbC123"
        source = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"username\"\r\n\r\nana\r\n"
                  f"--{boundary}\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\nhunter2\r\n--line2\r\n"
                  f"--{boundary}\r\nContent-Disposition: form-data; name=\"doc\"; filename=\"password.txt\"\r\nContent-Type: text/plain\r\n\r\nfile text\r\n"
                  f"--{boundary}\r\nContent-Disposition: form-data; name=\"otp\"\r\n\r\n123456\r\n--{boundary}--\r\n")
        out = self.body(source)
        self.assertNotIn("hunter2", out)
        self.assertNotIn("line2", out)  # o valor vai até o PRÓXIMO limite, mesmo com "\r\n--" dentro
        self.assertNotIn("123456", out)
        self.assertIn('name="username"\r\n\r\nana\r\n', out)
        self.assertIn('name="password"\r\n\r\n[redacted]\r\n', out)
        self.assertIn("file text", out)  # o NOME do arquivo não é o nome do campo
        self.assertTrue(out.endswith(f"--{boundary}--\r\n"))
        cut = self.body(f"--{boundary}\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\nhunter2hunter2 cut he")
        self.assertNotIn("hunter2", cut)
        # Sem a primeira linha do limite (preâmbulo): a regra do app pega pela própria parte.
        loose = self.body("preamble\r\n--b\r\nContent-Disposition: form-data; name=\"pin\"\r\n\r\n4321\r\n--b--\r\n")
        self.assertEqual(loose, "preamble\r\n--b\r\nContent-Disposition: form-data; name=\"pin\"\r\n\r\n[redacted]\r\n--b--\r\n")

    def test_url_query_and_fragment(self):
        r = rl.Redactor()
        self.assertEqual(r.url("https://x.test/login?pin=1234&q=1&pass=zz&otp=99"), "https://x.test/login?pin=[redacted]&q=1&pass=[redacted]&otp=[redacted]")
        self.assertEqual(r.url("https://x.test/cb#access_token=abc.def&state=1"), "https://x.test/cb#access_token=[redacted]&state=1")
        self.assertEqual(r.url("https://x.test/a?page=2#section"), "https://x.test/a?page=2#section")

    def test_redaction_is_idempotent(self):
        r = rl.Redactor()
        for source in ('{"password":"hunter2","pin":1234,"credentials":{"a":1},"p":"{\\"otp\\":1}"}', "password=hunter2&user=ana",
                       "<a><password>x</password></a>", 'mutation { login(password: "x") }'):
            once = r.body(source.encode())
            self.assertEqual(r.body(once), once)

    def test_ordinary_bodies_are_untouched(self):
        for source in ('{"email":"ana@x.test","name":"Ana","page":2,"filters":{"author":"x","keyword":"y"}}', "plain text with = and & signs",
                       "<html><body>password: hunter2</body></html>", "a=1&b=2", '{"ts":1700000000000,"order":1234567890123456}',
                       "<order><id>7</id><note>pin the map</note></order>", 'query { search(q: "pin code", author: "ana") { id } }'):
            self.assertEqual(self.body(source), source, source)

    def test_response_bodies_keep_the_key_values(self):
        """Como no app, a regra das chaves é só dos corpos de REQUISIÇÃO (o que alguém digitou). A resposta passa pela redação de
        sempre: valores configurados, query sensível e padrões de token."""
        r = rl.Redactor(["proxy-pass-123"])
        source = b'{"ok":true,"token":"kept-in-responses","next":"/p?page=2&api_key=SUPERSECRET","via":"proxy-pass-123","k":"sk-ant-api03-abcdefghijkl"}'
        out = r.body(source, "response").decode()
        self.assertIn('"token":"kept-in-responses"', out)
        for gone in ("SUPERSECRET", "proxy-pass-123", "sk-ant-api03"):
            self.assertNotIn(gone, out)
        self.assertNotIn("kept-in-responses", r.body(source, "request").decode())

    def test_hostile_bodies_stay_fast(self):
        r = rl.Redactor()
        for piece in ('"\\', '"', '\\"', '"password":{', '\\"pin\\":\\"b\\\\', 'Content-Disposition: form-data; name="a"\r\nX: y\r\n', "<a ", 'a: "\\', "1234 5678 "):
            body = (piece * (70000 // len(piece)))[:rl.REQUEST_BODY_LIMIT].encode()
            started = time.monotonic()
            r.body(body)
            self.assertLess(time.monotonic() - started, 1.0, piece)


class HostParity(unittest.TestCase):
    """Os casos de Packages/RackyKit/Tests/CoreTests/Computers/Traffic/SensitiveBodyTests.swift: o que o app esconde ao mostrar um
    corpo, este lado já esconde ao gravar."""

    def body(self, text):
        return rl.Redactor().body(text.encode()).decode()

    def test_json_keys_at_any_depth(self):
        out = self.body('{"email":"ana@example.com","password":"hunter2","profile":{"newPassword":"n3w","PIN":1234,"otp":"998877",'
                        '"shipping":"Rua 1"},"items":[{"csrf_token":"abc","q":"phoenix"}],"card":{"cvv":"123","holder":"Ana"},'
                        '"credentials":{"user":"ana","value":"s3cr3t"}}')
        for secret in ("hunter2", "n3w", "1234", "998877", "abc", '"123"', "s3cr3t"):
            self.assertNotIn(secret, out)
        for kept in ('"email":"ana@example.com"', '"shipping":"Rua 1"', '"q":"phoenix"', '"holder":"Ana"', '"password":"[redacted]"',
                     '"PIN":"[redacted]"', '"credentials":"[redacted]"'):
            self.assertIn(kept, out)
        plain = '{"q":"phoenix","keyword":"design author","page":2,"when":"12:30"}'
        self.assertEqual(self.body(plain), plain)

    def test_truncated_escaped_and_graphql(self):
        cut = self.body('{"user":"ana","passwd":"hunter2-and-then-the-body-was-cu')
        self.assertNotIn("hunter2", cut)
        self.assertIn('"user":"ana"', cut)
        nested = self.body('{"payload":"{\\"login\\":\\"ana\\",\\"password\\":\\"hunter2\\"}"}')
        self.assertNotIn("hunter2", nested)
        self.assertIn("ana", nested)
        graphql = self.body('{"query":"mutation { login(email: \\"ana@example.com\\", password: \\"hunter2\\") { id } }"}')
        self.assertNotIn("hunter2", graphql)
        self.assertIn("ana@example.com", graphql)
        self.assertEqual(self.body("mutation { login(user: \"ana\", password: \"hunter2\", pin: 'x1') }"),
                         "mutation { login(user: \"ana\", password: \"[redacted]\", pin: '[redacted]') }")

    def test_forms_multipart_and_xml(self):
        self.assertEqual(self.body("password=hunter2&email=ana%40example.com&remember=1"), "password=[redacted]&email=ana%40example.com&remember=1")
        self.assertEqual(self.body("email=ana%40example.com&user%5Bpassword%5D=hunter2&card[number]=4242+4242+4242+4242&card[cvc]=123&q=shoes"),
                         "email=ana%40example.com&user%5Bpassword%5D=[redacted]&card[number]=[redacted]&card[cvc]=[redacted]&q=shoes")
        multipart = ("--XyZ\r\nContent-Disposition: form-data; name=\"email\"\r\n\r\nana@example.com\r\n--XyZ\r\n"
                     "Content-Disposition: form-data; name=\"password\"\r\n\r\nhunter2\r\n--XyZ\r\n"
                     "Content-Disposition: form-data; name=\"avatar\"; filename=\"a.txt\"\r\nContent-Type: text/plain\r\n\r\nhello\r\n--XyZ--\r\n")
        out = self.body(multipart)
        self.assertNotIn("hunter2", out)
        for kept in ("ana@example.com", "hello", 'name="password"\r\n\r\n[redacted]\r\n--XyZ'):
            self.assertIn(kept, out)
        self.assertEqual(self.body("<login><user>ana</user><Password>hunter2</Password></login>"),
                         "<login><user>ana</user><Password>[redacted]</Password></login>")
        self.assertEqual(self.body('<soap:Body><wsse:Password Type="x">hunter2</wsse:Password></soap:Body>'),
                         '<soap:Body><wsse:Password Type="x">[redacted]</wsse:Password></soap:Body>')

    def test_card_numbers_under_any_key(self):
        out = self.body('{"card":{"number":"4242 4242 4242 4242","exp":"12/30"},"ts":1700000000000,"order":1234567890123456}')
        self.assertNotIn("4242 4242", out)
        for kept in ('"exp":"12/30"', "1700000000000", "1234567890123456"):
            self.assertIn(kept, out)
        self.assertTrue(rl.is_card_number([3, 7, 8, 2, 8, 2, 2, 4, 6, 3, 1, 0, 0, 0, 5]))  # Amex de teste
        self.assertFalse(rl.is_card_number([4, 2, 4, 2, 4, 2, 4, 2, 4, 2, 4, 2, 4, 2, 4, 3]))  # Luhn errado
        self.assertEqual(self.body("n=4111-1111-1111-1111&m=5555%205555%205555%204444"), "n=[redacted]&m=[redacted]")

    def test_key_rules(self):
        for key in ("password", "Passwd", "user_pwd", "clientSecret", "access_token", "x-api-key", "otp", "userPIN", "card[cvv]", "cardNumber",
                    "auth", "SESSION", "pass"):
            self.assertTrue(rl.sensitive_key(key), key)
        for key in ("shipping", "author", "design", "keyword", "pinterest", "compass", "email", "q", "sessions", ""):
            self.assertFalse(rl.sensitive_key(key), key)

    def test_lists_contain_the_host_lists(self):
        """Cópia literal de `fragments` e `words` do app em 12/2026: tirar um nome daqui é ficar mais frouxo que o app."""
        fragments = ["password", "passwd", "passphrase", "passcode", "pwd", "secret", "token", "apikey", "accesskey", "secretkey", "privatekey",
                     "authkey", "credential", "cardnumber", "cardnum", "cardno", "ccnumber", "ccnum", "creditcard", "debitcard", "securitycode",
                     "cvv", "cvc", "signature", "authorization", "sessionid", "sessid", "onetimecode", "verificationcode", "smscode", "authcode",
                     "mfacode", "factorcode"]
        words = ["pass", "pw", "pswd", "psw", "otp", "totp", "mfa", "pin", "csc", "pan", "ssn", "sig", "auth", "session", "cookie", "jwt", "bearer"]
        self.assertEqual(sorted(rl.KEY_FRAGMENTS), sorted(fragments))
        self.assertEqual(sorted(rl.KEY_WORDS), sorted(words))
        for name in fragments + words:
            self.assertTrue(rl.sensitive_key(name), name)
            self.assertTrue(rl.sensitive_key("x_" + name + "_y"), name)


class Permissions(unittest.TestCase):
    def test_log_bodies_and_directory_are_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = make(tmp)
            log.append({"method": "GET", "url": "http://x.test/"})
            log.write_body("01TEST", "response", b"hello", 100)
            self.assertEqual(log.file.stat().st_mode & 0o777, 0o600)
            self.assertEqual((log.bodies / "01TEST.response.txt").stat().st_mode & 0o777, 0o600)
            self.assertEqual(log.bodies.stat().st_mode & 0o777, 0o700)


class Chain(unittest.TestCase):
    def test_append_chain_and_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = make(tmp)
            for i in range(5):
                log.append({"source": "egress", "url": f"http://x/{i}"})
            ok, line = rl.verify_chain(log.file)
            self.assertTrue(ok and line is None)
            first = json.loads(log.file.read_text().splitlines()[0])
            self.assertEqual(first["prev_sha256"], rl.GENESIS)

    def test_tamper_detected_with_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = make(tmp)
            for i in range(5):
                log.append({"url": f"http://x/{i}"})
            lines = log.file.read_text().splitlines()
            lines[2] = lines[2].replace("http://x/2", "http://x/9")
            log.file.write_text("\n".join(lines) + "\n")
            self.assertEqual(rl.verify_chain(log.file), (False, 4))  # a linha 3 mudou: a 4 não encaixa mais

    def test_deleted_line_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = make(tmp)
            for i in range(4):
                log.append({"url": str(i)})
            lines = log.file.read_text().splitlines()
            del lines[1]
            log.file.write_text("\n".join(lines) + "\n")
            self.assertFalse(rl.verify_chain(log.file)[0])

    def test_recover_continues_chain_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            make(tmp).append({"n": 1})
            again = make(tmp)
            again.append({"n": 2})
            self.assertEqual(rl.verify_chain(again.file), (True, None))
            self.assertEqual(again.count, 2)

    def test_ulids_sort_by_time(self):
        a, b = rl.new_ulid(1000), rl.new_ulid(2000)
        self.assertEqual(len(a), 26)
        self.assertLess(a, b)


class Bodies(unittest.TestCase):
    def test_body_limited_redacted_and_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = make(tmp, secrets=["my-proxy-password"])
            data = b"hello my-proxy-password " + b"x" * 5000
            fields = log.write_body("01ID", "response", data, 100)
            self.assertTrue(fields["response_body_truncated"])
            stored = (Path(tmp) / fields["response_body_file"]).read_bytes()
            self.assertLessEqual(len(stored), 120)
            self.assertNotIn(b"my-proxy-password", stored)

    def test_quota_drops_bodies(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = make(tmp, quota=50)
            self.assertIn("response_body_file", log.write_body("A", "response", b"x" * 40, 1000))
            self.assertEqual(log.write_body("B", "response", b"y" * 40, 1000), {"response_body_dropped": "quota"})

    def test_body_path_confined_to_bodies_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = make(tmp)
            fields = log.write_body("C", "response", b"ok", 10)
            self.assertIsNotNone(log.body_path(fields["response_body_file"]))
            self.assertIsNone(log.body_path("../requests.jsonl"))
            self.assertIsNone(log.body_path("bodies/../requests.jsonl"))

    def test_textual(self):
        self.assertTrue(rl.is_textual("text/html; charset=utf-8"))
        self.assertTrue(rl.is_textual("application/json"))
        self.assertTrue(rl.is_textual("application/vnd.api+json"))
        self.assertFalse(rl.is_textual("image/png"))
        self.assertFalse(rl.is_textual(None))

    def test_sniff_text_without_content_type(self):
        self.assertTrue(rl.sniff_text(b'{"ok":true}'))
        self.assertTrue(rl.sniff_text("açaí e café".encode()))
        self.assertFalse(rl.sniff_text(b"\x89PNG\r\n\x1a\n\x00\x00"))
        self.assertFalse(rl.sniff_text(b""))
        self.assertFalse(rl.sniff_text(bytes(range(1, 31)) * 10))

    def test_exclusive_create_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = make(tmp)
            log.write_body("D", "response", b"one", 10)
            with self.assertRaises(FileExistsError):
                log.write_body("D", "response", b"two", 10)


if __name__ == "__main__":
    unittest.main()
