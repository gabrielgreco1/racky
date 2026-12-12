import Foundation
import Testing

@testable import RackyCore

/// O corpo de uma requisição gravada sai do disco sem os valores de chaves com cara de segredo: o login que o usuário faz num Take Over
/// não entrega a senha ao agente (`reqlog_*`) nem à tela Traffic.
struct SensitiveBodyTests {
    @Test func jsonKeysAreRedactedAtAnyDepthAndTheRestIsUntouched() {
        let body = #"{"email":"ana@example.com","password":"hunter2","profile":{"newPassword":"n3w","PIN":1234,"otp":"998877","shipping":"Rua 1"},"items":[{"csrf_token":"abc","q":"phoenix"}],"card":{"cvv":"123","holder":"Ana"},"credentials":{"user":"ana","value":"s3cr3t"}}"#
        let out = SensitiveBody.redact(body)
        for secret in ["hunter2", "n3w", "1234", "998877", "abc", "\"123\"", "s3cr3t"] { #expect(!out.contains(secret), "leaked \(secret)") }
        #expect(out.contains(#""email":"ana@example.com""#) && out.contains(#""shipping":"Rua 1""#) && out.contains(#""q":"phoenix""#) && out.contains(#""holder":"Ana""#))
        #expect(out.contains(#""password":"[redacted]""#) && out.contains(#""PIN":"[redacted]""#) && out.contains(#""credentials":"[redacted]""#))
        // Um corpo sem nada sensível volta byte a byte.
        let plain = #"{"q":"phoenix","keyword":"design author","page":2,"when":"12:30"}"#
        #expect(SensitiveBody.redact(plain) == plain)
    }

    @Test func truncatedAndEscapedJSONStillLoseTheSecret() {
        // O runtime grava só os primeiros 64 KiB: o JSON pode acabar no meio do valor.
        let cut = SensitiveBody.redact(#"{"user":"ana","passwd":"hunter2-and-then-the-body-was-cu"#)
        #expect(!cut.contains("hunter2") && cut.contains(#""user":"ana""#))
        // JSON dentro de uma string e GraphQL com a senha na própria query.
        let nested = SensitiveBody.redact(#"{"payload":"{\"login\":\"ana\",\"password\":\"hunter2\"}"}"#)
        #expect(!nested.contains("hunter2") && nested.contains("ana"))
        let graphql = SensitiveBody.redact(#"{"query":"mutation { login(email: \"ana@example.com\", password: \"hunter2\") { id } }"}"#)
        #expect(!graphql.contains("hunter2") && graphql.contains("ana@example.com"))
    }

    @Test func formBodiesIncludingTheFirstFieldAndMultipartAndXML() {
        // O `SENSITIVE_QUERY` do runtime só casa `&chave=`: o primeiro campo passava inteiro.
        #expect(SensitiveBody.redact("password=hunter2&email=ana%40example.com&remember=1") == "password=[redacted]&email=ana%40example.com&remember=1")
        #expect(SensitiveBody.redact("email=ana%40example.com&user%5Bpassword%5D=hunter2&card[number]=4242+4242+4242+4242&card[cvc]=123&q=shoes")
            == "email=ana%40example.com&user%5Bpassword%5D=[redacted]&card[number]=[redacted]&card[cvc]=[redacted]&q=shoes")
        let multipart = "--XyZ\r\nContent-Disposition: form-data; name=\"email\"\r\n\r\nana@example.com\r\n--XyZ\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\nhunter2\r\n--XyZ\r\nContent-Disposition: form-data; name=\"avatar\"; filename=\"a.txt\"\r\nContent-Type: text/plain\r\n\r\nhello\r\n--XyZ--\r\n"
        let out = SensitiveBody.redact(multipart)
        #expect(!out.contains("hunter2") && out.contains("ana@example.com") && out.contains("hello") && out.contains("name=\"password\"\r\n\r\n[redacted]\r\n--XyZ"))
        #expect(SensitiveBody.redact("<login><user>ana</user><Password>hunter2</Password></login>") == "<login><user>ana</user><Password>[redacted]</Password></login>")
    }

    @Test func cardNumbersGoUnderAnyKeyButOrdinaryNumbersStay() {
        let out = SensitiveBody.redact(#"{"card":{"number":"4242 4242 4242 4242","exp":"12/30"},"ts":1700000000000,"order":1234567890123456}"#)
        #expect(!out.contains("4242 4242") && out.contains(#""exp":"12/30""#) && out.contains("1700000000000") && out.contains("1234567890123456"))
        #expect(SensitiveBody.isCardNumber([3, 7, 8, 2, 8, 2, 2, 4, 6, 3, 1, 0, 0, 0, 5]))  // Amex de teste
        #expect(!SensitiveBody.isCardNumber([4, 2, 4, 2, 4, 2, 4, 2, 4, 2, 4, 2, 4, 2, 4, 3]))  // Luhn errado
    }

    @Test func keyRulesMatchWholeWordsForTheShortOnes() {
        for key in ["password", "Passwd", "user_pwd", "clientSecret", "access_token", "x-api-key", "otp", "userPIN", "card[cvv]", "cardNumber", "auth", "SESSION", "pass"] {
            #expect(SensitiveBody.isSensitive(key: key), "\(key) should be sensitive")
        }
        for key in ["shipping", "author", "design", "keyword", "pinterest", "compass", "email", "q", "sessions", ""] {
            #expect(!SensitiveBody.isSensitive(key: key), "\(key) should not be sensitive")
        }
    }

    @Test func theTrafficViewAndCopyAsCurlNeverCarryThePassword() throws {
        let logs = FileManager.default.temporaryDirectory.appendingPathComponent("traffic-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: logs.appendingPathComponent("bodies"), withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: logs) }
        try Data(#"{"email":"ana@example.com","password":"hunter2"}"#.utf8).write(to: logs.appendingPathComponent("bodies/r1.request.txt"))
        try Data(#"{"ok":true,"token":"kept-in-responses"}"#.utf8).write(to: logs.appendingPathComponent("bodies/r1.response.txt"))
        let record: [String: JSON] = [
            "id": "r1", "ts": 1.0, "method": "POST", "host": "site.test", "url": "https://site.test/login", "kind": "http", "status": 200,
            "request_body_file": "bodies/r1.request.txt", "response_body_file": "bodies/r1.response.txt",
        ]
        let entry = try #require(TrafficEntry(record))
        let log = TrafficLog(logs: logs)
        let shown = String(decoding: try #require(log.body(entry, kind: "request")), as: UTF8.self)
        #expect(shown == #"{"email":"ana@example.com","password":"[redacted]"}"#)
        #expect(String(decoding: try #require(log.body(entry, kind: "response")), as: UTF8.self).contains("kept-in-responses"))
        // Mesmo recebendo o corpo cru, o cURL copiado sai redigido.
        let curl = entry.curl(body: Data(#"{"email":"ana@example.com","password":"hunter2"}"#.utf8))
        #expect(!curl.contains("hunter2") && curl.contains("ana@example.com"))
    }

    /// Corpos gravados por um runtime que ainda não redigia: reescritos no lugar quando o run fecha. Respostas e arquivos que
    /// acabaram de ser gravados ficam como estão.
    @Test func bodiesAlreadyOnDiskAreRewrittenInPlaceOnceTheRunCloses() throws {
        let logs = FileManager.default.temporaryDirectory.appendingPathComponent("scrub-\(UUID().uuidString)", isDirectory: true)
        let bodies = logs.appendingPathComponent("bodies", isDirectory: true)
        try FileManager.default.createDirectory(at: bodies, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: logs) }
        func write(_ name: String, _ text: String, age: TimeInterval) throws -> URL {
            let file = bodies.appendingPathComponent(name)
            try Data(text.utf8).write(to: file)
            try FileManager.default.setAttributes([.posixPermissions: 0o600, .modificationDate: Date().addingTimeInterval(-age)], ofItemAtPath: file.path)
            return file
        }
        let login = try write("r1.request.txt", #"{"email":"ana@example.com","password":"hunter2"}"#, age: 60)
        let plain = try write("r2.request.txt", #"{"q":"hotels in lisbon"}"#, age: 60)
        let response = try write("r1.response.txt", #"{"token":"server-issued"}"#, age: 60)
        let fresh = try write("r3.request.txt", "password=hunter2", age: 0)
        #expect(SensitiveBody.scrubRequestBodies(logs: logs) == 1)
        #expect(try String(contentsOf: login, encoding: .utf8) == #"{"email":"ana@example.com","password":"[redacted]"}"#)
        #expect(try String(contentsOf: plain, encoding: .utf8) == #"{"q":"hotels in lisbon"}"#)
        #expect(try String(contentsOf: response, encoding: .utf8) == #"{"token":"server-issued"}"#)
        #expect(try String(contentsOf: fresh, encoding: .utf8) == "password=hunter2", "a file still being written is left for the next pass")
        let permissions = try FileManager.default.attributesOfItem(atPath: login.path)[.posixPermissions] as? NSNumber
        #expect(permissions?.int16Value == 0o600)
        #expect(SensitiveBody.scrubRequestBodies(logs: logs) == 0, "nothing left to rewrite")
    }
}
