import Foundation
import Testing
@testable import RackyCore

struct AgentProseTests {
    private func said(_ text: AttributedString) -> String { String(text.characters) }

    private func drawn(_ text: String) -> [String] {
        AgentProse.blocks(text).map {
            switch $0 {
            case .text(let one): "p " + said(one)
            case .title(let one): "h " + said(one)
            case .item(let mark, let depth, let one): "\(depth)\(mark) " + said(one)
            case .code(let one): "c " + one
            case .table(let rows): "t " + rows.map { $0.map(said).joined(separator: ",") }.joined(separator: ";")
            }
        }
    }

    @Test func plainWordsAreOneBlock() {
        #expect(drawn("The fix is ready.\nApprove it.") == ["p The fix is ready.\nApprove it."])
        #expect(drawn("") == [])
        #expect(drawn("2 * 3 * 4, a_b_c, 5 < 6 and one ` alone") == ["p 2 * 3 * 4, a_b_c, 5 < 6 and one ` alone"])
    }

    @Test func theMarksOfAnAgentAreDrawn() {
        let text = "## Done\nI read `orders` and **all** of it.\n\n- first\n  more of it\n  - inner\n1. one\n\n```py\na = 1\n\n# not a title\n```\n| a | b |\n|---|--:|\n| 1 | **2** |\nend"
        #expect(drawn(text) == ["h Done", "p I read orders and all of it.", "0• first\nmore of it", "1• inner", "01. one", "c a = 1\n\n# not a title", "t a,b;1,2", "p end"])
        let marks = AgentProse.inline("I read `orders` and **all** of it.").runs.compactMap(\.inlinePresentationIntent)
        #expect(marks == [.code, .stronglyEmphasized])
    }

    @Test func aFenceThatNeverClosesGoesToTheEnd() {
        #expect(drawn("```\na\nb") == ["c a\nb"])
    }

    @Test func aLinkShowsWhereItGoes() {
        #expect(drawn("[your bank](https://other.example/login)") == ["p your bank https://other.example/login"])
        #expect(drawn("[bad](javascript:alert) [two](https://bank.example@other.example)") == ["p bad (javascript:alert) two (https://bank.example@other.example)"])
        #expect(AgentProse.inline("[x](https://a.example)").runs.compactMap(\.link) == [URL(string: "https://a.example")])
        #expect(AgentProse.inline("[x](file:///etc/passwd)").runs.compactMap(\.link) == [])
    }
}
