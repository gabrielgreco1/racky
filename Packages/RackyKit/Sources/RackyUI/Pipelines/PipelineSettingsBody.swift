import RackyCore
import RackyDesignSystem
import RackyProtocol
import AppKit
import SwiftUI

private typealias P = PipelinePanelMetrics

/// Os ajustes de uma caixa. O que a pessoa muda fica no rascunho até Save, e um documento novo não apaga.
struct PipelineSettingsBody: View {
    let drafts: PipelineDrafts
    let name: String
    let doc: PanelDoc
    let groups: [PanelDoc.SettingsGroup]
    let target: PipelineCommand.Target

    var body: some View {
        VStack(alignment: .leading, spacing: P.settingsGap) {
            ForEach(Array(groups.enumerated()), id: \.offset) { _, group in
                VStack(alignment: .leading, spacing: DS.Space.s2) {
                    PipelineLine(group.title, .bodyStrong)
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: P.fieldColumn), spacing: P.dataGap, alignment: .topLeading)], alignment: .leading, spacing: P.sidesGap) {
                        ForEach(group.fields) { PipelineSettingField(drafts: drafts, name: name, doc: doc, field: $0, target: target) }
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityLabel(Text(verbatim: group.title))
            }
        }
        .frame(maxWidth: P.settingsWidth, alignment: .leading)
    }
}

private struct PipelineSettingField: View {
    let drafts: PipelineDrafts
    let name: String
    let doc: PanelDoc
    let field: PanelDoc.SettingsGroup.Field
    let target: PipelineCommand.Target

    var body: some View {
        let value = drafts.value(field, of: doc.node, in: name)
        VStack(alignment: .leading, spacing: P.testedGapV) {
            if field.type != .switch { PipelineLine(field.label, .small, DS.Color.textSecondary) }
            input(value)
            if let said = field.error ?? field.help, !said.isEmpty {
                PipelineWrap(said, .small, field.error == nil ? DS.Color.pipelineFourth : PipelineTone(.bad).soft)
            }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
    }

    @ViewBuilder private func input(_ value: DocValue) -> some View {
        switch field.type {
        case .switch:
            ActionButton(.pipelinesSetting, id: .pipelinesSetting(field.id), argument: set(.flag(value.flag != true))) { PipelineWrap(field.label, .bodyMedium) }
                .buttonStyle(PipelineSwitchStyle(isOn: value.flag == true))
                .pipelineToggle(field.label, isOn: value.flag == true)
                .frame(minHeight: P.field)
        case .choice: PipelineChoiceField(id: .pipelinesSetting(field.id), label: field.label, options: field.options, chosen: value.text ?? "") { set(.text($0)) }
        case .list: list(Set(value.texts ?? []))
        case .signIn: account(value.text ?? "")
        case .text, .number, .time:
            PipelineEntry(
                text: Binding { typed(value) } set: { drafts.set(field.id, to: read($0), of: doc.node, in: name) },
                id: .pipelinesSetting(field.id), label: field.label, isWrong: field.error != nil)
        }
    }

    private func set(_ value: DocValue) -> ActionArgument {
        .set("\(name)|\(doc.node)|\(field.id)|\((try? JSONEncoder().encode(value)).map { String(decoding: $0, as: UTF8.self) } ?? "null")")
    }

    private func typed(_ value: DocValue) -> String {
        switch value {
        case .text(let text): text
        case .whole(let number): String(number)
        case .number(let number): number.formatted(.number.grouping(.never).locale(Locale(identifier: "en_US_POSIX")).precision(.fractionLength(0...12)))
        case .flag(let yes): String(yes)
        default: ""
        }
    }

    /// Número vai em forma de número; o que não é um vai como está, e quem recusa é o serviço, com o motivo.
    private func read(_ text: String) -> DocValue {
        guard field.type == .number else { return .text(text) }
        let plain = text.trimmingCharacters(in: .whitespaces)
        guard plain.wholeMatch(of: /-?[0-9]+(\.[0-9]+)?/) != nil else { return .text(text) }
        return Int(plain).map { .whole($0) } ?? Double(plain).map { .number($0) } ?? .text(text)
    }

    private func list(_ chosen: Set<String>) -> some View {
        PipelineFlow(gap: DS.Space.s1_5, lineGap: DS.Space.s1_5) {
            ForEach(field.options) { option in
                let isOn = chosen.contains(option.id), next = field.options.map(\.id).filter { $0 == option.id ? !isOn : chosen.contains($0) }
                ActionButton(.pipelinesSetting, id: .pipelinesSettingWithFieldOption(field.id, option.id), argument: set(.list(next.map { .text($0) }))) {
                    PipelineLine(option.label, .small, isOn ? .white : DS.Color.pipelineSecond).fixedSize().padding(.horizontal, P.optionPadding).frame(height: P.several)
                }
                .buttonStyle(PipelineQuietStyle(isOn: isOn, radius: P.several / 2, line: DS.Color.pipelineSegment, lineOn: DS.Color.pipelineWireStrong))
                .accessibilityLabel(Text(verbatim: option.label))
                .accessibilityAddTraits(isOn ? .isSelected : [])
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: field.label))
    }

    /// A conta: clicar entra de novo ou troca. Nenhum segredo passa por aqui.
    private func account(_ account: String) -> some View {
        let enter = DocAction(id: "sign_in", label: field.label, args: ["node": .text(doc.node)])
        return ActionButton(.pipelinesDo, id: .pipelinesSetting(field.id), argument: PipelineCommand(enter, on: target).argument) {
            HStack(spacing: DS.Space.s2) {
                PipelineMark(doc.mark, size: P.markSmall)
                PipelineLine(account.isEmpty ? String(localized: "Sign in", bundle: .module) : account, .body)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, P.optionPadding).frame(height: P.field)
        }
        .buttonStyle(PipelineQuietStyle(line: DS.Color.pipelineSegment))
        .accessibilityLabel(Text(verbatim: "\(field.label): \(account)"))
    }
}

/// Uma escolha que abre uma lista.
struct PipelineChoiceField: View {
    let id: A11yID
    let label: String
    let options: [DocChoice]
    let chosen: String
    var action = ActionID.pipelinesSetting
    let argument: (String) -> ActionArgument
    @State private var frame = CGRect.zero
    @Environment(\.actionRegistry) private var registry
    @Environment(\.overlayRouter) private var router

