package main

import (
	"context"
	"database/sql"
	"encoding/hex"
	"fmt"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	mssql "github.com/microsoft/go-mssqldb"
	"github.com/sijms/go-ora/v2/converters"
)

// Tables this size or larger answer rowCount with the engine's estimate; smaller ones are counted exactly.
const countExactBelow = 100_000

// countBudget é o tempo máximo da contagem: abrir uma tabela não espera mais que isso pelo total, e uma contagem que
// não termina vira "desconhecido" em vez de derrubar a abertura. (Variável só para os testes encurtarem.)
var countBudget = 4 * time.Second

// rowidOrderBelow: no Oracle, uma tabela sem chave única é paginada por ROWID só até este tamanho estimado (acima
// disso ordenar a tabela inteira a cada página deixa de ser barato).
const rowidOrderBelow = 1_000_000

// maxCell caps one cell's text so a huge blob or document cannot fill the app's memory.
const maxCell = 20_000

// session is one open connection inside a read-only transaction. Close always rolls back.
type session struct {
	d    dialect
	conn *sql.Conn
	tx   *sql.Tx
	db   *sql.DB

	// O que lexMode leu do servidor, guardado para não perguntar duas vezes.
	modeRead bool
	mode     lexMode
	modeErr  error
}

func openSession(ctx context.Context, d dialect, t *target) (*session, error) {
	db, err := t.open()
	if err != nil {
		return nil, err
	}
	conn, err := db.Conn(ctx)
	if err != nil {
		db.Close()
		return nil, err
	}
	s := &session{d: d, conn: conn, db: db}
	// Limites e travas da própria sessão, antes da transação. Cada um é tentado e, se o servidor não o conhece, ignorado:
	// a barreira obrigatória é a transação abaixo (MySQL, Oracle) e o guard.
	for _, stmt := range d.sessionSetup() {
		_, _ = conn.ExecContext(ctx, stmt)
	}
	opts := &sql.TxOptions{}
	if d == mysqlDialect {
		opts.ReadOnly = true // START TRANSACTION READ ONLY
	}
	tx, err := conn.BeginTx(ctx, opts)
	if err != nil {
		s.close()
		return nil, err
	}
	s.tx = tx
	if d == mysqlDialect {
		// Já na abertura, para toda operação: um servidor que ignora o charset pedido na conexão devolveria nomes e
		// células em latin1 (visto ao vivo num MariaDB com skip-character-set-client-handshake: "São" chegava como
		// 0x53e36f). Se a leitura falhar, só a operação "query" recusa; o resto segue.
		_, _ = s.lexMode(ctx)
	}
	if d == oracleDialect {
		// Must be the first statement of the transaction.
		if _, err := tx.ExecContext(ctx, "SET TRANSACTION READ ONLY"); err != nil {
			s.close()
			return nil, err
		}
	}
	return s, nil
}

// sessionSetup são os comandos de sessão de cada servidor.
func (d dialect) sessionSetup() []string {
	switch d {
	case mysqlDialect:
		return []string{
			// Teto do servidor para SELECTs (MySQL em ms, MariaDB em segundos; cada um conhece o seu).
			"SET SESSION max_execution_time = 20000",
			"SET SESSION max_statement_time = 20",
			// A sessão inteira somente-leitura, não só a transação aberta a seguir: se ela terminasse por qualquer motivo,
			// o que viesse depois continuaria sem poder escrever.
			"SET SESSION TRANSACTION READ ONLY",
		}
	case sqlServerDialect:
		return []string{
			// O SQL Server não tem teto de tempo por comando do lado do servidor; o que ele oferece é o tempo de espera por
			// trava (uma leitura presa atrás de uma escrita desiste em 10 s) e a prioridade baixa em deadlock (quem perde é
			// a leitura do Racky, não a escrita de alguém). O resto é o prazo do helper: ao estourar, o driver manda um
			// "attention" e o servidor cancela o comando.
			"SET LOCK_TIMEOUT 10000",
			"SET DEADLOCK_PRIORITY LOW",
			// Sem transação somente-leitura, a rede de baixo é nunca confirmar. Com transações implícitas, se o servidor
			// desfizer a transação no meio de um lote (erro grave), o que vier depois abre outra transação em vez de
			// confirmar sozinho, e ela também morre sem COMMIT quando a sessão fecha.
			"SET IMPLICIT_TRANSACTIONS ON",
		}
	}
	// Oracle: não há teto de tempo por sessão sem privilégio de DBA (Resource Manager, profile). Vale o prazo do helper:
	// ao estourar, o driver manda um "break" e o servidor interrompe o comando (ORA-01013).
	return []string{
		// A transação somente-leitura não segura uma transação autônoma: uma função com PRAGMA AUTONOMOUS_TRANSACTION,
		// chamada num SELECT ou por dentro de uma view, grava e confirma (visto ao vivo no Oracle 23). Com isto o COMMIT
		// dentro de PL/SQL falha nesta sessão (ORA-00034), e a transação autônoma morre sem gravar; o DDL dentro dela
		// também, porque o COMMIT implícito dele cai na mesma regra. Não exige privilégio além de CREATE SESSION.
		"ALTER SESSION DISABLE COMMIT IN PROCEDURE",
	}
}

