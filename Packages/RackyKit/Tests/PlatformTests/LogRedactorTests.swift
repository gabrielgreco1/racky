import Foundation
import Testing
@testable import RackyPlatform

/// Redação de log (08 AR-602): um teste por padrão da spec.
@Suite struct LogRedactorTests {
    private static let cases: [(name: String, input: String, secret: String)] = [
        ("sk-ant", "key sk-ant-api03-AbCdEfGhIjKlMnOp1234 used", "sk-ant-api03-AbCdEfGhIjKlMnOp1234"),
        ("sk-", "OPENAI sk-proj1234567890abcdefghijkl here", "sk-proj1234567890abcdefghijkl"),
        ("ghp_", "token ghp_abcdefghijklmnopqrstuvwxyz0123456789 end", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"),
        ("github_pat_", "pat github_pat_11ABCDEFG0abcdefghijklmnop_qrstuvwxyz end", "github_pat_11ABCDEFG0abcdefghijklmnop_qrstuvwxyz"),
        ("gho_", "oauth gho_abcdefghijklmnopqrstuvwxyz0123456789", "gho_abcdefghijklmnopqrstuvwxyz0123456789"),
        ("Bearer", "Authorization: Bearer abc.def-123_XYZ=", "abc.def-123_XYZ="),
        ("bearer sozinho", "got bearer 0123456789abcdef from server", "0123456789abcdef"),
        ("proxy url", "using http://proxyuser:s3cr3tPass@proxy.example.com:8080/x", "s3cr3tPass"),
        ("proxy user", "using socks5://proxyuser:s3cr3tPass@proxy.example.com:1080", "proxyuser"),
        ("zyte key", "proxy http://0123456789abcdef0123456789abcdef:@api.zyte.com:8011", "0123456789abcdef0123456789abcdef"),
        ("api key", "x-api-key: sekret-value-123", "sekret-value-123"),
        ("password", "password=hunter2&user=bob", "hunter2"),
        ("jwt", "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c ok", "eyJhbGciOiJIUzI1NiJ9"),
        ("slack", "slack xoxb-1234567890-abcdefghij end", "xoxb-1234567890-abcdefghij"),
        ("aws", "aws AKIAIOSFODNN7EXAMPLE end", "AKIAIOSFODNN7EXAMPLE"),
        ("aws sts", "temp ASIAIOSFODNN7EXAMPLE end", "ASIAIOSFODNN7EXAMPLE"),
        ("google", "key AIzaSyA1234567890abcdefghijklmnopqrstuv end", "AIzaSyA1234567890abcdefghijklmnopqrstuv"),
        ("stripe sk_live", "stripe sk_live_abcdefghijklmnop1234 end", "sk_live_abcdefghijklmnop1234"),
        ("stripe rk_live", "stripe rk_live_abcdefghijklmnop1234 end", "rk_live_abcdefghijklmnop1234"),
        ("pem inline", #"{"k":"-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----"}"#, "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"),
    ]

    @Test(arguments: cases) func removesEveryPattern(_ item: (name: String, input: String, secret: String)) {
        let out = LogRedactor.redact(item.input)
        #expect(!out.contains(item.secret), "\(item.name): \(out)")
        #expect(out.contains(LogRedactor.marker), "\(item.name): marcador ausente em \(out)")
    }

    @Test func multiLinePrivateKeyBlockIsRedactedAndNeighboursSurvive() {
        let text = "before\n-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmU\nAAAAB3NzaC1lZDI1NTE5\n-----END OPENSSH PRIVATE KEY-----\nafter"
        let out = LogRedactor.redact(text)
        #expect(!out.contains("b3BlbnNzaC1rZXktdjE") && !out.contains("AAAAB3NzaC1lZDI1NTE5"))
        #expect(out == "before\n\(LogRedactor.marker)\nafter")
        // Corte do log antes do END: o corpo base64 também sai.
        let cut = LogRedactor.redact("-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA1234567890abcdef")
        #expect(!cut.contains("MIIEowIBAAKCAQEA"))
    }

    @Test func homeFolderBecomesTilde() {
        #expect(LogRedactor.redact("opened /Users/me/code/work/file.txt") == "opened ~/code/work/file.txt")
        #expect(LogRedactor.redact("two /Users/ana/a and /Users/bob/b") == "two ~/a and ~/b")
        #expect(LogRedactor.redact(#"{"path":"/Users/me/x"}"#) == #"{"path":"~/x"}"#)
    }

    @Test func keepsOrdinaryText() {
        let text = "session abc started pid 123 in /tmp/work; sk-short; https://github.com/org/repo"
        #expect(LogRedactor.redact(text) == text)
    }

    /// Formas que ficavam de fora: cookies (o valor inteiro do cabeçalho), o nome de um volume externo e pasta pessoal com espaço.
    @Test func cookiesVolumesAndHomeFoldersWithSpaces() {
        let cookie = LogRedactor.redact("request failed Cookie: sid=abc123; theme=dark; token=zzz")
        #expect(cookie == "request failed Cookie: \(LogRedactor.marker)")
        let set = LogRedactor.redact(#"{"msg":"Set-Cookie: session=s3ss10n; Path=/; HttpOnly","level":"info"}"#)
        #expect(set == #"{"msg":"Set-Cookie: \#(LogRedactor.marker)","level":"info"}"#)
        let header = LogRedactor.redact(#"headers {"cookie":"a=1; b=two words","accept":"*/*"}"#)
        #expect(header == #"headers {"cookie":"\#(LogRedactor.marker)","accept":"*/*"}"#)
        #expect(LogRedactor.redact("loaded 12 cookies for example.com") == "loaded 12 cookies for example.com")

        #expect(LogRedactor.redact("worktree at /Volumes/Ana Backup/code/app/main.swift") == "worktree at /Volumes/\(LogRedactor.marker)/code/app/main.swift")
        #expect(LogRedactor.redact(#"{"path":"/Volumes/WORK/x"}"#) == #"{"path":"/Volumes/\#(LogRedactor.marker)/x"}"#)

        #expect(LogRedactor.redact("opened /Users/John Smith/code/file.txt") == "opened ~/code/file.txt")
        #expect(LogRedactor.redact("opened /Users/Maria da Silva/x") == "opened ~/x")
        // Relatórios de crash do macOS (.ips) gravam os caminhos com a barra escapada de JSON: a regra antiga não via o nome ali.
        #expect(LogRedactor.redact(#"{"procPath":"\/Users\/alex\/Library\/Racky\/x","parentProc":"launchd"}"#) == #"{"procPath":"~\/Library\/Racky\/x","parentProc":"launchd"}"#)
        #expect(LogRedactor.redact(#""path":"\/Volumes\/Alex Disk\/app\/Racky""#) == #""path":"\/Volumes\/\#(LogRedactor.marker)\/app\/Racky""#)
        #expect(LogRedactor.redact(#"in \/Users\/me\/code"#, home: "/Users/me") == #"in ~\/code"#)
        // A pasta pessoal de quem roda o app sai inteira, tenha o nome que tiver e esteja onde estiver.
        #expect(LogRedactor.redact("in /Volumes/Ext/Homes/Ana Maria de Souza Lima/code", home: "/Volumes/Ext/Homes/Ana Maria de Souza Lima") == "in ~/code")
        #expect(LogRedactor.redact("in /Users/me/code", home: "/Users/me") == "in ~/code")
    }

    /// Texto cuja redação muda de novo na segunda passada (`/Users//Users/x`) derrubava a exportação inteira do diagnóstico.
    @Test func everyRedactionIsStableOnASecondPass() {
        let inputs = [
            "/Users//Users/x", "/Users///me/a", "a /Users//Users//Users/x/y b", "/Users/~/x", "/Volumes//Volumes/x/y",
            "Cookie: Cookie: a=b", "password=password=x", "http://a:b@http://c:d@host/", "Bearer Bearer abcdef123456",
            "token=/Users/me/secret", "/Users/John Smith/a /Users/Ana/b", "Authorization: Bearer abcdef123456 Cookie: sid=1",
        ]
        for input in inputs {
            let once = LogRedactor.redact(input)
            #expect(LogRedactor.redact(once) == once, "\(input) -> \(once) -> \(LogRedactor.redact(once))")
            let stable = LogRedactor.redactStable(input)
            #expect(LogRedactor.isClean(stable), "\(input)")
        }
        #expect(LogRedactor.redact("/Users//Users/x") == "~")
    }

    /// `redactStable` sempre devolve algo que a redação não muda mais; o que não estabiliza sai, e só isso.
    @Test func redactStableKeepsTheRestOfTheTextWhenOneLineCannotSettle() {
        let text = "first line\nsecond /Users/me/a\nthird"
        #expect(LogRedactor.redactStable(text) == "first line\nsecond ~/a\nthird")
        // Uma regra que nunca estabiliza (acrescenta um caractere a cada passada): só a linha dela é trocada pelo aviso.
        let unstable = LogRedactor.redactStable("keep me\ngrow here\nkeep me too") { $0.replacingOccurrences(of: "grow", with: "ggrow") }
        #expect(unstable == "keep me\n\(LogRedactor.removedLine)\nkeep me too")
        #expect(LogRedactor.isClean(LogRedactor.removedLine))
    }

    @Test func isIdempotentAndCleanDetectsLeaks() {
        let once = LogRedactor.redact("Bearer abcdef123456 password=x /Users/me/a http://u:p@h/")
        #expect(LogRedactor.redact(once) == once)
        #expect(LogRedactor.isClean(once))
        #expect(!LogRedactor.isClean("ghp_abcdefghijklmnopqrstuvwxyz0123"))
    }
}