    var body: some View {
        let now = options.first { $0.id == chosen }?.label ?? chosen
        // lint-ui: allow buttons abre a lista de opções; cada item dispara a própria ação
        Button {
            DSMenuPanel.present(
                router: router, registry: registry, name: "pipelineChoice", anchor: frame, width: max(DS.Layout.menuMinWidth, frame.width),
                entries: options.map { .item(DSMenuItem($0.id.isEmpty ? "none" : $0.id, $0.label, checked: $0.id == chosen, action: action, argument: argument($0.id))) },
                itemFont: DS.Font.body)
        } label: {
            HStack(spacing: DS.Space.s2) {
                PipelineLine(now, .body)
                Spacer(minLength: 0)
                PipelineIcon(.down, size: P.fileMark).foregroundStyle(DS.Color.pipelineFourth)
            }
            .padding(.leading, P.optionPadding).padding(.trailing, P.optionGap).frame(height: P.field)
        }
        .buttonStyle(PipelineQuietStyle(line: DS.Color.pipelineSegment))
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { frame = $0 }
        .accessibilityLabel(Text(verbatim: label))
        .accessibilityValue(Text(verbatim: now))
        .a11y(id, kind: "button", label: label, value: now)
    }
}

/// Um campo de uma linha. `isSecret`: a digitação não aparece, e o valor não vai para a árvore de automação nem para o desfazer.
struct PipelineEntry: View {
    @Binding var text: String
    let id: A11yID
    let label: String
    var placeholder = ""
    var isWrong = false
    var isSecret = false
    var height: CGFloat = P.field
    var radius: CGFloat = PipelineMetrics.buttonRadius
    var icon: PipelineGlyph?
    /// Sobe quando o foco deve vir para cá.
    var focus = 0
    var submit: () -> Void = {}
    /// Tab (1) e Shift-Tab (-1), quando quem leva o foco é a folha: entre um campo do SwiftUI e um do AppKit o sistema se perde. nil = o sistema leva.
    var move: ((Int) -> Void)?
    @FocusState private var isFocused: Bool
    /// O campo de segredo é do AppKit: o foco dele é dito por ele.
    @State private var isTyping = false
    @State private var clicks = 0

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: radius, style: .circular)
        HStack(spacing: DS.Space.s2) {
            if let icon { PipelineIcon(icon, size: P.sign).foregroundStyle(DS.Color.pipelineFourth) }
            ZStack(alignment: .leading) {
                if text.isEmpty, !placeholder.isEmpty { PipelineLine(placeholder, .body, DS.Color.pipelineFourth).accessibilityHidden(true).allowsHitTesting(false) }
                Group {
                    if isSecret {
                        PipelineSecretField(text: $text, asked: focus + clicks, submit: submit, move: move) { isTyping = $0 }
                    } else {
                        TextField(text: $text) { EmptyView() }.labelsHidden().textFieldStyle(.plain).pipelineFont(.body).foregroundStyle(DS.Color.textPrimary)
                            .autocorrectionDisabled().focused($isFocused).onSubmit(submit)
                            .onKeyPress(keys: ["\t", "\u{19}"], phases: .down) { press in
                                guard let move else { return .ignored }
                                move(press.key == "\u{19}" || press.modifiers.contains(.shift) ? -1 : 1)
                                return .handled
                            }
                    }
                }
                .accessibilityLabel(Text(verbatim: label))
                .a11y(id, kind: isSecret ? "securefield" : "textfield", label: label, value: isSecret ? nil : text)
            }
        }
        .padding(.horizontal, P.optionPadding)
        .frame(height: height)
        // Atrás do campo, e não por cima: o campo fica com o fim do clique dele, e um toque à espera desse fim engolia o próximo clique da folha.
        // lint-ui: allow buttons o toque só põe o foco no campo, nenhuma ação do app
        .background { shape.fill(DS.Color.canvas).contentShape(shape).onTapGesture { if isSecret { clicks += 1 } else { isFocused = true } } }
        .overlay { shape.strokeBorder(isWrong ? DS.Color.pipelineBadLine : DS.Color.pipelineSegment, lineWidth: DSMetrics.hairline) }
        .pipelineFocusRing(isFocused || isTyping, radius: radius)
        .task(id: focus) { if focus > 0, !isSecret { isFocused = true } }  // depois da janela: antes dela o foco se perde
    }
}

