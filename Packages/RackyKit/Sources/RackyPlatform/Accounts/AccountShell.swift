import Foundation

/// A função de shell que faz o `claude` digitado em qualquer terminal usar a conta escolhida.
public enum AccountShell {
    static let begin = "# Racky: Claude accounts"
    static let end = "# Racky: end"

    /// Serve em zsh e bash. `function claude` (sem parênteses) convive com um alias `claude` que a pessoa já tenha. Dentro de uma sessão do
    /// Claude, ou com a pasta já escolhida, nada muda.
    public static func function(helper: String, kind: AccountKind = .claude) -> String {
        """
        \(begin)
        function \(kind.command) {
          local dir=""
          if [ -z "$\(kind.environmentVariable)$CLAUDECODE" ]; then dir="$(\(quoted(helper)) account path 2>/dev/null)"; fi
          if [ -n "$dir" ]; then \(kind.environmentVariable)="$dir" command \(kind.command) "$@"; else command \(kind.command) "$@"; fi
        }
        \(end)
        """
    }

    static func quoted(_ text: String) -> String { "'" + text.replacingOccurrences(of: "'", with: #"'\''"#) + "'" }

    public static func isInstalled(in file: URL) -> Bool {
        (try? String(contentsOf: file, encoding: .utf8))?.contains(begin) == true
    }

    /// Acrescenta a função no fim do arquivo (só depois de a pessoa confirmar as linhas); um bloco que o Racky já pôs é trocado no
    /// lugar. Segue um link simbólico (dotfiles) em vez de trocá-lo por um arquivo.
    public static func install(_ function: String, in file: URL) throws {
        let target = file.resolvingSymlinksInPath()
        let exists = FileManager.default.fileExists(atPath: target.path)
        // Arquivo que existe mas não é UTF-8 legível: falha em vez de gravar por cima.
        var text = exists ? try String(contentsOf: target, encoding: .utf8) : ""
        if let start = text.range(of: begin), let stop = text.range(of: end, range: start.upperBound ..< text.endIndex) {
            text.replaceSubrange(start.lowerBound ..< stop.upperBound, with: function)
        } else {
            if !text.isEmpty, !text.hasSuffix("\n") { text += "\n" }
            text += (text.isEmpty ? "" : "\n") + function + "\n"
        }
        let mode = (try? FileManager.default.attributesOfItem(atPath: target.path))?[.posixPermissions]
        try Data(text.utf8).write(to: target, options: .atomic)
        if let mode { try? FileManager.default.setAttributes([.posixPermissions: mode], ofItemAtPath: target.path) }
    }
}
