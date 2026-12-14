// background.swift - desenha o fundo da janela do Racky.dmg (680x460 pt) em @1x e @2x e junta os dois num TIFF multi-resolução.
//
// Contrato
//   Entrada : pasta de saída (padrão: a pasta deste script). Lê site/assets/fonts/Geist-Variable.woff2 (Geist, a fonte do site).
//   Efeitos : escreve <saida>/background.tiff: 680x460 e 1360x920 juntos por `tiffutil -cathidpicheck` (o que o Finder usa para
//             ficar nítido em Retina). Os PNGs intermediários ficam numa pasta temporária. Só isso.
//   Formato : RGB opaco, sem canal alfa: com alfa o Finder do macOS 26 ignora o fundo e mostra a janela lisa.
//   Layout  : TEM de bater com scripts/dmg/settings.py (ícones de 128 pt centrados em (180, 196) e (500, 196)). Coordenadas aqui
//             são as do Finder: origem no canto superior esquerdo, em pontos. O que importa (título, ícones, seta, aviso) fica
//             nos 360 pt de cima: quem liga a barra de abas, de caminho e de status no Finder perde uns 100 pt embaixo, e lá só
//             há decoração.
//   Cores   : os valores "light" de design/tokens/colors.json (Racky v5): fundo sidebar #f5f5f5, cartões canvas #ffffff, gavetas
//             panel #fafafa, borda #e5e5e5, texto #0a0a0a / #737373, e o azul locate #155dfc só na seta (é a ação que o usuário
//             faz). Claro de propósito: o Finder do macOS 26 escreve o nome dos ícones em preto sobre qualquer imagem de fundo,
//             mesmo no modo escuro (medido; o DMG não escolhe essa cor), então um fundo escuro deixaria "Racky" e "Applications"
//             ilegíveis. Sem gradiente, sem emoji.
//   Arte    : computadorzinhos (janelas de VM com o rosto de um agente), racks e cubos como o do ícone, espalhados nas bordas.
//             Os rostos são os do app: cópia de AgentAvatarGenerator.svg (RackyCore/Agents), com os mesmos nomes sempre.
// Uso: swift scripts/dmg/background.swift [pasta-de-saida]   (depois commite background.tiff; o release.sh usa o TIFF commitado)
import AppKit
import CoreText

let here = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
let root = here.deletingLastPathComponent().deletingLastPathComponent()
let outDir = CommandLine.arguments.count >= 2 ? URL(fileURLWithPath: CommandLine.arguments[1]) : here
let fontURL = root.appendingPathComponent("site/assets/fonts/Geist-Variable.woff2")

func die(_ s: String) -> Never { FileHandle.standardError.write(Data("ERRO: \(s)\n".utf8)); exit(1) }

// --- geometria (pontos, origem no topo) ---------------------------------------------------------------------------------------
let canvas = CGSize(width: 680, height: 460)
let iconY: CGFloat = 196
let appX: CGFloat = 180, appsX: CGFloat = 500

// --- cores (tokens) -----------------------------------------------------------------------------------------------------------
func hex(_ v: UInt32, _ a: CGFloat = 1) -> NSColor {
    NSColor(srgbRed: CGFloat((v >> 16) & 0xff) / 255, green: CGFloat((v >> 8) & 0xff) / 255, blue: CGFloat(v & 0xff) / 255, alpha: a)
}
let cCanvas = hex(0xf5f5f5), cChrome = hex(0xffffff), cPanel = hex(0xfafafa), cBorder = hex(0xe5e5e5)
let cText = hex(0x0a0a0a), cTextSecondary = hex(0x0a0a0a, 0.72), cTextTertiary = hex(0x737373), cAction = hex(0x155dfc)
/// Tinta do texto (#0a0a0a) com opacidade: traços, leds e linhas de "terminal" dos desenhos.
func ink(_ a: CGFloat) -> NSColor { hex(0x0a0a0a, a) }

// --- Geist (variável; o eixo wght vai de 100 a 900) ---------------------------------------------------------------------------
guard let descs = CTFontManagerCreateFontDescriptorsFromURL(fontURL as CFURL) as? [CTFontDescriptor], let base = descs.first
else { die("não consegui ler \(fontURL.path)") }
let wghtAxis = 0x7767_6874 // 'wght'
func geist(_ size: CGFloat, _ weight: CGFloat) -> NSFont {
    let d = CTFontDescriptorCreateCopyWithAttributes(base, [kCTFontVariationAttribute: [wghtAxis: weight]] as CFDictionary)
    return CTFontCreateWithFontDescriptor(d, size, nil) as NSFont
}

