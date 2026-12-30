import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

private typealias M = PipelineMetrics
private typealias P = PipelinePanelMetrics

/// Medidas das folhas.
private enum S {
    static let width: CGFloat = 520
    static let widthNew: CGFloat = 640
    static let radius: CGFloat = 14
    static let head: CGFloat = 49
    static let headV: CGFloat = 9
    static let headTrailing: CGFloat = 10
    static let mark: CGFloat = 22
    static let padding: CGFloat = 18
    static let top: CGFloat = 4
    static let gap: CGFloat = 16
    static let foot: CGFloat = 14
    /// O que não rola numa folha: cabeçalho, rodapé e uma folga.
    static let fixed: CGFloat = 170
    static let field: CGFloat = 36
    static let fieldRadius: CGFloat = 9
    static let fieldGap: CGFloat = 6
    static let ask: CGFloat = 86
    static let askMost: CGFloat = 240
    static let askInset = CGSize(width: 12, height: 11)
    static let column: CGFloat = 220
    static let client: CGFloat = 28
    static let clientLetter: CGFloat = 18
    static let option: CGFloat = 58
    static let optionPadding: CGFloat = 15
    static let optionGap: CGFloat = 12
    static let optionMark: CGFloat = 24
    static let optionOff = 0.5
    static let offers: CGFloat = 440
    static let offer: CGFloat = 50
    static let offerPadding: CGFloat = 8
    static let offerV: CGFloat = 6
    static let offersPadding: CGFloat = 10
    static let sign: CGFloat = 18
    static let signLeading: CGFloat = 28
    static let step: CGFloat = 22
    static let stepText: CGFloat = 32
    static let stepDot: CGFloat = 6
    static let codeH: CGFloat = 16
    static let codeV: CGFloat = 10
    static let link: CGFloat = 13
}

extension PipelineFont {
    static let sheetTitle = Self(size: 15, line: 20, weight: 600)
    static let codeToType = Self(size: 24, line: 32, weight: 500, mono: true, tracking: 0.06)
    static let clientChip = Self(size: 11, line: 18, weight: 600)
}

extension OverlaySpec {
    static let pipelineSheets = ["pipelineNew", "pipelineAdd", "pipelineConnector", "pipelineSignIn"]

    static func pipelineSheet(_ controller: PipelinesController) -> Self? {
        let sheet = controller.sheet
        let (name, id): (String, A11yID)
        switch sheet.kind {
        case .new: (name, id) = ("pipelineNew", .overlayPipelineNew)
        case .add: (name, id) = ("pipelineAdd", .overlayPipelineAdd)
        case .connector: (name, id) = ("pipelineConnector", .overlayPipelineConnector)
        case .signIn: (name, id) = ("pipelineSignIn", .overlayPipelineSignIn)
        case nil: return nil
        }
        // O que foi digitado num login não é rascunho: um clique fora não o joga no lixo.
        return Self(
            name: name, id: id, width: sheet.kind == .new ? S.widthNew : S.width, cornerRadius: S.radius, cancelAction: .pipelinesCloseSheet,
            dismissOnScrim: { sheet.typed.values.allSatisfy(\.isEmpty) }, content: { AnyView(PipelineSheetView(controller: controller)) })
    }
}

struct PipelineSheetView: View {
    let controller: PipelinesController
    /// A folha que este cartão mostra: enquanto ele sai da tela, continua sendo ela.
    @State private var last: Last?
    @State private var window: CGFloat = 0
    @State private var turn: Int

    init(controller: PipelinesController) {
        self.controller = controller
        _turn = State(initialValue: controller.sheet.turn)
    }

    private struct Last: Equatable {
        var kind: PipelineSheetModel.Kind
        var new: NewDoc?
        var add: AddDoc?
        var signIn: SignInDoc?
    }

    var body: some View {
        let sheet = controller.sheet
        let now = sheet.kind.map { Last(kind: $0, new: sheet.newDoc, add: sheet.addDoc, signIn: sheet.signIn) } ?? last
        Group {
            if let now {
                VStack(alignment: .leading, spacing: 0) {
                    head(now)
                    content(now)
                }
                .disabled(sheet.kind == nil)
            }
        }
        .environment(\.pipelineLogos, controller.logos)
        .environment(\.pipelinesBusy, controller.busy)
        .environment(\.pipelineSheetRoom, window == 0 ? .infinity : max(S.option, window - DSMetrics.overlayWindowMarginV - S.fixed))
        .background { Color.clear.containerRelativeFrame(.vertical).onGeometryChange(for: CGFloat.self) { $0.size.height } action: { window = $0 }.accessibilityHidden(true) }
        .onChange(of: now, initial: true) { last = now }
        // Outra coisa da janela tirou o cartão da tela: a folha também acabou, senão ela nunca mais abriria.
        .onDisappear { if sheet.turn == turn { controller.leaveSheet() } }
    }