/// O campo de segredo do sistema guarda o que se digita no histórico de desfazer da janela. Este não.
private struct PipelineSecretField: NSViewRepresentable {
    @Binding var text: String
    /// Sobe quando o foco deve vir para cá.
    let asked: Int
    let submit: () -> Void
    let move: ((Int) -> Void)?
    let focused: (Bool) -> Void

    final class Field: NSSecureTextField {
        var focused: (Bool) -> Void = { _ in }
        var wantsFocus = false

        override func becomeFirstResponder() -> Bool {
            guard super.becomeFirstResponder() else { return false }
            (currentEditor() as? NSTextView)?.allowsUndo = false
            focused(true)
            return true
        }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if wantsFocus { takeFocus() }
        }

        func takeFocus() {
            guard let window else { return wantsFocus = true }
            wantsFocus = false
            if currentEditor() == nil { window.makeFirstResponder(self) }
        }
    }

    final class Coordinator: NSObject, NSTextFieldDelegate {
        var field: PipelineSecretField
        var asked = 0

        init(_ field: PipelineSecretField) { self.field = field }

        func controlTextDidChange(_ note: Notification) { (note.object as? NSTextField).map { field.text = $0.stringValue } }
        func controlTextDidEndEditing(_ note: Notification) { field.focused(false) }
        func control(_ control: NSControl, textView: NSTextView, doCommandBy command: Selector) -> Bool {
            switch command {
            case #selector(NSResponder.insertNewline(_:)): field.submit()
            case #selector(NSResponder.insertTab(_:)): if let move = field.move { move(1) } else { return false }
            case #selector(NSResponder.insertBacktab(_:)): if let move = field.move { move(-1) } else { return false }
            default: return false
            }
            return true
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> Field {
        let view = Field()
        view.isBordered = false
        view.drawsBackground = false
        view.focusRingType = .none
        view.font = PipelineFont.body.nsFont()
        view.textColor = NSColor(DS.Color.textPrimary)
        view.cell?.isScrollable = true
        view.cell?.wraps = false
        view.isAutomaticTextCompletionEnabled = false
        view.delegate = context.coordinator
        view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        view.setContentHuggingPriority(.defaultLow, for: .horizontal)
        return view
    }

    func updateNSView(_ view: Field, context: Context) {
        context.coordinator.field = self
        view.focused = { [focused] isOn in Task { focused(isOn) } }
        view.isEnabled = context.environment.isEnabled
        if view.stringValue != text { view.stringValue = text }
        guard asked > context.coordinator.asked else { return }
        context.coordinator.asked = asked
        Task { view.takeFocus() }
    }
}