// --- rostos dos agentes: cópia fiel de AgentAvatarGenerator.svg (RackyCore/Agents/AgentAvatarGenerator.swift) -----------------
enum Avatar {
    static let backgrounds = ["#4a4038", "#3c4a41", "#4a3c42", "#46463a", "#3a4348", "#4d4338", "#40384a", "#44403c"]
    static let skins = ["#e8d9c4", "#d9c3a5", "#c9b79c", "#e4cfc0", "#b8a58f", "#d6d0c4"]
    static let ink = "#22201e"
    struct Rng {
        var s: UInt32
        init(seed: String) {
            var h: UInt32 = 2_166_136_261
            for b in seed.utf8 { h ^= UInt32(b); h = h &* 16_777_619 }
            s = h == 0 ? 1 : h
            for _ in 0..<3 { _ = next() }
        }
        mutating func next() -> UInt32 { s ^= s << 13; s ^= s >> 17; s ^= s << 5; return s }
        mutating func pick(_ n: Int) -> Int { Int(next() % UInt32(n)) }
    }
    static func svg(name: String, variant: Int = 0) -> String {
        var r = Rng(seed: "\(name)#\(variant)")
        let bg = backgrounds[r.pick(8)], skin = skins[r.pick(6)]
        let shoulders = r.pick(3), head = r.pick(4), eyes = r.pick(4), acc = r.pick(6), mouth = r.pick(3)
        let cx = 32 + r.pick(5) - 2
        let i = ink
        var o = "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><rect width=\"64\" height=\"64\" fill=\"\(bg)\"/>"
        switch shoulders {
        case 0: o += "<ellipse cx=\"32\" cy=\"68\" rx=\"26\" ry=\"20\" fill=\"\(skin)\"/>"
        case 1: o += "<rect x=\"8\" y=\"50\" width=\"48\" height=\"30\" rx=\"14\" fill=\"\(skin)\"/>"
        default: o += "<path d=\"M4 64L12 53Q32 45 52 53L60 64Z\" fill=\"\(skin)\"/>"
        }
        switch head {
        case 0: o += "<circle cx=\"\(cx)\" cy=\"28\" r=\"13\" fill=\"\(skin)\"/>"
        case 1: o += "<rect x=\"\(cx - 12)\" y=\"15\" width=\"24\" height=\"28\" rx=\"9\" fill=\"\(skin)\"/>"
        case 2: o += "<ellipse cx=\"\(cx)\" cy=\"29\" rx=\"11\" ry=\"15\" fill=\"\(skin)\"/>"
        default: o += "<path d=\"M\(cx - 12) 43V27a12 12 0 0 1 24 0V43Z\" fill=\"\(skin)\"/>"
        }
        switch eyes {
        case 0: o += "<circle cx=\"\(cx - 5)\" cy=\"29\" r=\"2\" fill=\"\(i)\"/><circle cx=\"\(cx + 5)\" cy=\"29\" r=\"2\" fill=\"\(i)\"/>"
        case 1: o += "<rect x=\"\(cx - 8)\" y=\"28\" width=\"5\" height=\"2\" rx=\"1\" fill=\"\(i)\"/><rect x=\"\(cx + 3)\" y=\"28\" width=\"5\" height=\"2\" rx=\"1\" fill=\"\(i)\"/>"
        case 2: o += "<rect x=\"\(cx - 9)\" y=\"27\" width=\"18\" height=\"4\" rx=\"2\" fill=\"\(i)\"/>"
        default: o += "<circle cx=\"\(cx - 5)\" cy=\"29\" r=\"2\" fill=\"\(i)\"/><circle cx=\"\(cx + 5)\" cy=\"29\" r=\"3\" fill=\"\(i)\"/>"
        }
        if mouth == 1 {
            o += "<rect x=\"\(cx - 3)\" y=\"37\" width=\"6\" height=\"2\" rx=\"1\" fill=\"\(i)\"/>"
        } else if mouth == 2 {
            o += "<path d=\"M\(cx - 4) 36Q\(cx) 40 \(cx + 4) 36\" fill=\"none\" stroke=\"\(i)\" stroke-width=\"2\"/>"
        }
        switch acc {
        case 1:
            o += "<circle cx=\"\(cx - 5)\" cy=\"29\" r=\"4\" fill=\"none\" stroke=\"\(i)\" stroke-width=\"2\"/>"
            o += "<circle cx=\"\(cx + 5)\" cy=\"29\" r=\"4\" fill=\"none\" stroke=\"\(i)\" stroke-width=\"2\"/>"
            o += "<rect x=\"\(cx - 1)\" y=\"28\" width=\"2\" height=\"2\" fill=\"\(i)\"/>"
        case 2:
            o += "<rect x=\"\(cx - 10)\" y=\"25\" width=\"8\" height=\"7\" rx=\"1\" fill=\"none\" stroke=\"\(i)\" stroke-width=\"2\"/>"
            o += "<rect x=\"\(cx + 2)\" y=\"25\" width=\"8\" height=\"7\" rx=\"1\" fill=\"none\" stroke=\"\(i)\" stroke-width=\"2\"/>"
        case 3: o += "<ellipse cx=\"\(cx)\" cy=\"19\" rx=\"14\" ry=\"7\" fill=\"\(i)\"/>"
        case 4: o += "<rect x=\"\(cx - 13)\" y=\"20\" width=\"26\" height=\"4\" fill=\"\(backgrounds[r.pick(8)])\"/>"
        case 5: o += "<path d=\"M\(cx - 13) 26V20Q\(cx) 8 \(cx + 13) 20V24Q\(cx) 18 \(cx - 13) 26Z\" fill=\"\(i)\"/>"
        default: break
        }
        return o + "</svg>"
    }
    static func image(_ name: String) -> NSImage {
        guard let img = NSImage(data: Data(svg(name: name).utf8)) else { die("avatar \(name): o NSImage não leu o SVG") }
        return img
    }
}

