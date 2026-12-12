package main

import (
	"strings"
	"unicode"
	"unicode/utf8"
)

// O guard é a segunda barreira, depois da transação somente-leitura (e a principal no SQL Server, que não tem transação
// somente-leitura, e no Oracle, onde uma transação autônoma escapa dela). Ele lê o comando como o lexer do servidor leria
// (textos, identificadores entre aspas, comentários) e só deixa passar UM comando que começa com uma palavra de leitura e
// não contém nada que escreva, rode código, abra arquivo ou rede.
//
// Regra geral: na dúvida, recusa. Tudo o que o servidor poderia ler de um jeito diferente do nosso (comentário executável,
// fim de linha ambíguo, caractere estranho fora de aspas, texto sem fechar) é recusado em vez de adivinhado: uma consulta
// esquisita recusada custa uma nova tentativa, uma escrita custa a confiança.

type tokKind uint8

const (
	tkWord   tokKind = iota // palavra solta: palavra-chave, nome ou número (em maiúsculas)
	tkQuoted                // identificador entre aspas, crases ou colchetes (conteúdo em maiúsculas)
	tkString                // literal de texto (o conteúdo não interessa)
	tkPunct                 // um caractere de pontuação
)

type token struct {
	kind tokKind
	text string
}

func (t token) is(kind tokKind, text string) bool { return t.kind == kind && t.text == text }

// isIdent: um nome (solto ou entre aspas), não um número.
func (t token) isIdent() bool {
	return t.kind == tkQuoted || (t.kind == tkWord && t.text != "" && (t.text[0] < '0' || t.text[0] > '9'))
}

// lexMode é o que muda a leitura de aspas no MySQL/MariaDB conforme o sql_mode da sessão (lido do servidor antes de
// conferir a consulta; ver session.lexMode). O valor zero é o padrão do MySQL.
type lexMode struct {
	noBackslash bool // NO_BACKSLASH_ESCAPES: a barra invertida não escapa nada dentro de um texto
	ansiQuotes  bool // ANSI_QUOTES: "x" é identificador, não texto
	brackets    bool // MariaDB com sql_mode=MSSQL: [x] é identificador
}

// parseMySQLMode lê o valor de @@sql_mode.
func parseMySQLMode(sqlMode string) lexMode {
	var m lexMode
	for _, part := range strings.Split(strings.ToUpper(sqlMode), ",") {
		switch strings.TrimSpace(part) {
		case "NO_BACKSLASH_ESCAPES":
			m.noBackslash = true
		case "ANSI_QUOTES", "ANSI", "ORACLE", "DB2", "MAXDB", "POSTGRESQL":
			m.ansiQuotes = true
		case "MSSQL":
			m.ansiQuotes = true
			m.brackets = true
		}
	}
	return m
}

func refuse(what string) error { return invalid("Racky only reads: " + what) }

// Dicas do otimizador do MySQL (/*+ … */) que mexem na sessão ou no limite de recursos durante o comando.
var mysqlHintDeny = map[string]bool{"SET_VAR": true, "RESOURCE_GROUP": true}