    private func head(_ now: Last) -> some View {
        let mark: DocMark? = now.signIn?.mark, title = switch now.kind {
        case .new: now.new?.title ?? String(localized: "New pipeline", bundle: .module)
        case .add(_, let kind, _): now.add?.title ?? (kind == "step" ? String(localized: "Add a step", bundle: .module) : String(localized: "Add an app", bundle: .module))
        case .connector: String(localized: "Build a connector", bundle: .module)
        case .signIn: now.signIn?.title ?? String(localized: "Sign in", bundle: .module)
        }
        let close: A11yID = switch now.kind {
        case .new: .overlayPipelineNewClose
        case .add: .overlayPipelineAddClose
        case .connector: .overlayPipelineConnectorClose
        case .signIn: .overlayPipelineSignInClose
        }
        return HStack(spacing: S.optionGap) {
            if let mark { PipelineMark(mark, size: S.mark).foregroundStyle(DS.Color.pipelineSoft) }
            PipelineLine(title, .sheetTitle).accessibilityAddTraits(.isHeader)
            Spacer(minLength: 0)
            ActionButton(.pipelinesCloseSheet, id: close) { PipelineIcon(.cross, size: M.bareIcon) }
                .buttonStyle(PipelineButtonStyle(style: .plain, isBare: true))
                .accessibilityLabel(Text("Close", bundle: .module))
        }
        .padding(.leading, S.padding).padding(.trailing, S.headTrailing).padding(.vertical, S.headV)
        .frame(minHeight: S.head)
    }

    @ViewBuilder private func content(_ now: Last) -> some View {
        switch now.kind {
        case .new:
            if let doc = now.new { PipelineNewForm(controller: controller, doc: doc) } else { Color.clear.frame(height: S.option) }
        case .add(let name, _, _): PipelineAddList(controller: controller, name: name, doc: now.add)
        case .connector: PipelineConnectorForm(controller: controller)
        case .signIn:
            if let doc = now.signIn { PipelineSignInForm(controller: controller, doc: doc).id(doc.stage) } else { Color.clear.frame(height: S.option) }
        }
    }
}

extension EnvironmentValues {
    /// Quanto o miolo de uma folha pode ter de altura nesta janela.
    @Entry var pipelineSheetRoom: CGFloat = .infinity
}

/// O miolo de uma folha: tem a altura do que há nele, e rola quando não cabe na janela.
private struct PipelineSheetInside<Content: View>: View {
    @ViewBuilder let content: Content
    @Environment(\.pipelineSheetRoom) private var room

    var body: some View {
        PipelineCapped(most: room) {
            ViewThatFits(in: .vertical) {
                inside
                ScrollView { inside }
            }
        }
    }

    private var inside: some View {
        VStack(alignment: .leading, spacing: S.gap) { content }
            .padding(.horizontal, S.padding).padding(.top, S.top).padding(.bottom, S.padding)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct PipelineSheetFoot<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .trailing, spacing: S.optionGap) { content }
            .padding(.horizontal, S.padding).padding(.vertical, S.foot)
            .frame(maxWidth: .infinity, alignment: .trailing)
            .overlay(alignment: .top) { Rectangle().fill(DS.Color.accent).frame(height: DSMetrics.hairline) }
    }
}

/// O botão cheio do rodapé.
private struct PipelineSheetButton: View {
    let action: ActionID
    let id: A11yID
    let label: String
    let isOff: Bool
    let isBusy: Bool

    var body: some View {
        ActionButton(action, id: id) { Text(verbatim: label).pipelineFont(.bodyStrong).lineLimit(1).fixedSize() }
            .buttonStyle(PipelineButtonStyle(style: .primary, isOff: isOff))
            .disabled(isOff || isBusy)
            .opacity(isBusy ? M.busyOpacity : 1)
            .accessibilityLabel(Text(verbatim: label))
    }
}

