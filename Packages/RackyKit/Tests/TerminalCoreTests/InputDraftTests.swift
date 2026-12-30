import RackyProtocol
import RackyTerminalCore
import Testing

/// O serviço dos pipelines só escreve num agente quando o campo dele está vazio.
struct InputDraftTests {
    private func after(_ steps: [(String, InputOrigin)], from state: InputDraft.State = .empty) -> InputDraft {
        var draft = InputDraft(state)
        for (text, origin) in steps { draft.note(Array(text.utf8), origin: origin) }
        return draft
    }

    @Test(arguments: [
        ("hi", .writing), ("hi\r", .empty), ("hi\u{7f}", .writing), ("hi\u{7f}\u{7f}", .empty), ("h\u{3}", .empty), ("h\u{15}", .empty), ("é\u{7f}", .empty),
        ("\u{1b}[C\u{1b}[B", .empty), ("\u{1b}[A", .writing), ("\u{1b}\r", .writing), ("\u{1b}[200~a\rb\u{1b}[201~", .writing), ("\u{1b}[200~a\u{1b}[201~\r", .empty),
        ("\u{1b}[I\u{1b}[<35;10;4M", .empty),
    ] as [(String, InputDraft.State)])
    func whatIsLeftInTheField(typed: String, left: InputDraft.State) { #expect(after([(typed, .key)]).state == left) }

    @Test func onlyThePersonCounts() {
        #expect(after([("\u{1b}[?1;2c", .terminalReply)]) == InputDraft(), "the terminal answering is not typing")
        #expect(after([("a", .key), ("b", .userPaste), ("c", .appPaste)]).touches == 2)
        #expect(after([("\u{1b}[I", .key)], from: .unknown).state == .unknown)
        #expect(after([("\r", .key)], from: .unknown).state == .empty)
    }

    @Test func theScreenTellsAnEmptyFieldAnOpenQuestionAndAPastedText() {
        #expect(InputDraft.looksEmpty("done\n────\n❯ \n────\n  ? for shortcuts"))
        #expect(InputDraft.looksEmpty("│ >\u{a0}  │"))
        #expect(InputDraft.looksEmpty("› Ask Codex to do anything"))
        #expect(!InputDraft.looksEmpty("❯ fix the pri"))
        #expect(!InputDraft.looksEmpty("$ make"), "no field on the screen is not an empty field")
        #expect(InputDraft.choosing("Allow this command?\n› 1. Yes, proceed (y)\n  2. No\n"))
        #expect(!InputDraft.choosing("› 1. Yes\nok\n› Ask Codex to do anything"))
        #expect(InputDraft.shows("The test failed again.\nLine two is here", on: "❯ The test failed again.\n  Line two\n  is here"))
        #expect(InputDraft.shows(String(repeating: "x", count: 5000), on: "❯ [Pasted text #1 +40 lines]"))
        #expect(!InputDraft.shows("The test failed again", on: "❯ "))
    }

    @Test func theFolderQuestionSaysHowFarTheYesIs() {
        let head = "Trust this folder?\n  /x/noticias\n\nFiles here can run code without asking.\n\n"
        #expect(InputDraft.trust(head + "❯ No, exit\n  Yes, I trust this folder\n\nenter to confirm · esc to cancel") == 1)
        #expect(InputDraft.trust(head + "  No, exit\n❯ Yes, I trust this folder\n") == 0)
        #expect(InputDraft.trust("Do you trust the files in this folder?\n❯ 1. Yes, proceed\n  2. No, exit\n") == 0)
        #expect(InputDraft.trust("Do you trust the files in this folder?\n  1. Yes, proceed\n❯ 2. No, exit\n") == -1)
        #expect(InputDraft.trust("Run rm -rf build?\n❯ 1. Yes\n  2. No\n") == nil, "any other question stays with the person")
        #expect(InputDraft.trust(head + "  No, exit\n  Yes, I trust this folder\n") == nil, "no mark, no key")
    }
}