// lex separa o comando em tokens, sem comentários. Devolve erro (recusa) para tudo o que é ambíguo.
func lex(engine, sql string, mode lexMode) ([]token, error) {
	if !utf8.ValidString(sql) {
		return nil, refuse("the query has bytes that are not valid text.")
	}
	n := len(sql)
	for i := 0; i < n; i++ {
		// Caracteres de controle (o NUL encerra comentário em alguns lexers; os outros não têm por que estar numa consulta).
		if c := sql[i]; (c < 0x20 && c != '\t' && c != '\n' && c != '\r') || c == 0x7f {
			return nil, refuse("the query has a control character; remove it and try again.")
		}
	}
	var toks []token
	wordStart := -1
	flush := func(end int) {
		if wordStart >= 0 {
			toks = append(toks, token{tkWord, foldUpper(sql[wordStart:end])})
			wordStart = -1
		}
	}
	at := func(i int) byte {
		if i < n {
			return sql[i]
		}
		return 0
	}
	i := 0
	for i < n {
		c := sql[i]
		switch {
		case c == ' ' || c == '\t' || c == '\n' || c == '\r':
			flush(i)
			i++

		case c == '\'':
			// Oracle: q'[…]' (ou nq'…'), o texto com delimitador próprio. A palavra colada antes da aspa decide.
			if engine == "oracle" && wordStart >= 0 {
				prefix := strings.ToUpper(sql[wordStart:i])
				if prefix == "Q" || prefix == "NQ" {
					end, err := oracleQuoteEnd(sql, i)
					if err != nil {
						return nil, err
					}
					wordStart = -1
					toks = append(toks, token{tkString, ""})
					i = end
					continue
				}
				if strings.HasSuffix(prefix, "Q") {
					return nil, refuse("a quote right after \"" + sql[wordStart:i] + "\" is ambiguous; put a space before the quote.")
				}
			}
			flush(i)
			end, _, err := quotedEnd(sql, i, '\'', engine == "mysql" && !mode.noBackslash)
			if err != nil {
				return nil, err
			}
			toks = append(toks, token{tkString, ""})
			i = end

		case c == '"':
			flush(i)
			// MySQL sem ANSI_QUOTES: texto (com escape de barra). Nos outros casos: identificador, sem escape de barra.
			isString := engine == "mysql" && !mode.ansiQuotes
			end, content, err := quotedEnd(sql, i, '"', isString && !mode.noBackslash)
			if err != nil {
				return nil, err
			}
			if isString {
				toks = append(toks, token{tkString, ""})
			} else {
				toks = append(toks, token{tkQuoted, foldUpper(content)})
			}
			i = end

		case c == '`':
			if engine != "mysql" {
				hint := `"…"`
				if engine == "sqlserver" {
					hint = `[…] or "…"`
				}
				return nil, refuse("the backtick (`) is not a quote on this database; quote names with " + hint + ".")
			}
			flush(i)
			end, content, err := quotedEnd(sql, i, '`', false)
			if err != nil {
				return nil, err
			}
			toks = append(toks, token{tkQuoted, foldUpper(content)})
			i = end

		case c == '[' && (engine == "sqlserver" || (engine == "mysql" && mode.brackets)):
			flush(i)
			end, content, err := quotedEnd(sql, i, ']', false)
			if err != nil {
				return nil, err
			}
			toks = append(toks, token{tkQuoted, foldUpper(content)})
			i = end

		case c == '-' && at(i+1) == '-':
			// No MySQL "--" só é comentário seguido de espaço (ou fim): "5--1" é 5 - (-1), e o que vem depois é código.
			if next := at(i + 2); engine == "mysql" && i+2 < n && next != ' ' && next != '\t' && next != '\n' && next != '\r' {
				flush(i)
				toks = append(toks, token{tkPunct, "-"}, token{tkPunct, "-"})
				i += 2
				continue
			}
			flush(i)
			end, err := lineCommentEnd(sql, i+2)
			if err != nil {
				return nil, err
			}
			i = end

		case c == '#' && engine == "mysql":
			flush(i)
			end, err := lineCommentEnd(sql, i+1)
			if err != nil {
				return nil, err
			}
			i = end

		case c == '/' && at(i+1) == '*':
			flush(i)
			end, err := blockCommentEnd(engine, sql, i)
			if err != nil {
				return nil, err
			}
			i = end

		case isWordByte(engine, c):
			if wordStart < 0 {
				wordStart = i
			}
			i++

		case c >= 0x80:
			// Fora de aspas só entram letras (nomes com acento). Espaços e sinais Unicode são lidos de jeitos diferentes por
			// cada servidor (o SQL Server trata alguns como espaço), e as formas de largura inteira imitam letras ASCII.
			r, size := utf8.DecodeRuneInString(sql[i:])
			if !(unicode.IsLetter(r) || unicode.IsMark(r) || unicode.IsDigit(r)) || looksLikeASCII(r) {
				return nil, refuse("the query has an unusual character (" + string(r) + ") outside quotes; remove it or retype that part.")
			}
			if wordStart < 0 {
				wordStart = i
			}
			i += size

		case c == '@' && engine == "oracle":
			return nil, refuse("database links (@) are not allowed.")

		default:
			flush(i)
			toks = append(toks, token{tkPunct, string(c)})
			i++
		}
	}
	flush(n)
	return toks, nil
}

// looksLikeASCII: letras e dígitos Unicode que são variantes de um caractere ASCII (ª, ², ℂ, ﬁ, largura inteira,
// alfabetos matemáticos). Um servidor que normalize o texto leria ali uma palavra que o guard não viu.
func looksLikeASCII(r rune) bool {
	switch {
	case r == 0xAA, r == 0xBA, r == 0xB2, r == 0xB3, r == 0xB9:
	case r >= 0x02B0 && r <= 0x02FF, r >= 0x1D00 && r <= 0x1DBF: // letras modificadoras
	case r >= 0x2070 && r <= 0x209F, r >= 0x2100 && r <= 0x218F: // sobrescritos, símbolos de letra, numerais romanos
	case r >= 0x2460 && r <= 0x24FF, r >= 0x1F100 && r <= 0x1F1FF: // letras e números em círculo
	case r >= 0xFB00 && r <= 0xFB06, r >= 0xFF00 && r <= 0xFFEF: // ligaduras, largura inteira
	case r >= 0x1D400 && r <= 0x1D7FF: // alfabetos matemáticos
	default:
		return false
	}
	return true
}

// foldUpper põe em maiúsculas passando antes por minúsculas, para que letras que "viram" ASCII (K de Kelvin, ı sem
// ponto) caiam na forma ASCII.
func foldUpper(s string) string { return strings.ToUpper(strings.ToLower(s)) }