/// Um campo com nome em cima e ajuda embaixo.
private struct PipelineLabeled<Input: View>: View {
    let label: String
    var help: String?
    @ViewBuilder let input: Input

    var body: some View {
        VStack(alignment: .leading, spacing: S.fieldGap) {
            PipelineWrap(label, .bodyMedium)
            input
            if let help, !help.isEmpty { PipelineWrap(help, .small, DS.Color.textSecondary) }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
    }
}

// MARK: New pipeline

private struct PipelineNewForm: View {
    let controller: PipelinesController
    let doc: NewDoc
    @State private var isFocused = false
    @Environment(\.actionRegistry) private var registry

    var body: some View {
        @Bindable var drafts = controller.drafts
        let place = drafts.new.chosenPlace(doc), agent = drafts.new.chosenAgent(doc)
        let shape = RoundedRectangle(cornerRadius: M.rowRadius, style: .circular)
        VStack(spacing: 0) {
            PipelineSheetInside {
                PipelineTextField(
                    text: $drafts.new.ask, placeholder: doc.placeholder, label: doc.title, font: .pageText, inset: S.askInset, least: S.ask, most: S.askMost, asked: 1,
                    submit: { Task { await registry?.performFromUI(.pipelinesCreate, .press, explainingRefusal: true) } }, focused: { isFocused = $0 })
                    .a11y(.overlayPipelineNewAsk, kind: "textarea", label: doc.title, value: drafts.new.ask)
                    .background(DS.Color.canvas, in: shape)
                    .overlay { shape.strokeBorder(DS.Color.pipelineSegment, lineWidth: DSMetrics.hairline).allowsHitTesting(false) }
                    .pipelineFocusRing(isFocused, radius: M.rowRadius)
                LazyVGrid(columns: Self.columns(S.gap), alignment: .leading, spacing: S.gap) {
                    PipelineLabeled(label: doc.name?.label ?? String(localized: "Name", bundle: .module), help: doc.name?.help) {
                        PipelineEntry(text: $drafts.new.name.limited(60), id: .overlayPipelineNewName, label: doc.name?.label ?? "", height: S.field, radius: S.fieldRadius)
                    }
                    PipelineLabeled(label: String(localized: "Client", bundle: .module)) {
                        PipelineEntry(
                            text: $drafts.new.client.limited(60), id: .overlayPipelineNewClient, label: String(localized: "Client", bundle: .module), height: S.field,
                            radius: S.fieldRadius)
                        if !doc.clients.isEmpty { clients(drafts.new.client) }
                    }
                }
                cards(String(localized: "Where it runs", bundle: .module), "place", doc.places.map { .init(id: $0.id, mark: $0.logo, label: $0.label, text: $0.text, off: $0.off) }, place) {
                    .overlayPipelineNewPlaces($0)
                }
                cards(String(localized: "Agent", bundle: .module), "agent", doc.agents.map { .init(id: $0.id, mark: $0.logo, label: $0.label, text: nil, off: $0.off) }, agent) {
                    .overlayPipelineNewAgents($0)
                }
            }
            PipelineSheetFoot {
                PipelineSheetButton(
                    action: .pipelinesCreate, id: .overlayPipelineNewCreate, label: doc.action?.label ?? String(localized: "Create", bundle: .module),
                    isOff: drafts.new.ask.allSatisfy(\.isWhitespace) || place == nil || agent == nil, isBusy: controller.sheet.isBusy)
            }
        }
    }

    private static func columns(_ gap: CGFloat) -> [GridItem] { [GridItem(.adaptive(minimum: S.column), spacing: gap, alignment: .topLeading)] }

    private func clients(_ chosen: String) -> some View {
        PipelineFlow(gap: S.fieldGap, lineGap: S.fieldGap) {
            ForEach(doc.clients, id: \.name) { client in
                let isOn = client.name == chosen
                ActionButton(.pipelinesChoose, id: .overlayPipelineNewClients(client.name), argument: .select("client|\(client.name)"), name: client.name) {
                    HStack(spacing: P.whoGap) {
                        Text(verbatim: client.letter).pipelineFont(.clientChip).foregroundStyle(.white).frame(width: S.clientLetter, height: S.clientLetter)
                            .background(DS.Color.fromDocument(client.color), in: Circle())
                        PipelineLine(client.name, .small, isOn ? DS.Color.textPrimary : DS.Color.pipelineSecond).fixedSize()
                    }
                    .padding(.leading, P.filesPaddingH).padding(.trailing, P.optionPadding).frame(height: S.client)
                }
                .buttonStyle(PipelineQuietStyle(isOn: isOn, radius: S.client / 2, line: DS.Color.pipelineSegment, lineOn: DS.Color.pipelineOff))
                .accessibilityLabel(Text(verbatim: client.name))
                .accessibilityAddTraits(isOn ? .isSelected : [])
            }
        }
    }

