import AppKit
import SwiftUI

/// Logo oficial de um app ou serviço, nas cores dele. Os desenhos são os mesmos da página web: a fonte é
/// `runtime/pipelines/logos/` e `scripts/gen-app-logos.py` copia para cá a versão para fundo escuro.
public struct DSAppLogo: View {
    private enum Source {
        case brand(DSAppBrand)
        case file(URL)
    }

    /// As medidas de um passo no canvas, em 30: ícone de serviço da AWS 30 (raio 7); os outros, 20 num quadrado (raio 9).
    private enum Ratio {
        static let inner: CGFloat = 20 / 30
        static let ownCorner: CGFloat = 7 / 30
        static let squareCorner: CGFloat = 9 / 30
    }

    private let source: Source
    private let size: CGFloat
    private let tile: Bool

    /// `id` de `brands.json`; o que o Racky não conhece vira o desenho neutro. `tile`: ocupa um quadrado de lado `size`, como a
    /// caixa de um passo; sem ele, só o logo.
    public init(_ id: String, size: CGFloat, tile: Bool = false) {
        self.source = .brand(DSAppBrand(rawValue: id) ?? .app)
        self.size = size
        self.tile = tile
    }

    /// O `logo.svg` que um agente salvou na pasta de um pipeline, já conferido pelo Racky. Se sumiu ou não abre, desenho neutro.
    public init(file: URL, size: CGFloat, tile: Bool = false) {
        self.source = .file(file)
        self.size = size
        self.tile = tile
    }

    public var body: some View {
        Group {
            if case .brand(let brand) = source, brand.isTile {
                mark(size: size).clipShape(RoundedRectangle(cornerRadius: size * Ratio.ownCorner))
            } else if tile {
                mark(size: size * Ratio.inner)
                    .frame(width: size, height: size)
                    .background(RoundedRectangle(cornerRadius: size * Ratio.squareCorner).fill(DS.Color.sidebarSelected))
            } else {
                mark(size: size)
            }
        }
        .accessibilityHidden(true)
    }

    private func mark(size: CGFloat) -> some View {
        Image(nsImage: image).renderingMode(.original).resizable().interpolation(.high).aspectRatio(contentMode: .fit)
            .frame(width: size, height: size)
    }

    private var image: NSImage {
        switch source {
        case .brand(let brand): DSAppLogoImages.image(brand)
        case .file(let url): DSAppLogoImages.image(url) ?? DSAppLogoImages.image(.app)
        }
    }
}

@MainActor
enum DSAppLogoImages {
    private static var brands: [DSAppBrand: NSImage] = [:]
    private static var files: [String: (saved: Date, image: NSImage?)] = [:]
    /// O mesmo limite do conferidor (`standard.MAX_LOGO`): o arquivo é lido na thread da tela.
    private static let largestFile = 200 * 1024

    static func image(_ brand: DSAppBrand) -> NSImage {
        if let cached = brands[brand] { return cached }
        let url = Bundle.module.url(forResource: brand.rawValue, withExtension: "svg", subdirectory: "AppLogos")
        let image = url.flatMap { NSImage(contentsOf: $0) } ?? NSImage()
        brands[brand] = image
        return image
    }

    /// O agente pode trocar o arquivo com a tela aberta: a imagem guardada só vale para a mesma data de gravação. Um atalho
    /// não entra: o tamanho lido seria o do atalho, e o desenho, um arquivo qualquer do Mac.
    static func image(_ file: URL) -> NSImage? {
        var file = file
        file.removeAllCachedResourceValues()
        guard let values = try? file.resourceValues(forKeys: [.isRegularFileKey, .contentModificationDateKey, .fileSizeKey]),
              values.isRegularFile == true, let saved = values.contentModificationDate,
              let bytes = values.fileSize, bytes <= largestFile else { return nil }
        if let cached = files[file.path], cached.saved == saved { return cached.image }
        let image = NSImage(contentsOf: file)
        files[file.path] = (saved, image)
        return image
    }
}