// lexMode lê do servidor o que muda a leitura de aspas (MySQL/MariaDB) e garante que ele lê a consulta em UTF-8, como o
// guard. Sem essa resposta a consulta não roda: o guard não pode adivinhar como o servidor vai ler.
func (s *session) lexMode(ctx context.Context) (lexMode, error) {
	if s.d != mysqlDialect {
		return lexMode{}, nil
	}
	if !s.modeRead {
		s.mode, s.modeErr = s.readLexMode(ctx)
		s.modeRead = true
	}
	return s.mode, s.modeErr
}

func (s *session) readLexMode(ctx context.Context) (lexMode, error) {
	read := func() (mode, charset string, err error) {
		var m, c sql.NullString
		err = s.tx.QueryRowContext(ctx, "SELECT @@SESSION.sql_mode, @@SESSION.character_set_client").Scan(&m, &c)
		return m.String, c.String, err
	}
	mode, charset, err := read()
	if err != nil {
		return lexMode{}, err
	}
	if !isUTF8Name(charset) {
		// Um servidor que ignora o charset pedido na conexão (skip-character-set-client-handshake): pede de novo.
		_, _ = s.tx.ExecContext(ctx, "SET NAMES utf8mb4")
		if mode, charset, err = read(); err != nil {
			return lexMode{}, err
		}
		if !isUTF8Name(charset) {
			return lexMode{}, invalid("This server reads queries as " + charset + ", not UTF-8, so Racky cannot check them safely. Browsing tables still works.")
		}
	}
	return parseMySQLMode(mode), nil
}

// checkOracleText: o go-ora converte o texto da consulta para o charset do banco antes de mandar, e nessa conversão
// (converters/string_conversion.go) muitos caracteres Unicode viram ASCII: ’ vira ' em 39 charsets, espaços largos
// viram espaço, À vira A, e o que não existe no charset vira um byte solto. O guard leu o texto antes da troca, então
// `'x’ || f() || ’y'` seria um literal para ele e código para o servidor. Texto só ASCII não muda; com qualquer outro
// caractere o helper pergunta o charset do banco e só deixa passar o que chega lá igual.
func (s *session) checkOracleText(ctx context.Context, text string) error {
	if isASCII(text) {
		return nil
	}
	var name, id sql.NullString
	err := s.tx.QueryRowContext(ctx, "SELECT value, NLS_CHARSET_ID(value) FROM nls_database_parameters WHERE parameter = 'NLS_CHARACTERSET'").Scan(&name, &id)
	charset, convErr := strconv.Atoi(strings.TrimSpace(id.String))
	if err != nil || convErr != nil {
		return refuse("the database's character set could not be read, so the query can only use plain ASCII characters (no accents or typographic quotes).")
	}
	return oracleTextSafe(charset, name.String, text)
}