    private struct Card: Identifiable {
        var id: String
        var mark: DocMark
        var label: String
        var text: String?
        var off: String?
    }

    private func cards(_ title: String, _ field: String, _ list: [Card], _ chosen: String?, id: @escaping (String) -> A11yID) -> some View {
        VStack(alignment: .leading, spacing: DS.Space.s2) {
            PipelineWrap(title, .bodyMedium)
            LazyVGrid(columns: Self.columns(P.optionPadding), alignment: .leading, spacing: P.optionPadding) {
                ForEach(list) { card in
                    let isOn = card.id == chosen, isOff = card.off != nil
                    ActionButton(.pipelinesChoose, id: id(card.id), argument: .select("\(field)|\(card.id)"), tooltip: card.off, name: card.label) {
                        HStack(spacing: S.optionGap) {
                            PipelineMark(card.mark, size: S.optionMark).opacity(isOff ? S.optionOff : 1)
                            VStack(alignment: .leading, spacing: 0) {
                                PipelineLine(card.label, .bodyStrong).opacity(isOff ? S.optionOff : 1)
                                if let text = card.off ?? card.text { PipelineWrap(text, .small, DS.Color.textSecondary) }
                            }
                            Spacer(minLength: 0)
                        }
                        .padding(.horizontal, S.optionPadding).padding(.vertical, P.optionPadding)
                        .frame(maxWidth: .infinity, minHeight: S.option, alignment: .leading)
                    }
                    .buttonStyle(PipelineQuietStyle(isOn: isOn, radius: M.rowRadius, lit: DS.Color.sidebarSelected, line: DS.Color.accent, lineOn: DS.Color.pipelineOff))
                    .disabled(isOff)
                    .accessibilityLabel(Text(verbatim: [card.label, card.off ?? card.text].compactMap { $0 }.joined(separator: ", ")))
                    .accessibilityAddTraits(isOn ? .isSelected : [])
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: title))
    }
}

extension Binding where Value == String {
    fileprivate func limited(_ most: Int) -> Binding { Binding { wrappedValue } set: { wrappedValue = String($0.prefix(most)) } }
}

// MARK: Add an app, Add a step

private struct PipelineAddList: View {
    let controller: PipelinesController
    let name: String
    let doc: AddDoc?
    @Environment(\.pipelineSheetRoom) private var room
    @Environment(\.actionRegistry) private var registry

    private struct Offer: Identifiable {
        var id: String
        var mark: DocMark?
        var glyph = PipelineGlyph.library
        var title: String
        var text = ""
        var action: DocAction
    }

    var body: some View {
        @Bindable var sheet = controller.sheet
        let label = String(localized: "Search", bundle: .module)
        VStack(alignment: .leading, spacing: 0) {
            PipelineEntry(
                text: $sheet.search, id: .overlayPipelineAddSearch, label: label, placeholder: label, height: S.field, radius: P.boxRadius, icon: .search, focus: 1,
                submit: { Task { await chooseFirst() } })
                .onChange(of: sheet.search) { controller.search() }
                .padding(.horizontal, S.padding).padding(.top, S.top).padding(.bottom, S.gap)
            if let doc {
                let offers = offers(doc)
                PipelineCapped(most: min(S.offers, room)) {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: DS.Space.s0_5) {
                            ForEach(offers) { row($0) }
                            if offers.isEmpty {
                                PipelineWrap(String(localized: "Nothing here called \"\(sheet.search)\".", bundle: .module), .body, DS.Color.textSecondary).padding(S.offerPadding)
                            }
                        }
                        .padding(.horizontal, S.offersPadding).padding(.bottom, S.optionGap)
                    }
                }
            } else {
                Color.clear.frame(height: S.offer)
            }
        }
    }