// isWordByte: os caracteres ASCII que continuam um nome em cada servidor. O "@" só no SQL Server (no MySQL "INTO@a" é
// INTO seguido de variável; no Oracle é database link). O "#" no MySQL abre comentário e é tratado antes.
func isWordByte(engine string, c byte) bool {
	switch {
	case c == '_' || c == '$' || (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'):
		return true
	case c == '#':
		return engine != "mysql"
	case c == '@':
		return engine == "sqlserver"
	}
	return false
}

// quotedEnd acha o fim de um trecho entre aspas que começa em sql[start] e fecha com closer (dobrado = escapado).
// Devolve a posição depois do fechamento e o conteúdo. Sem fechamento é recusa: o servidor poderia ler de outro jeito.
func quotedEnd(sql string, start int, closer byte, backslash bool) (int, string, error) {
	n := len(sql)
	i := start + 1
	for i < n {
		c := sql[i]
		if backslash && c == '\\' {
			i += 2
			continue
		}
		if c == closer {
			if i+1 < n && sql[i+1] == closer {
				i += 2
				continue
			}
			return i + 1, sql[start+1 : i], nil
		}
		i++
	}
	return 0, "", refuse("a quote (" + sql[start:start+1] + ") is never closed.")
}

// oracleQuoteEnd lê q'X…X' a partir da aspa em sql[quote]. O delimitador é um caractere ASCII visível; ([{< fecham com
// o par. Um delimitador fora disso é recusado (o servidor pode contá-lo em bytes de outro jeito).
func oracleQuoteEnd(sql string, quote int) (int, error) {
	n := len(sql)
	if quote+1 >= n {
		return 0, refuse("a q'…' text is never closed.")
	}
	delim := sql[quote+1]
	if delim <= ' ' || delim >= 0x7f || delim == '\'' {
		return 0, refuse("this q'…' text uses an unusual delimiter; use q'[…]'.")
	}
	closer := delim
	switch delim {
	case '[':
		closer = ']'
	case '{':
		closer = '}'
	case '<':
		closer = '>'
	case '(':
		closer = ')'
	}
	for i := quote + 2; i+1 < n; i++ {
		if sql[i] == closer && sql[i+1] == '\'' {
			return i + 2, nil
		}
	}
	return 0, refuse("a q'…' text is never closed.")
}

// lineCommentEnd acha o fim de um comentário de linha. Só "\n" encerra com certeza em todos os servidores: um "\r"
// sozinho (ou um separador de linha Unicode) encerra em alguns e não em outros, e por isso é recusado.
func lineCommentEnd(sql string, i int) (int, error) {
	n := len(sql)
	for i < n {
		c := sql[i]
		switch {
		case c == '\n':
			return i, nil
		case c == '\r':
			if i+1 == n || sql[i+1] == '\n' {
				return i, nil
			}
			return 0, refuse("a comment has an old-style line ending; retype the line break after the comment.")
		case c >= 0x80:
			r, size := utf8.DecodeRuneInString(sql[i:])
			if r == 0x85 || r == 0x2028 || r == 0x2029 {
				return 0, refuse("a comment has an unusual line break; retype the line break after the comment.")
			}
			i += size
		default:
			i++
		}
	}
	return n, nil
}

// blockCommentEnd acha o fim de um /* … */ que começa em sql[start].
func blockCommentEnd(engine, sql string, start int) (int, error) {
	n := len(sql)
	body := start + 2
	if engine == "mysql" {
		// O servidor EXECUTA o conteúdo de /*! … */ (e o MariaDB o de /*M! … */): não é comentário.
		if body < n && sql[body] == '!' || (body+1 < n && (sql[body] == 'M' || sql[body] == 'm') && sql[body+1] == '!') {
			return 0, refuse("MySQL and MariaDB run the text inside /*! … */, so that kind of comment is not allowed.")
		}
	}
	if body < n && sql[body] == '/' {
		return 0, refuse("the comment that starts with /*/ is ambiguous; write /* … */.")
	}
	nested := engine == "sqlserver" // só o SQL Server aninha comentários de bloco
	depth := 1
	i := body
	for i < n {
		switch {
		case sql[i] == '*' && i+1 < n && sql[i+1] == '/':
			depth--
			i += 2
			if depth == 0 {
				if engine == "mysql" && body < n && sql[body] == '+' {
					if err := checkMySQLHints(sql[body+1 : i-2]); err != nil {
						return 0, err
					}
				}
				return i, nil
			}
			if i < n && sql[i] == '*' { // "*/*": fecha e abre de novo, ou só fecha?
				return 0, refuse("a nested comment is ambiguous here; simplify the comment.")
			}
		case nested && sql[i] == '/' && i+1 < n && sql[i+1] == '*':
			if i+2 < n && sql[i+2] == '/' { // "/*/"
				return 0, refuse("a nested comment is ambiguous here; simplify the comment.")
			}
			depth++
			i += 2
		default:
			i++
		}
	}
	return 0, refuse("a comment (/*) is never closed.")
}

// checkMySQLHints olha as palavras de uma dica /*+ … */: o comentário termina onde o servidor termina, mas o conteúdo
// é lido por ele.
func checkMySQLHints(body string) error {
	for _, w := range strings.FieldsFunc(strings.ToUpper(body), func(r rune) bool {
		return !(r == '_' || r == '$' || (r >= '0' && r <= '9') || (r >= 'A' && r <= 'Z'))
	}) {
		if mysqlHintDeny[w] {
			return refuse("the " + w + " hint is not allowed.")
		}
	}
	return nil
}

// wordForms devolve as formas em que o servidor poderia ler uma palavra solta, além dela mesma:
//   - os pedaços ASCII em volta de letras não ASCII (um servidor em charset de um byte pode ler a letra como espaço);
//   - depois de um número, o que sobra ("1INTO" é 1 seguido de INTO no SQL Server e no Oracle; "1EXEC" pode ser 1 e EXEC):
//     o número pode acabar em qualquer ponto do trecho inicial feito de dígitos, letras hexadecimais e X.
//
// Um número inteiro ou um literal hexadecimal completo (0xDBCC) é só ele mesmo.
func wordForms(w string) []string {
	forms := []string{w}
	parts := []string{w}
	if strings.IndexFunc(w, func(r rune) bool { return r >= 0x80 }) >= 0 {
		parts = strings.FieldsFunc(w, func(r rune) bool { return r >= 0x80 })
		forms = append(forms, parts...)
	}
	for _, p := range parts {
		p = strings.TrimLeft(p, "$") // "$1EXEC": no SQL Server "$1" é um valor em dinheiro
		if p == "" || !isDigit(p[0]) || isPlainNumber(p) {
			continue
		}
		run := 0 // tamanho do trecho inicial que pode ser número
		for run < len(p) && (isDigit(p[run]) || p[run] >= 'A' && p[run] <= 'F' || p[run] == 'X') {
			run++
		}
		if run < len(p) {
			forms = append(forms, p[run:])
		}
		for k := 1; k < run && k <= maxNumberPrefix; k++ {
			forms = append(forms, p[k:])
		}
	}
	return forms
}

func isDigit(c byte) bool { return c >= '0' && c <= '9' }

// isPlainNumber: só dígitos, ou 0x seguido só de dígitos hexadecimais (a palavra já está em maiúsculas).
func isPlainNumber(w string) bool {
	hex := len(w) > 2 && w[0] == '0' && w[1] == 'X'
	for i := 0; i < len(w); i++ {
		switch {
		case isDigit(w[i]):
		case hex && (i == 1 || w[i] >= 'A' && w[i] <= 'F'):
		default:
			return false
		}
	}
	return true
}

// maxNumberPrefix limita quantos pontos de corte são testados dentro de um prefixo numérico muito longo (o corte no fim
// do prefixo, o que um lexer guloso faz, é sempre testado).
const maxNumberPrefix = 256

// Comandos que leem. O MySQL também descreve e explica; o SQL Server também roda a família sp_help.
var readStart = map[string]map[string]bool{
	"mysql":     {"SELECT": true, "WITH": true, "SHOW": true, "DESCRIBE": true, "DESC": true, "EXPLAIN": true, "TABLE": true, "VALUES": true},
	"oracle":    {"SELECT": true, "WITH": true},
	"sqlserver": {"SELECT": true, "WITH": true, "EXEC": true, "EXECUTE": true},
}

// rules é o que um dialeto recusa dentro de um comando que começa como leitura.
type rules struct {
	words    map[string]bool // palavras-chave soltas, em qualquer lugar (entre aspas viram nome e não contam)
	calls    map[string]bool // funções: o nome, solto ou entre aspas, seguido de "(" (uma coluna "benchmark" não é chamada)
	prefixes []string        // funções cujo nome começa assim
	seqs     [][]string      // palavras soltas em sequência
	suffix   string          // fim da mensagem
}

func set(words ...string) map[string]bool {
	m := make(map[string]bool, len(words))
	for _, w := range words {
		m[w] = true
	}
	return m
}

// MySQL/MariaDB. Os dados das tabelas ficam protegidos pela transação somente-leitura; o guard cobre o que ela não cobre:
// arquivos do servidor (INTO OUTFILE/DUMPFILE, LOAD_FILE), travas (FOR UPDATE/SHARE, GET_LOCK), sequências do MariaDB e
// funções de plugins que mudam o servidor (replicação, keyring, auditoria, firewall, Spider, UDFs de shell).
var mysqlRules = rules{
	// NEXTVAL fica aqui, sem exigir parêntese: no MariaDB em modo Oracle escreve-se seq.NEXTVAL.
	words: set("INTO", "OUTFILE", "DUMPFILE", "UPDATE", "DELETE", "NEXTVAL"),
	calls: set("LOAD_FILE", "GET_LOCK", "RELEASE_LOCK", "RELEASE_ALL_LOCKS", "BENCHMARK", "MASTER_POS_WAIT", "SOURCE_POS_WAIT",
		"WAIT_FOR_EXECUTED_GTID_SET", "WAIT_UNTIL_SQL_THREAD_AFTER_GTIDS", "MASTER_GTID_WAIT", "SETVAL",
		"SYS_EXEC", "SYS_EVAL", "SYS_GET", "SYS_SET", "AUDIT_API_MESSAGE_EMIT_UDF", "SERVICE_RELEASE_LOCKS"),
	prefixes: []string{"GROUP_REPLICATION_", "ASYNCHRONOUS_CONNECTION_FAILOVER_", "KEYRING_KEY_", "AUDIT_LOG_", "VERSION_TOKENS_",
		"SERVICE_GET_", "SET_FIREWALL_", "MYSQL_FIREWALL_", "FIREWALL_GROUP_", "GEN_DICTIONARY_", "MASKING_DICTIONARY_", "SPIDER_", "WSREP_SYNC_"},
	seqs:   [][]string{{"FOR", "SHARE"}, {"LOCK", "IN"}, {"NEXT", "VALUE", "FOR"}},
	suffix: ".",
}

// SQL Server. Não existe transação somente-leitura e os comandos se empilham sem ponto e vírgula ("SELECT 1 DELETE t"),
// então qualquer palavra que escreve, muda o esquema, roda código, controla o fluxo ou abre arquivo/rede, em qualquer
// lugar do comando, recusa (isso também barra `WITH x AS (…) DELETE …` e `SELECT … INTO`). A sessão que sempre desfaz
// (ops.go) é a rede de baixo. Quase todas são palavras reservadas do T-SQL (uma coluna com esse nome já exige colchetes);
// as que não são reservadas e podem ser nome de coluna (signature, conversation, rename) entram como sequência.
var sqlServerRules = rules{
	words: set("INSERT", "UPDATE", "DELETE", "MERGE", "DROP", "ALTER", "CREATE", "TRUNCATE", "GRANT", "REVOKE", "DENY", "EXEC", "EXECUTE",
		"INTO", "BACKUP", "RESTORE", "SHUTDOWN", "KILL", "OPENROWSET", "OPENQUERY", "OPENDATASOURCE", "BULK", "DBCC", "RECONFIGURE",
		"WRITETEXT", "UPDATETEXT", "READTEXT", "DECLARE", "SET", "USE", "BEGIN", "COMMIT", "ROLLBACK", "SAVE", "WAITFOR",
		"IF", "WHILE", "GOTO", "RETURN", "BREAK", "CONTINUE", "PRINT", "RAISERROR", "CHECKPOINT", "REVERT", "SETUSER",
		"OPEN", "CLOSE", "DEALLOCATE", "LOAD", "DUMP", "TRIGGER", "RECEIVE",
		// Dicas de trava que seguram a tabela dos outros até a transação ser desfeita.
		"XLOCK", "UPDLOCK", "TABLOCK", "TABLOCKX", "HOLDLOCK", "SERIALIZABLE", "REPEATABLEREAD"),
	// Funções que leem arquivos do servidor.
	calls: set("FN_TRACE_GETTABLE", "FN_GET_AUDIT_FILE", "FN_XE_FILE_TARGET_READ_FILE", "FN_DUMP_DBLOG", "FN_DBLOG",
		"DM_OS_ENUMERATE_FILESYSTEM", "DM_OS_FILE_EXISTS"),
	seqs: [][]string{{"NEXT", "VALUE", "FOR"}, {"ADD", "SIGNATURE"}, {"ADD", "COUNTER"}, {"RENAME", "OBJECT"}, {"RENAME", "DATABASE"},
		{"END", "CONVERSATION"}, {"MOVE", "CONVERSATION"}, {"GET", "CONVERSATION"}, {"SEND", "ON", "CONVERSATION"}},
	suffix: " on SQL Server (it cannot be made read-only).",
}

// A família sp_help, a única forma de EXEC aceita.
var sqlServerReadProcs = set("SP_HELP", "SP_HELPINDEX", "SP_HELPCONSTRAINT", "SP_HELPTEXT", "SP_COLUMNS", "SP_TABLES",
	"SP_FKEYS", "SP_PKEYS", "SP_STORED_PROCEDURES", "SP_SPACEUSED", "SP_DATABASES", "SP_HELPDB")

// Oracle. `SET TRANSACTION READ ONLY` não segura transação autônoma: uma função que roda PL/SQL dinâmico escreve e
// confirma por fora. Por isso o guard não confia em lista de pacotes perigosos: recusa TODA chamada qualificada
// (pacote.função, esquema.função, objeto.método) fora de uma lista curta de pacotes puros, e todo nome DBMS_/UTL_ fora dela.
var oracleRules = rules{
	// As dez primeiras são palavras reservadas (nunca são nome de coluna sem aspas).
	words: set("UPDATE", "DELETE", "INSERT", "INTO", "LOCK", "ALTER", "CREATE", "DROP", "GRANT", "REVOKE",
		"NEXTVAL", "PRAGMA", "AUTONOMOUS_TRANSACTION"),
	// Tipos e funções que abrem arquivo ou rede, ou rodam comandos OLAP, a partir de um SELECT.
	calls: set("BFILENAME", "HTTPURITYPE", "DBURITYPE", "XDBURITYPE", "FTPURITYPE", "URITYPE", "SYS_DBURIGEN",
		"ORDIMAGE", "ORDAUDIO", "ORDVIDEO", "ORDDOC", "ORDSOURCE", "ORDDICOM",
		"OLAP_TABLE", "OLAP_CONDITION", "OLAP_EXPRESSION", "OLAP_EXPRESSION_BOOL", "OLAP_EXPRESSION_DATE", "OLAP_EXPRESSION_TEXT"),
	suffix: ".",
}

// Prefixos de pacotes que vêm com o Oracle e não entram, salvo os de oraclePackages.
var oracleDenyPrefixes = []string{"DBMS_", "UTL_", "OWA_", "APEX_", "WWV_", "CTX_", "KUPP$", "KUPW$", "KUPV$", "KUPM$", "KUPF$"}

// Nomes de pacote/tipo sem prefixo comum que também não entram.
var oracleDenyNames = set("OWA", "HTP", "HTF", "URIFACTORY")

// Pacotes puros e as funções aceitas de cada um (nil = todas).
var oraclePackages = map[string]map[string]bool{
	"DBMS_LOB":      set("SUBSTR", "INSTR", "GETLENGTH", "COMPARE"),
	"DBMS_RANDOM":   set("VALUE", "STRING", "NORMAL", "RANDOM"),
	"DBMS_ROWID":    nil,
	"DBMS_METADATA": set("GET_DDL", "GET_DEPENDENT_DDL", "GET_GRANTED_DDL", "GET_XML", "GET_SXML"),
	"DBMS_CRYPTO":   set("HASH", "MAC"),
	"UTL_RAW":       nil,
	"UTL_ENCODE":    nil,
	"UTL_MATCH":     nil,
	"UTL_I18N":      nil,
	"SDO_UTIL":      set("TO_WKTGEOMETRY", "TO_WKBGEOMETRY", "TO_GEOJSON", "TO_GMLGEOMETRY", "TO_GML311GEOMETRY", "TO_KMLGEOMETRY", "GETVERTICES", "GETNUMVERTICES", "GETNUMELEM"),
	"SDO_GEOM":      set("SDO_AREA", "SDO_LENGTH", "SDO_DISTANCE", "SDO_CENTROID", "SDO_MBR", "VALIDATE_GEOMETRY_WITH_CONTEXT"),
}

// Métodos de XMLType aceitos depois de um ponto (coluna.getClobVal()).
var oracleMethods = set("GETCLOBVAL", "GETSTRINGVAL", "GETNUMBERVAL", "GETBLOBVAL", "EXTRACT", "EXISTSNODE")

// Construtores de coleção de SYS usados em `TABLE(sys.odcivarchar2list('a','b'))`.
var oracleSysTypes = set("ODCIVARCHAR2LIST", "ODCINUMBERLIST", "ODCIDATELIST")

// CheckReadOnly devolve nil quando o texto é um único comando de leitura, ou um erro que diz o que não é aceito.
// Usa a leitura padrão de aspas do MySQL; quem tem a sessão aberta usa checkReadOnly com o modo lido do servidor.
func CheckReadOnly(engine, sql string) error { return checkReadOnly(engine, sql, lexMode{}) }

func checkReadOnly(engine, sql string, mode lexMode) error {
	allowed, ok := readStart[engine]
	if !ok {
		return invalid("unknown engine")
	}
	toks, err := lex(engine, sql, mode)
	if err != nil {
		return err
	}
	// Ponto e vírgula só no fim (e, no SQL Server, também antes: ";WITH x AS …" é costume).
	for len(toks) > 0 && toks[len(toks)-1].is(tkPunct, ";") {
		toks = toks[:len(toks)-1]
	}
	for engine == "sqlserver" && len(toks) > 0 && toks[0].is(tkPunct, ";") {
		toks = toks[1:]
	}
	if len(toks) == 0 {
		return invalid("Write a query first.")
	}
	for _, t := range toks {
		if t.is(tkPunct, ";") {
			return invalid("Run one statement at a time (remove the text after the semicolon).")
		}
	}
	k := 0
	for k < len(toks) && toks[k].is(tkPunct, "(") {
		k++
	}
	if k == len(toks) || toks[k].kind != tkWord {
		return refuse("start with SELECT or WITH.")
	}
	first := toks[k].text
	if !allowed[first] {
		return refuse(first + " is not allowed. Start with SELECT or WITH.")
	}
	switch engine {
	case "sqlserver":
		if first == "EXEC" || first == "EXECUTE" {
			return checkSQLServerExec(toks[k+1:])
		}
		// O driver manda como chamada de procedure um texto que "parece um nome" (letras e pontos, sem espaço):
		// "select.xp_cmdshell" não é um SELECT.
		if k+1 < len(toks) && toks[k+1].is(tkPunct, ".") {
			return refuse("a name cannot start with " + first + ".")
		}
		for i, t := range toks {
			if t.is(tkPunct, "{") && i+1 < len(toks) && toks[i+1].is(tkWord, "CALL") {
				return refuse("{call …} is not allowed" + sqlServerRules.suffix)
			}
		}
		return sqlServerRules.check(toks)
	case "mysql":
		if first == "EXPLAIN" || first == "DESCRIBE" || first == "DESC" {
			// EXPLAIN ANALYZE executa o comando explicado: só leituras (INSERT(…) e REPLACE(…) com parêntese são funções).
			for i, t := range toks {
				if (t.is(tkWord, "INSERT") || t.is(tkWord, "REPLACE")) && !(i+1 < len(toks) && toks[i+1].is(tkPunct, "(")) {
					return refuse(first + " is limited to reads (" + t.text + " is not allowed).")
				}
			}
		}
		return mysqlRules.check(toks)
	default:
		if err := oracleRules.check(toks); err != nil {
			return err
		}
		return checkOracleCalls(toks)
	}
}

func (r *rules) check(toks []token) error {
	isCall := func(name string) bool {
		if r.calls[name] {
			return true
		}
		for _, p := range r.prefixes {
			if strings.HasPrefix(name, p) {
				return true
			}
		}
		return false
	}
	for i, t := range toks {
		called := i+1 < len(toks) && toks[i+1].is(tkPunct, "(")
		switch t.kind {
		case tkWord:
			for _, f := range wordForms(t.text) {
				if r.words[f] || (called && isCall(f)) {
					return refuse(f + " is not allowed" + r.suffix)
				}
			}
		case tkQuoted:
			if called && isCall(t.text) {
				return refuse(t.text + " is not allowed" + r.suffix)
			}
		}
	}
	for _, seq := range r.seqs {
		for i := 0; i+len(seq) <= len(toks); i++ {
			match := true
			for j, w := range seq {
				if !toks[i+j].is(tkWord, w) {
					match = false
					break
				}
			}
			if match {
				return refuse(strings.Join(seq, " ") + " is not allowed" + r.suffix)
			}
		}
	}
	return nil
}

// checkSQLServerExec confere o que vem depois de EXEC: só `[sys.]sp_help… [@nome =] valor, …`, em que cada valor é um
// texto, um número, um nome solto, NULL ou DEFAULT. Nada mais: `EXEC ('…')`, `EXEC @rc = …`, um segundo comando ou um
// rótulo (`EXEC ('…') sp_help:`) não cabem nessa forma.
func checkSQLServerExec(rest []token) error {
	limited := refuse("EXEC is limited to the sp_help family (sp_help, sp_columns, sp_tables…) with plain arguments.")
	if len(rest) >= 2 && (rest[0].is(tkWord, "SYS") || rest[0].is(tkQuoted, "SYS")) && rest[1].is(tkPunct, ".") {
		rest = rest[2:]
	}
	if len(rest) == 0 || !rest[0].isIdent() || !sqlServerReadProcs[rest[0].text] {
		return limited
	}
	proc, args := rest[0].text, rest[1:]
	if len(args) == 0 {
		return nil
	}
	i := 0
	count := 0
	for {
		// [@nome =]
		if i+1 < len(args) && args[i].kind == tkWord && strings.HasPrefix(args[i].text, "@") && args[i+1].is(tkPunct, "=") {
			if strings.HasPrefix(args[i].text, "@@") || args[i].text == "@UPDATEUSAGE" {
				return limited
			}
			i += 2
		}
		// valor
		if i < len(args) && args[i].is(tkPunct, "-") {
			i++
		}
		if i >= len(args) {
			return limited
		}
		switch v := args[i]; {
		case v.kind == tkString || v.kind == tkQuoted:
		case v.kind == tkWord && v.text == "N" && i+1 < len(args) && args[i+1].kind == tkString:
			i++
		case v.kind == tkWord && !strings.HasPrefix(v.text, "@"):
			for _, f := range wordForms(v.text) {
				if sqlServerRules.words[f] {
					return refuse(f + " is not allowed" + sqlServerRules.suffix)
				}
			}
		default:
			return limited
		}
		i++
		count++
		if i == len(args) {
			break
		}
		if !args[i].is(tkPunct, ",") {
			return limited
		}
		i++
	}
	// sp_spaceused com o segundo argumento (@updateusage) roda DBCC UPDATEUSAGE.
	if proc == "SP_SPACEUSED" && count > 1 {
		return limited
	}
	return nil
}

// checkOracleCalls aplica as regras de chamada do Oracle (ver oracleRules).
func checkOracleCalls(toks []token) error {
	for i, t := range toks {
		// WITH FUNCTION/PROCEDURE: PL/SQL embutido na consulta (12c+), com transação autônoma se quiser.
		if t.is(tkWord, "WITH") && i+1 < len(toks) && (toks[i+1].is(tkWord, "FUNCTION") || toks[i+1].is(tkWord, "PROCEDURE")) {
			return refuse("PL/SQL declared inside the query (WITH " + toks[i+1].text + ") is not allowed.")
		}
		// Tabela externa escrita na própria consulta (lê arquivo do servidor, grava log e pode rodar um pré-processador),
		// ou a troca do arquivo de uma tabela externa que existe.
		if t.is(tkWord, "EXTERNAL") && i+1 < len(toks) && (toks[i+1].is(tkPunct, "(") || toks[i+1].is(tkWord, "MODIFY")) {
			return refuse("an external table defined in the query (EXTERNAL) is not allowed.")
		}
		// Nomes DBMS_/UTL_/…: só os pacotes puros, e só como pacote.função da lista, com ou sem parênteses
		// (`ORDER BY dbms_random.value` é uso comum). Com parênteses a regra de chamada abaixo confere de novo.
		if t.kind == tkWord || t.kind == tkQuoted {
			forms := []string{t.text}
			if t.kind == tkWord {
				forms = wordForms(t.text)
			}
			for _, f := range forms {
				if oracleDenyNames[f] {
					return refuse(f + " is not allowed.")
				}
				if !hasAnyPrefix(f, oracleDenyPrefixes) {
					continue
				}
				funcs, pure := oraclePackages[f]
				member := i+2 < len(toks) && toks[i+1].is(tkPunct, ".") && toks[i+2].isIdent() && (funcs == nil || funcs[toks[i+2].text])
				if f != t.text || !pure || !member {
					return refuse(f + " is not allowed.")
				}
			}
		}
		// Chamada qualificada: `.` nome `(`. O `(+)` da junção externa antiga não é chamada.
		if !t.is(tkPunct, "(") || i < 2 || !toks[i-1].isIdent() || !toks[i-2].is(tkPunct, ".") {
			continue
		}
		if i+2 < len(toks) && toks[i+1].is(tkPunct, "+") && toks[i+2].is(tkPunct, ")") {
			continue
		}
		chain := []string{toks[i-1].text}
		j := i - 2
		for j >= 1 && toks[j].is(tkPunct, ".") && toks[j-1].isIdent() {
			chain = append([]string{toks[j-1].text}, chain...)
			j -= 2
		}
		onExpression := j >= 0 && toks[j].is(tkPunct, ".") // `expressão).método(`
		if !oracleCallAllowed(chain, onExpression) {
			return refuse("calling " + strings.Join(chain, ".") + "() is not allowed on Oracle: a package, schema or object function can write outside the read-only transaction. " +
				"Built-in SQL functions and a few pure packages (DBMS_LOB.SUBSTR, DBMS_METADATA.GET_DDL, UTL_RAW…) are fine.")
		}
	}
	return nil
}

// oracleMetadataQuery: o DBMS_METADATA (GET_DDL e parentes) confirma uma transação por dentro, e a sessão do helper não
// deixa PL/SQL confirmar (sessionSetup). Para ele funcionar o helper religa o COMMIT, e só o faz quando a consulta
// inteira é `SELECT DBMS_METADATA.função('texto', …) [apelido] [, …] FROM DUAL`: sem nenhuma outra função que pudesse
// aproveitar a brecha. uses diz se a consulta cita o pacote; alone, se ela tem exatamente essa forma.
func oracleMetadataQuery(sql string) (uses, alone bool) {
	toks, err := lex("oracle", sql, lexMode{})
	if err != nil {
		return false, false
	}
	for _, t := range toks {
		if t.isIdent() && t.text == "DBMS_METADATA" {
			uses = true
		}
	}
	if !uses || len(toks) == 0 || !toks[0].is(tkWord, "SELECT") {
		return uses, false
	}
	at := func(i int) token {
		if i < len(toks) {
			return toks[i]
		}
		return token{}
	}
	i := 1
	for {
		if at(i).is(tkWord, "SYS") && at(i+1).is(tkPunct, ".") {
			i += 2
		}
		if !at(i).is(tkWord, "DBMS_METADATA") || !at(i+1).is(tkPunct, ".") || at(i+2).kind != tkWord || !oraclePackages["DBMS_METADATA"][at(i+2).text] || !at(i+3).is(tkPunct, "(") {
			return true, false
		}
		for i += 4; !at(i).is(tkPunct, ")"); i++ {
			if at(i).kind != tkString && !at(i).is(tkPunct, ",") {
				return true, false
			}
		}
		i++
		if at(i).is(tkWord, "AS") {
			i++
		}
		if (at(i).kind == tkWord && !at(i).is(tkWord, "FROM")) || at(i).kind == tkQuoted {
			i++ // apelido da coluna
		}
		if at(i).is(tkPunct, ",") {
			i++
			continue
		}
		return true, at(i).is(tkWord, "FROM") && at(i+1).is(tkWord, "DUAL") && i+2 == len(toks)
	}
}

func oracleCallAllowed(chain []string, onExpression bool) bool {
	last := chain[len(chain)-1]
	if oracleMethods[last] {
		return true
	}
	if onExpression {
		return false
	}
	if len(chain) == 2 && chain[0] == "SYS" && oracleSysTypes[last] {
		return true
	}
	if len(chain) == 3 && chain[0] == "SYS" {
		chain = chain[1:]
	}
	if len(chain) != 2 {
		return false
	}
	funcs, ok := oraclePackages[chain[0]]
	return ok && (funcs == nil || funcs[last])
}

func hasAnyPrefix(s string, prefixes []string) bool {
	for _, p := range prefixes {
		if strings.HasPrefix(s, p) {
			return true
		}
	}
	return false
}