// Charsets Unicode do Oracle, para os quais o go-ora manda o texto como está.
const (
	oracleUTF8     = 871 // UTF8: até 3 bytes por caractere, sem os planos suplementares
	oracleAL32UTF8 = 873
)

// oracleTextSafe diz se cada caractere não ASCII do texto chega ao banco como ele mesmo.
func oracleTextSafe(charset int, name, text string) error {
	if charset == oracleAL32UTF8 {
		return nil
	}
	var conv converters.IStringConverter
	if charset != oracleUTF8 {
		// Charsets de vários bytes que não são Unicode (SJIS, GBK, Big5…): um byte solto ali engole o caractere seguinte,
		// e não há como conferir daqui o que o servidor vai ler. Só ASCII.
		if converters.MaxBytePerChar(charset) == 1 {
			conv = converters.NewStringConverter(charset)
		}
		if conv == nil {
			return refuse("this database stores text as " + name + ", which Racky cannot check safely; use plain ASCII characters in the query (no accents or typographic quotes).")
		}
	}
	for _, r := range text {
		if r >= 0x80 && !oracleRuneArrives(conv, r) {
			return refuse(fmt.Sprintf("this database stores text as %s, and the character %q would be changed on the way there; replace it with a plain ASCII character.", name, r))
		}
	}
	return nil
}

// oracleRuneArrives: o caractere vira um único byte que o charset lê de volta como o mesmo caractere (conv nil: o
// banco é UTF8 e o texto vai como está, menos os planos suplementares, que o UTF8 do Oracle não guarda assim).
func oracleRuneArrives(conv converters.IStringConverter, r rune) bool {
	if r > 0xFFFF {
		return false
	}
	if conv == nil {
		return true
	}
	sent := conv.Encode(string(r))
	return len(sent) == 1 && conv.Decode(sent) == string(r)
}

func isASCII(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] >= 0x80 {
			return false
		}
	}
	return true
}

func (s *session) close() {
	if s.tx != nil {
		_ = s.tx.Rollback()
	}
	if s.conn != nil {
		_ = s.conn.Close()
	}
	if s.db != nil {
		_ = s.db.Close()
	}
}

// Execute runs one request against an open session.
func Execute(ctx context.Context, s *session, req *Request) Response {
	d := s.d
	switch req.Op {
	case "check":
		rows, err := s.tx.QueryContext(ctx, d.pingSQL())
		if err != nil {
			return fail(err)
		}
		rows.Close()
		return Response{OK: true}
	case "catalog":
		schemas, err := d.catalog(ctx, s.tx)
		if err != nil {
			return fail(err)
		}
		return Response{OK: true, Schemas: schemas}
	case "columns":
		cols, err := d.columns(ctx, s.tx, req.Schema, req.Table)
		if err != nil {
			return fail(err)
		}
		if cols == nil {
			cols = []Column{}
		}
		return Response{OK: true, Columns: cols}
	case "rowCount":
		return Response{OK: true, RowCount: s.rowCount(ctx, req.Schema, req.Table)}
	case "rows":
		p := s.planPage(ctx, req)
		res, err := collect(ctx, s.tx, d.pageSQL(p), req.Limit)
		if err != nil && p.chosen && ctx.Err() == nil {
			// A ordem que o helper escolheu não serviu para este objeto: lê sem ordem, como antes, e avisa.
			p.order, p.rowid, p.chosen = nil, false, false
			res, err = collect(ctx, s.tx, d.pageSQL(p), req.Limit)
		}
		if err != nil {
			return fail(err)
		}
		res.OrderedBy, res.UnstableOrder = p.orderedBy(), !p.stable()
		return Response{OK: true, Result: res}
	case "query":
		// O guard confere exatamente o texto que vai para o servidor (já sem o ponto e vírgula do fim).
		query := strings.TrimRight(strings.TrimSpace(req.SQL), "; \t\r\n")
		mode, err := s.lexMode(ctx)
		if err != nil {
			return fail(err)
		}
		if err := checkReadOnly(string(d), query, mode); err != nil {
			return fail(err)
		}
		if d == oracleDialect {
			if err := s.checkOracleText(ctx, query); err != nil {
				return fail(err)
			}
			if uses, alone := oracleMetadataQuery(query); uses && !alone {
				return fail(refuse("DBMS_METADATA only works alone in a query, with text arguments: SELECT DBMS_METADATA.GET_DDL('TABLE', 'NAME', 'OWNER') FROM DUAL."))
			} else if alone {
				// Só para esta consulta (a sessão acaba com ela): ver oracleMetadataQuery.
				_, _ = s.tx.ExecContext(ctx, "ALTER SESSION ENABLE COMMIT IN PROCEDURE")
			}
		}
		if d == sqlServerDialect {
			// O go-mssqldb manda como chamada de procedure (RPC) um texto sem espaços que "parece um nome" (isProc, em
			// mssql.go). Com um espaço na frente o texto é sempre um lote SQL.
			query = " " + query
		}
		res, err := collect(ctx, s.tx, query, req.Limit)
		if err != nil {
			return fail(err)
		}
		return Response{OK: true, Result: res}
	}
	return fail(invalid("unknown op"))
}