    /// Return escolhe o primeiro do que foi escrito. Sem nada escrito não há o que escolher.
    private func chooseFirst() async {
        guard let doc = await controller.found(), let offer = offers(doc).first else { return }
        let command = PipelineCommand(offer.action, on: .pipeline(name))
        guard offer.action.off == nil, !controller.busy.contains(command) else { return }
        await registry?.performFromUI(.pipelinesAdd, command.argument, explainingRefusal: true)
    }

    private func offers(_ doc: AddDoc) -> [Offer] {
        var all = doc.items.compactMap { item in item.action.map { Offer(id: item.id, mark: item.mark, title: item.title, text: item.text, action: $0) } }
        if let ask = doc.ask, let action = ask.action { all.append(Offer(id: "ask", glyph: .doc(.plus), title: ask.text, action: action)) }
        if let more = doc.more, let action = more.action { all.append(Offer(id: "more", title: more.text, action: action)) }
        return all
    }

    private func row(_ offer: Offer) -> some View {
        let command = PipelineCommand(offer.action, on: .pipeline(name))
        return ActionButton(.pipelinesAdd, id: .overlayPipelineAddItem(offer.id), argument: command.argument, tooltip: offer.action.off, name: offer.title) {
            HStack(spacing: S.optionGap) {
                Group {
                    if let mark = offer.mark { PipelineBadge(mark: mark) } else {
                        PipelineIcon(offer.glyph, size: P.markSmall).foregroundStyle(DS.Color.pipelineSoft).frame(width: M.bare, height: M.bare)
                            .background(DS.Color.sidebarSelected, in: RoundedRectangle(cornerRadius: PipelineBoxMetrics.badgeRadius, style: .circular))
                    }
                }
                VStack(alignment: .leading, spacing: 0) {
                    PipelineLine(offer.title, .bodyStrong)
                    if !offer.text.isEmpty { PipelineLine(offer.text, .small, DS.Color.textSecondary) }
                }
                Spacer(minLength: 0)
                PipelineLine(offer.action.label, .bodyMedium).fixedSize().padding(.horizontal, P.boxHeadH - DSMetrics.hairline).frame(height: M.bare)
                    .overlay { RoundedRectangle(cornerRadius: M.buttonRadius, style: .circular).strokeBorder(DS.Color.pipelineOutline, lineWidth: DSMetrics.hairline) }
            }
            .padding(.horizontal, S.offerPadding).padding(.vertical, S.offerV).frame(minHeight: S.offer)
        }
        .buttonStyle(PipelineQuietStyle(radius: P.boxRadius))
        .disabled(offer.action.off != nil || controller.busy.contains(command))
        .opacity(controller.busy.contains(command) ? M.busyOpacity : 1)
        .accessibilityLabel(Text(verbatim: [offer.title, offer.text].filter { !$0.isEmpty }.joined(separator: ", ")))
    }
}

// MARK: Build a connector

/// Da Library: que app, e em qual pipeline.
private struct PipelineConnectorForm: View {
    let controller: PipelinesController

    var body: some View {
        @Bindable var drafts = controller.drafts
        let pipelines = controller.home?.pipelines.map(\.name) ?? [], app = String(localized: "App", bundle: .module), pipeline = String(localized: "Pipeline", bundle: .module)
        if pipelines.isEmpty {
            PipelineSheetInside {
                if let empty = controller.home?.empty { PipelineWrap(empty.text, .body, DS.Color.pipelineSecond) }
                if let new = controller.home?.new { PipelineActionButton(action: new, target: .none).frame(maxWidth: .infinity, alignment: .trailing) }
            }
        } else {
            VStack(spacing: 0) {
                PipelineSheetInside {
                    PipelineLabeled(label: app) {
                        PipelineEntry(text: $drafts.connector.app.limited(80), id: .overlayPipelineConnectorApp, label: app, height: S.field, radius: S.fieldRadius, focus: 1)
                    }
                    PipelineLabeled(label: pipeline) {
                        PipelineChoiceField(
                            id: .overlayPipelineConnectorPipeline, label: pipeline, options: pipelines.map { DocChoice(id: $0, label: $0) },
                            chosen: drafts.connector.pipeline ?? pipelines[0], action: .pipelinesChoose) { .select("pipeline|\($0)") }
                    }
                }
                PipelineSheetFoot {
                    PipelineSheetButton(
                        action: .pipelinesBuild, id: .overlayPipelineConnectorBuild, label: String(localized: "Build", bundle: .module),
                        isOff: drafts.connector.app.allSatisfy(\.isWhitespace), isBusy: controller.sheet.isBusy)
                }
            }
        }
    }
}

