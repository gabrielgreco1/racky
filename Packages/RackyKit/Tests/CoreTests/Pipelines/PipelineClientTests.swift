import Foundation
import Synchronization
import Testing

@testable import RackyCore

/// Os pedidos ao serviço local: a chave, o que nunca vai junto, e uma frase para cada jeito de dar errado.
struct PipelineClientTests {
    private func client(_ service: FakePipelineService, patience: Duration = .seconds(50)) -> PipelineClient {
        let port = service.port
        return PipelineClient(patience: patience) { PipelineEndpoint(port: port, key: "the-key") }
    }

    private func problem(_ body: () async throws -> Void) async -> PipelineProblem? {
        do { try await body() } catch { return error as? PipelineProblem }
        return nil
    }

    @Test func aRequestCarriesTheKeyAndNothingElse() async throws {
        let service = try await FakePipelineService { _ in
            .whole(headers: ["set-cookie": "who=me; path=/", "cache-control": "max-age=3600"], #"{"rev": 1, "pipelines": []}"#)
        }
        defer { service.stop() }
        let client = client(service)
        _ = try await client.home()
        _ = try await client.home()
        #expect(service.requests.count == 2, "never from a cache")
        for request in service.requests {
            #expect(request.method == "GET" && request.path == "/api/home")
            #expect(request.headers["authorization"] == "Bearer the-key" && request.headers["host"] == "127.0.0.1:\(service.port)")
            #expect(request.headers["cookie"] == nil && request.headers["origin"] == nil && request.headers["referer"] == nil)
        }
    }

    @Test func theSessionKeepsNothingAndUsesNoProxy() {
        let rules = PipelineClient.session().configuration
        #expect(rules.httpCookieStorage == nil && rules.urlCache == nil && rules.urlCredentialStorage == nil && rules.connectionProxyDictionary?.isEmpty == true)
    }

    @Test func whatThePersonTypesStaysInsideItsPlace() async throws {
        let service = try await FakePipelineService { _ in .whole("{}") }
        defer { service.stop() }
        _ = try? await client(service).add("customer-360", kind: "step", after: "clean", words: "a&kind=source#x +ç/../")
        _ = try? await client(service).panel("customer-360", view: "steps", node: "service:webhooks", tab: "data", query: .init(row: "5821", run: 213, shown: "f-1"))
        _ = try? await client(service).agent("../../cli?x=1")
        _ = try? await client(service).logo("@hotel-prices/hotels_example", dark: true)
        #expect(service.requests.map(\.path) == [
            "/api/pipelines/customer-360/add?kind=step&after=clean&q=a%26kind%3Dsource%23x%20%2B%C3%A7%2F..%2F",
            "/api/panel/customer-360/steps/service:webhooks/data?row=5821&run=213&shown=f-1",
            "/api/agent/..%2F..%2Fcli%3Fx%3D1",
            "/api/logos/@hotel-prices/hotels_example.svg?dark=1",
        ])
    }

    @Test func aClickSendsTheIdAndTheArgs() async throws {
        let service = try await FakePipelineService { _ in .whole(#"{"ok": true, "say": "Running", "open": "sign-in/si-1"}"#) }
        defer { service.stop() }
        let client = client(service)
        let panel: PanelDoc = try PipelineExamples.read("hotel-prices.panel.fix")
        let approve = try #require(panel.actions.first { $0.id == "fix.approve" })
        let reply = try await client.act(approve, on: .pipeline("hotel-prices"))
        #expect(reply.say == "Running" && reply.open == .signIn("si-1"))
        _ = try await client.act("pages.close", on: .connections)
        _ = try await client.act("sign_in.next", on: .signIn("si-1"), values: ["key": .text("rk_test")])
        #expect(service.requests.map(\.path) == ["/api/pipelines/hotel-prices/actions", "/api/connections/actions", "/api/sign-ins/si-1"])
        #expect(service.requests.allSatisfy { $0.method == "POST" && $0.headers["content-type"] == "application/json" })
        let bodies = try service.requests.map { try JSONDecoder().decode([String: DocValue].self, from: Data($0.body.utf8)) }
        #expect(bodies[0] == ["id": .text("fix.approve"), "args": .object(approve.args)])
        #expect(bodies[1] == ["id": .text("pages.close"), "args": .object([:])])
        #expect(bodies[2] == ["id": .text("sign_in.next"), "args": .object([:]), "values": .object(["key": .text("rk_test")])])
    }

    // MARK: O que dá errado

    @Test func aRefusalSaysWhatTheServiceSaid() async throws {
        let service = try await FakePipelineService { request in
            switch request.path {
            case "/api/home": .whole(status: 409, #"{"error": {"text": "Sign in to AWS first.", "action": {"id": "sign_in", "label": "Sign in", "style": "primary", "args": {"provider": "aws"}}}}"#)
            case "/api/library": .whole(status: 403, #"{"error": {"text": "Only you can do this, in Racky."}}"#)
            default: .whole(status: 502, "<html>")
            }
        }
        defer { service.stop() }
        let client = client(service)
        let withButton = await problem { _ = try await client.home() }
        #expect(withButton?.kind == .refused(status: 409) && withButton?.text == "Sign in to AWS first." && withButton?.action?.args["provider"] == .text("aws"))
        let plain = await problem { _ = try await client.library() }
        #expect(plain == PipelineProblem(.refused(status: 403), text: "Only you can do this, in Racky."))
        let odd = await problem { _ = try await client.connections() }
        #expect(odd?.kind == .refused(status: 502) && odd?.text == "Pipelines could not do that (error 502). Try again.")
    }

    @Test func everyNetworkFailureHasItsSentence() async throws {
        let service = try await FakePipelineService { request in
            switch request.path {
            case "/api/home": .cut
            case "/api/library": .silence
            default: .whole("not json")
            }
        }
        let client = client(service, patience: .seconds(1))
        let cut = await problem { _ = try await client.home() }, late = await problem { _ = try await client.library() }, odd = await problem { _ = try await client.connections() }
        #expect(cut == PipelineProblem(.stopped), "cut in the middle")
        #expect(late == PipelineProblem(.slow), "it never answers")
        #expect(odd == PipelineProblem(.unreadable), "it is not JSON")
        service.stop()
        let gone = await problem { _ = try await client.newPipeline() }
        #expect(gone == PipelineProblem(.stopped), "nobody is there")
        let asleep = PipelineClient { throw PipelineProblem(.stopped, text: "Pipelines did not start.") }
        let unborn = await problem { _ = try await asleep.home() }
        #expect(unborn?.text == "Pipelines did not start.", "the reason of who starts it goes through")

        let sentences = [PipelineProblem.Kind.stopped, .slow, .unreadable, .refused(status: 500)].map { PipelineProblem($0).text }
        #expect(Set(sentences).count == 4 && sentences.allSatisfy { $0.hasSuffix(".") && !$0.contains("—") })
    }

    @Test func stoppingAskingIsNotAFailure() async throws {
        let service = try await FakePipelineService { _ in .silence }
        defer { service.stop() }
        let client = client(service)
        let asking = Task { try await client.home() }
        try await eventually("the request arrives") { !service.requests.isEmpty }
        asking.cancel()
        await #expect(throws: CancellationError.self) { try await asking.value }
    }

    @Test func theKeyNeverGoesToAnotherAddress() async throws {
        let other = try await FakePipelineService { _ in .whole(#"{"rev": 1}"#) }
        defer { other.stop() }
        let port = other.port
        let service = try await FakePipelineService { _ in .whole(status: 302, headers: ["location": "http://127.0.0.1:\(port)/api/home"], "") }
        defer { service.stop() }
        let client = client(service)
        let sent = await problem { _ = try await client.home() }
        #expect(sent?.kind == .refused(status: 302))
        #expect(other.requests.isEmpty)
        #expect(!"\(PipelineEndpoint(port: 1, key: "the-key"))".contains("the-key"), "nor to a log")
    }
}