// rowCount responde sempre: o total exato, a estimativa do servidor, um piso ou "desconhecido". Nunca falha, porque o
// app abre a tabela pedindo colunas, total e linhas, e um total lento não pode impedir as linhas de aparecer.
//   - tabela com estimativa grande: a estimativa;
//   - o resto: uma contagem com teto de linhas (countExactBelow) e de tempo (countBudget). Uma view nunca recebe um
//     COUNT(*) sem teto, e o número dela nunca é dado como exato (o que ela devolve depende da consulta por trás).
func (s *session) rowCount(ctx context.Context, schema, table string) *RowCount {
	d := s.d
	info := d.tableInfo(ctx, s.tx, schema, table)
	if info.kind == "table" && info.estimate != nil && *info.estimate >= countExactBelow {
		return &RowCount{Value: *info.estimate, Exact: false}
	}
	unknown := &RowCount{Unknown: true}
	if info.estimate != nil {
		unknown = &RowCount{Value: *info.estimate}
	}
	budget := countBudget
	if deadline, ok := ctx.Deadline(); ok {
		if half := time.Until(deadline) / 2; half < budget {
			budget = half
		}
	}
	if budget <= 0 {
		return unknown
	}
	if d == mysqlDialect {
		// O servidor mesmo interrompe a contagem (e a conexão continua boa); o contexto abaixo é a rede de baixo.
		_, _ = s.tx.ExecContext(ctx, fmt.Sprintf("SET SESSION max_execution_time = %d", budget.Milliseconds()))
		_, _ = s.tx.ExecContext(ctx, fmt.Sprintf("SET SESSION max_statement_time = %.3f", budget.Seconds()))
	}
	countCtx, cancel := context.WithTimeout(ctx, budget+500*time.Millisecond)
	defer cancel()
	var cell any
	if err := s.tx.QueryRowContext(countCtx, d.cappedCountSQL(schema, table, countExactBelow+1)).Scan(&cell); err != nil {
		return unknown
	}
	n := toNullInt(cell)
	switch {
	case !n.Valid:
		return unknown
	case n.Int64 > countExactBelow:
		return &RowCount{Value: countExactBelow, AtLeast: true}
	}
	return &RowCount{Value: n.Int64, Exact: info.kind == "table"}
}

// planPage decide a ordem de uma página. A que vem no pedido (o app manda a chave primária) vale como está. Sem ela, o
// helper procura uma ordem estável barata: um índice único; no Oracle, o ROWID de uma tabela pequena. Sem nenhuma, a
// página sai sem ordem e a resposta diz isso (unstableOrder).
func (s *session) planPage(ctx context.Context, req *Request) page {
	p := page{schema: req.Schema, table: req.Table, limit: req.Limit, offset: req.Offset}
	for _, c := range req.OrderBy {
		if c != "" {
			p.order = append(p.order, c)
		}
	}
	if len(p.order) > 0 {
		return p
	}
	if key := s.d.uniqueKey(ctx, s.tx, req.Schema, req.Table); len(key) > 0 {
		p.order, p.chosen = key, true
		return p
	}
	if s.d == oracleDialect {
		if info := s.d.tableInfo(ctx, s.tx, req.Schema, req.Table); info.kind == "table" && info.estimate != nil && *info.estimate < rowidOrderBelow {
			p.rowid, p.chosen = true, true
		}
	}
	return p
}