// MARK: Entrar numa conta

extension SignInDoc {
    /// Outro estado, outros campos ou outra lista: outro miolo, e o foco vai para o começo dele.
    fileprivate var stage: String { ([state.rawValue] + fields.map(\.id) + [String(steps.count)]).joined(separator: " ") }

    /// Em que botão o foco nasce quando não há campo: no último, que é o que continua, menos quando há um sim entre eles.
    var firstAction: DocAction? { actions.contains { ["sign_in.allow", "sign_in.account"].contains($0.id) } ? actions.first : actions.last }
}

private struct PipelineSignInForm: View {
    let controller: PipelinesController
    let doc: SignInDoc
    /// Quantas vezes o Tab trouxe o foco para cada campo.
    @State private var turns: [String: Int] = [:]
    @FocusState private var focused: DocAction?
    @Environment(\.actionRegistry) private var registry

    var body: some View {
        let target = PipelineCommand.Target.signIn(doc.id), isDone = doc.state == .done
        VStack(spacing: 0) {
            PipelineSheetInside {
                if doc.text != nil || isDone && doc.account != nil {
                    VStack(alignment: .leading, spacing: S.fieldGap) {
                        if let text = doc.text {
                            HStack(alignment: .top, spacing: P.fixGap) {
                                sign.padding(.top, DS.Space.s0_5)
                                PipelineWrap(text, .pageText, doc.state == .failed ? DS.Color.pipelineBadText : DS.Color.textPrimary).textSelection(.enabled)
                            }
                        }
                        if isDone, let account = doc.account { PipelineWrap(account, .body, DS.Color.pipelineSecond).padding(.leading, S.signLeading) }
                    }
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isStaticText)
                }
                if let code = doc.code { self.code(code) }
                if !doc.steps.isEmpty { steps(isDone) }
                ForEach(Array(doc.fields.enumerated()), id: \.element.id) { index, field in
                    PipelineLabeled(label: field.label, help: field.help) { entry(field, at: index) }
                }
            }
            PipelineSheetFoot {
                if let goes = doc.goesTo {
                    HStack(alignment: .top, spacing: DS.Space.s2) {
                        PipelineIcon(.lock, size: P.sign).padding(.top, DSMetrics.hairline)
                        VStack(alignment: .leading, spacing: 0) {
                            PipelineWrap(goes.text, .body, DS.Color.textSecondary)
                            if let by = goes.by { PipelineWrap(by, .body, DS.Color.pipelineWarnText) }
                        }
                    }
                    .foregroundStyle(DS.Color.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .accessibilityElement(children: .combine)
                }
                HStack(spacing: M.buttonGap) {
                    ForEach(doc.actions, id: \.self) { PipelineActionButton(action: $0, target: target).focused($focused, equals: $0) }
                }
            }
        }
        .onAppear { if doc.fields.isEmpty { focused = doc.firstAction } }
    }

    /// Enquanto alguém faz algo fora daqui, a roda diz que esta folha está esperando.
    @ViewBuilder private var sign: some View {
        switch doc.state {
        case .browser, .window, .checking, .code:
            PipelineWheel(color: DS.Color.textPrimary, rest: DS.Color.pipelineSegment, line: PipelineBoxMetrics.wheelLine).frame(width: P.sign, height: P.sign)
        case .confirm: PipelineIcon(.shield, size: S.sign).foregroundStyle(DS.Color.locate)
        case .done: PipelineIcon(.check, size: S.sign, weight: PipelineBoxMetrics.checkWeight).foregroundStyle(DS.Color.dataValid)
        case .failed: PipelineIcon(.alert, size: S.sign).foregroundStyle(DS.Color.pipelineBadText)
        default: EmptyView()
        }
    }