// --- peças --------------------------------------------------------------------------------------------------------------------
/// Desenha `body` com a origem no centro (x, y), girado `deg` graus.
func placed(_ x: CGFloat, _ y: CGFloat, _ deg: CGFloat, _ body: () -> Void) {
    NSGraphicsContext.saveGraphicsState()
    let t = NSAffineTransform()
    t.translateX(by: x, yBy: y)
    t.rotate(byDegrees: deg)
    t.concat()
    body()
    NSGraphicsContext.restoreGraphicsState()
}

func roundRect(_ r: NSRect, _ radius: CGFloat, fill: NSColor?, stroke: NSColor?, width: CGFloat = 1) {
    let p = NSBezierPath(roundedRect: r, xRadius: radius, yRadius: radius)
    if let fill { fill.setFill(); p.fill() }
    if let stroke { stroke.setStroke(); p.lineWidth = width; p.stroke() }
}

func dot(_ x: CGFloat, _ y: CGFloat, _ r: CGFloat, _ c: NSColor) {
    c.setFill(); NSBezierPath(ovalIn: NSRect(x: x - r, y: y - r, width: 2 * r, height: 2 * r)).fill()
}

/// Um computador do Racky: uma janelinha de VM com o rosto do agente que mora nela e duas linhas de "terminal".
func computer(_ x: CGFloat, _ y: CGFloat, _ deg: CGFloat, w: CGFloat, h: CGFloat, agent: String) {
    placed(x, y, deg) {
        let r = NSRect(x: -w / 2, y: -h / 2, width: w, height: h)
        roundRect(r, 10, fill: cChrome, stroke: cBorder)
        for k in 0..<3 { dot(r.minX + 9 + CGFloat(k) * 6.5, r.minY + 8.5, 2, ink(0.14)) }
        let bar = NSBezierPath()
        bar.move(to: NSPoint(x: r.minX, y: r.minY + 17.5)); bar.line(to: NSPoint(x: r.maxX, y: r.minY + 17.5))
        cBorder.setStroke(); bar.lineWidth = 1; bar.stroke()
        let d = min(h - 30, w * 0.42)
        let av = NSRect(x: r.minX + 9, y: r.minY + 17 + (h - 17 - d) / 2, width: d, height: d)
        NSGraphicsContext.saveGraphicsState()
        NSBezierPath(ovalIn: av).addClip()
        Avatar.image(agent).draw(in: av, from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: true, hints: nil)
        NSGraphicsContext.restoreGraphicsState()
        ink(0.08).setStroke(); let ring = NSBezierPath(ovalIn: av.insetBy(dx: 0.5, dy: 0.5)); ring.lineWidth = 1; ring.stroke()
        let lx = av.maxX + 8, lw = r.maxX - 9 - lx
        if lw > 10 {
            roundRect(NSRect(x: lx, y: av.midY - 6, width: lw, height: 3.5), 1.75, fill: ink(0.12), stroke: nil)
            roundRect(NSRect(x: lx, y: av.midY + 2.5, width: lw * 0.62, height: 3.5), 1.75, fill: ink(0.07), stroke: nil)
        }
    }
}