// collect reads at most limit rows (one more only marks truncated; the rest is never read).
func collect(ctx context.Context, q querier, query string, limit int, args ...any) (*Result, error) {
	// Um contexto só desta consulta: ao parar no limite ele é cancelado ANTES de fechar as linhas. Sem isso o Close do
	// go-sql-driver lê o resto do resultado até o fim (rows.go: skipRows), e um `SELECT * FROM tabela_grande` segura o
	// pedido e baixa a tabela inteira. Cancelado, o driver do MySQL fecha a conexão, o do SQL Server manda "attention"
	// e o do Oracle só fecha o cursor (ele busca em lotes e nunca leu o resto).
	queryCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	rows, err := q.QueryContext(queryCtx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	cols, err := rows.Columns()
	if err != nil {
		return nil, err
	}
	types, _ := rows.ColumnTypes()
	res := &Result{Columns: cols, Rows: [][]string{}}
	for rows.Next() {
		if len(res.Rows) >= limit {
			res.Truncated = true
			cancel()
			// Depois do cancelamento rows.Err() é o próprio cancelamento, não um erro da leitura.
			return res, nil
		}
		vals := make([]any, len(cols))
		ptrs := make([]any, len(cols))
		for i := range vals {
			ptrs[i] = &vals[i]
		}
		if err := rows.Scan(ptrs...); err != nil {
			return nil, err
		}
		cells := make([]string, len(cols))
		for i, v := range vals {
			typeName := ""
			if i < len(types) {
				typeName = strings.ToUpper(types[i].DatabaseTypeName())
			}
			cells[i] = formatValue(v, typeName)
		}
		res.Rows = append(res.Rows, cells)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return res, nil
}

func formatValue(v any, typeName string) string {
	var s string
	switch x := v.(type) {
	case nil:
		return "NULL"
	case string:
		s = x
	case []byte:
		switch {
		case typeName == "UNIQUEIDENTIFIER" && len(x) == 16:
			var u mssql.UniqueIdentifier
			if u.Scan(x) == nil {
				s = strings.ToLower(u.String())
			} else {
				s = "0x" + hex.EncodeToString(x)
			}
		case isBinaryType(typeName) || !utf8.Valid(x):
			s = "0x" + hex.EncodeToString(x[:min(len(x), maxCell/2)])
		default:
			s = string(x)
		}
	case bool:
		s = strconv.FormatBool(x)
	case int64:
		s = strconv.FormatInt(x, 10)
	case float64:
		s = strconv.FormatFloat(x, 'g', -1, 64)
	case time.Time:
		s = formatTime(x, typeName)
	default:
		s = fmt.Sprint(x)
	}
	if len(s) > maxCell {
		s = strings.ToValidUTF8(s[:maxCell], "") + "…"
	}
	return s
}

func isBinaryType(t string) bool {
	return strings.Contains(t, "BINARY") || t == "BLOB" || t == "IMAGE" || t == "RAW" || strings.HasSuffix(t, "BLOB") && !strings.Contains(t, "TEXT")
}

func formatTime(t time.Time, typeName string) string {
	if typeName == "DATE" && t.Hour() == 0 && t.Minute() == 0 && t.Second() == 0 && t.Nanosecond() == 0 {
		return t.Format("2006-01-02")
	}
	out := t.Format("2006-01-02 15:04:05")
	if t.Nanosecond() > 0 {
		out += strings.TrimRight(t.Format(".000000000"), "0")
	}
	if typeName == "DATETIMEOFFSET" || typeName == "TIMESTAMPTZ" || strings.Contains(typeName, "TIME ZONE") {
		out += t.Format("-07:00")
	}
	return out
}