    /// O que se digita aqui vai do campo para a memória da folha, e dela para o serviço no clique. Enter manda.
    private func entry(_ field: SignInDoc.Field, at index: Int) -> some View {
        let sheet = controller.sheet, fields = doc.fields
        return PipelineEntry(
            text: Binding { sheet.typed[field.id] ?? "" } set: { sheet.typed[field.id] = $0 }, id: .overlayPipelineSignInField(field.id), label: field.label,
            isSecret: field.secret, height: S.field, radius: S.fieldRadius, focus: turns[field.id, default: 0] + (index == 0 ? 1 + sheet.focus : 0),
            submit: {
                guard let next = doc.actions.first(where: { $0.id == "sign_in.next" && $0.off == nil }) else { return }
                Task { await registry?.performFromUI(.pipelinesDo, PipelineCommand(next, on: .signIn(doc.id)).argument, named: next.label, explainingRefusal: true) }
            },
            move: { turns[fields[(index + $0 + fields.count) % fields.count].id, default: 0] += 1 })
            .dropDestination(for: URL.self) { files, _ in
                guard let file = files.first, file.isFileURL else { return false }
                Task { await sheet.drop(file, on: field.id) }
                return true
            }
    }

    private func code(_ code: String) -> some View {
        VStack(alignment: .leading, spacing: S.optionGap) {
            HStack(spacing: S.optionPadding) {
                PipelineLine(code, .codeToType).fixedSize().textSelection(.enabled)
                    .padding(.horizontal, S.codeH).padding(.vertical, S.codeV)
                    .background(DS.Color.canvas, in: RoundedRectangle(cornerRadius: M.rowRadius, style: .circular))
                    .overlay { RoundedRectangle(cornerRadius: M.rowRadius, style: .circular).strokeBorder(DS.Color.pipelineSegment, lineWidth: DSMetrics.hairline) }
                ActionButton(.pipelinesCopyCode, id: .overlayPipelineSignInCopy) {
                    Text(String(localized: "pipelines.copy", defaultValue: "Copy", bundle: .module)).pipelineFont(.bodyMedium).lineLimit(1).fixedSize()
                }
                .buttonStyle(PipelineButtonStyle(style: .outline))
            }
            if let url = doc.url { PipelineAddress(url: url, target: .signIn(doc.id), id: .overlayPipelineSignInStep("0")) }
        }
    }

    private func steps(_ isDone: Bool) -> some View {
        VStack(alignment: .leading, spacing: P.fixGap) {
            ForEach(Array(doc.steps.enumerated()), id: \.offset) { index, step in
                HStack(alignment: .top, spacing: 0) {
                    Group {
                        if isDone {
                            Circle().fill(DS.Color.dataValid).frame(width: S.stepDot, height: S.stepDot).frame(width: S.signLeading, height: S.step)
                        } else {
                            PipelineLine(String(index + 1), .smallStrong).fixedSize().frame(width: S.step, height: S.step).background(DS.Color.accent, in: Circle())
                                .frame(width: S.stepText, alignment: .leading)
                        }
                    }
                    VStack(alignment: .leading, spacing: P.optionText) {
                        PipelineWrap(step.text, .body)
                        if let url = step.url { PipelineAddress(url: url, target: .signIn(doc.id), id: .overlayPipelineSignInStep(String(index + 1))) }
                    }
                    .padding(.top, DS.Space.s0_5)
                }
                .accessibilityElement(children: .contain)
            }
        }
    }
}

/// Um link: para onde vai está à vista antes do clique. O nome do site aparece sempre inteiro; o resto corta no meio.
private struct PipelineAddress: View {
    let url: URL
    let target: PipelineCommand.Target
    let id: A11yID
    @State private var isHovered = false

    var body: some View {
        let shown = Self.short(url.absoluteString), open = DocAction(id: "ui.open", label: shown, args: ["url": .text(url.absoluteString)])
        ActionButton(.pipelinesDo, id: id, argument: PipelineCommand(open, on: target).argument, tooltip: url.absoluteString) {
            HStack(spacing: S.fieldGap) {
                Text(verbatim: shown).underline(isHovered).pipelineParagraph(.body)
                PipelineIcon(.arrow, size: S.link)
            }
            .foregroundStyle(DS.Color.pipelineInfoText)
        }
        .buttonStyle(PipelineQuietStyle(lit: .clear))
        .onHover { isHovered = $0 }
        .accessibilityLabel(Text(verbatim: shown))
        .accessibilityAddTraits(.isLink)
    }

    static func short(_ url: String) -> String {
        let bare = String(url.trimmingPrefix("https://")), site = bare.prefix { !"/?#".contains($0) }.count
        return bare.count > site + 40 ? "\(bare.prefix(site + 22))…\(bare.suffix(14))" : bare
    }
}