/// Um rack com `units` gavetas: ranhura e dois leds discretos por gaveta.
func rack(_ x: CGFloat, _ y: CGFloat, _ deg: CGFloat, w: CGFloat, units: Int) {
    let uh: CGFloat = 13, gap: CGFloat = 3, pad: CGFloat = 5
    let h = CGFloat(units) * uh + CGFloat(units - 1) * gap + 2 * pad
    placed(x, y, deg) {
        let r = NSRect(x: -w / 2, y: -h / 2, width: w, height: h)
        roundRect(r, 8, fill: cChrome, stroke: cBorder)
        for u in 0..<units {
            let ur = NSRect(x: r.minX + pad, y: r.minY + pad + CGFloat(u) * (uh + gap), width: w - 2 * pad, height: uh)
            roundRect(ur, 4, fill: cPanel, stroke: cBorder)
            roundRect(NSRect(x: ur.minX + 6, y: ur.midY - 1.25, width: ur.width * 0.45, height: 2.5), 1.25, fill: ink(0.10), stroke: nil)
            dot(ur.maxX - 14, ur.midY, 1.8, ink(u == 0 ? 0.40 : 0.16))
            dot(ur.maxX - 7.5, ur.midY, 1.8, ink(0.16))
        }
    }
}

/// O cubo do ícone em traço isométrico: hexágono com as três arestas internas.
func cube(_ x: CGFloat, _ y: CGFloat, _ s: CGFloat, alpha: CGFloat = 0.16) {
    let c30 = cos(CGFloat.pi / 6) * s, s30 = s / 2
    let top = NSPoint(x: x, y: y - s), bottom = NSPoint(x: x, y: y + s)
    let ul = NSPoint(x: x - c30, y: y - s30), ur = NSPoint(x: x + c30, y: y - s30)
    let ll = NSPoint(x: x - c30, y: y + s30), lr = NSPoint(x: x + c30, y: y + s30)
    let center = NSPoint(x: x, y: y)
    let p = NSBezierPath()
    p.move(to: top); p.line(to: ur); p.line(to: lr); p.line(to: bottom); p.line(to: ll); p.line(to: ul); p.close()
    p.move(to: ul); p.line(to: center); p.line(to: ur)
    p.move(to: center); p.line(to: bottom)
    p.lineWidth = 1.25; p.lineJoinStyle = .round; p.lineCapStyle = .round
    ink(alpha).setStroke(); p.stroke()
}

func centered(_ runs: [(String, NSFont, NSColor)], y: CGFloat, tracking: CGFloat = 0) {
    let s = NSMutableAttributedString()
    for (t, f, c) in runs { s.append(NSAttributedString(string: t, attributes: [.font: f, .foregroundColor: c, .kern: tracking])) }
    s.draw(at: NSPoint(x: ((canvas.width - s.size().width) / 2).rounded(), y: y))
}

// --- a cena -------------------------------------------------------------------------------------------------------------------
func draw() {
    cCanvas.setFill()
    NSRect(origin: .zero, size: canvas).fill()

    // Trama de pontos bem leve (o "papel" da janela).
    for gy in stride(from: CGFloat(10), to: canvas.height, by: 20) {
        for gx in stride(from: CGFloat(10), to: canvas.width, by: 20) { dot(gx, gy, 0.75, ink(0.07)) }
    }

    // Decoração nas bordas: computadores com agentes, racks e cubos. Nada passa pela faixa do título, dos ícones ou do aviso.
    cube(122, 34, 9)
    computer(58, 104, -7, w: 84, h: 58, agent: "claude")
    rack(44, 238, 5, w: 62, units: 3)
    cube(104, 318, 7, alpha: 0.12)
    computer(74, 404, 6, w: 64, h: 52, agent: "codex")
    cube(170, 424, 12)
    computer(300, 412, -3, w: 92, h: 60, agent: "opencode")
    cube(404, 388, 8, alpha: 0.12)
    computer(482, 424, 5, w: 66, h: 54, agent: "reviewer")
    rack(614, 412, -5, w: 66, units: 2)
    computer(626, 268, 6, w: 82, h: 58, agent: "researcher")
    cube(586, 168, 7, alpha: 0.12)
    computer(628, 92, -5, w: 64, h: 52, agent: "tester")
    cube(556, 30, 10)

    // Título.
    centered([("Drag Racky to Applications", geist(22, 600), cText)], y: 34, tracking: -0.2)

    // Seta curva do app para Applications (o único azul da janela: é o que o usuário faz).
    let start = NSPoint(x: appX + 78, y: iconY - 34), end = NSPoint(x: appsX - 80, y: iconY - 34)
    let ctrl = NSPoint(x: (start.x + end.x) / 2, y: iconY - 78)
    let arc = NSBezierPath()
    arc.move(to: start); arc.curve(to: end, controlPoint1: ctrl, controlPoint2: ctrl)
    arc.lineWidth = 2; arc.lineCapStyle = .round
    cAction.setStroke(); arc.stroke()
    dot(start.x, start.y, 3.5, cAction)
    let ang = atan2(end.y - ctrl.y, end.x - ctrl.x), len: CGFloat = 10, spread = CGFloat.pi / 6.5
    let head = NSBezierPath()
    head.move(to: NSPoint(x: end.x - len * cos(ang - spread), y: end.y - len * sin(ang - spread)))
    head.line(to: end)
    head.line(to: NSPoint(x: end.x - len * cos(ang + spread), y: end.y - len * sin(ang + spread)))
    head.lineWidth = 2; head.lineCapStyle = .round; head.lineJoinStyle = .round
    head.stroke()

    // Aviso do primeiro uso de um app sem Developer ID (texto do macOS 26: "“Racky” Not Opened" e o botão Open Anyway).
    let small = geist(11.5, 400), smallStrong = geist(11.5, 500)
    let card = NSRect(x: 150, y: 304, width: canvas.width - 300, height: 46)
    roundRect(card.insetBy(dx: 0.5, dy: 0.5), 12, fill: cChrome, stroke: cBorder)
    centered([("First open: if macOS says “Racky” Not Opened, go to", small, cTextTertiary)], y: card.minY + 8)
    centered([
        ("System Settings › Privacy & Security", smallStrong, cTextSecondary),
        (" and click ", small, cTextTertiary),
        ("Open Anyway", smallStrong, cTextSecondary),
        (".", small, cTextTertiary),
    ], y: card.minY + 24)
}

// Opaco de propósito: com canal alfa (RGBA) o Finder do macOS 26 ignora o fundo e mostra a janela lisa.
func render(scale: CGFloat, to url: URL) {
    let pw = Int(canvas.width * scale), ph = Int(canvas.height * scale)
    guard let space = CGColorSpace(name: CGColorSpace.sRGB),
          let cg = CGContext(data: nil, width: pw, height: ph, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                             bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
    else { die("contexto") }
    // Origem no topo, em pontos.
    cg.translateBy(x: 0, y: CGFloat(ph))
    cg.scaleBy(x: scale, y: -scale)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(cgContext: cg, flipped: true)
    draw()
    NSGraphicsContext.restoreGraphicsState()
    guard let image = cg.makeImage(),
          let dest = CGImageDestinationCreateWithURL(url as CFURL, "public.png" as CFString, 1, nil)
    else { die("png") }
    CGImageDestinationAddImage(dest, image, [kCGImagePropertyDPIWidth: 72 * scale, kCGImagePropertyDPIHeight: 72 * scale] as CFDictionary)
    guard CGImageDestinationFinalize(dest) else { die("\(url.path): não consegui gravar") }
}

let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("racky-dmg-background-\(getpid())")
do {
    try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    try FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
} catch { die("\(error)") }
let p1 = tmp.appendingPathComponent("background.png"), p2 = tmp.appendingPathComponent("background@2x.png")
let tiff = outDir.appendingPathComponent("background.tiff")
render(scale: 1, to: p1)
render(scale: 2, to: p2)
let t = Process()
t.executableURL = URL(fileURLWithPath: "/usr/bin/tiffutil")
t.arguments = ["-cathidpicheck", p1.path, p2.path, "-out", tiff.path]
do { try t.run() } catch { die("tiffutil: \(error)") }
t.waitUntilExit()
guard t.terminationStatus == 0 else { try? FileManager.default.removeItem(at: tmp); die("tiffutil saiu com \(t.terminationStatus)") }
try? FileManager.default.removeItem(at: tmp)
print("ok: \(tiff.path)")
