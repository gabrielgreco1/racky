package main

import (
	"context"
	"database/sql/driver"
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/sijms/go-ora/v2/converters"
)

// on responde uma consulta pelo primeiro trecho que ela contém.
type on struct {
	part  string
	reply func(ctx context.Context) (*fakeResult, error)
}

func answers(rules ...on) func(ctx context.Context, query string) (*fakeResult, error) {
	return func(ctx context.Context, query string) (*fakeResult, error) {
		for _, r := range rules {
			if strings.Contains(query, r.part) {
				return r.reply(ctx)
			}
		}
		return &fakeResult{}, nil
	}
}

func gives(res *fakeResult) func(context.Context) (*fakeResult, error) {
	return func(context.Context) (*fakeResult, error) { return res, nil }
}

func failsWith(msg string) func(context.Context) (*fakeResult, error) {
	return func(context.Context) (*fakeResult, error) { return nil, errors.New(msg) }
}

// hangs: a consulta só volta quando o contexto dela acaba (uma contagem que não termina).
func hangs(ctx context.Context) (*fakeResult, error) {
	<-ctx.Done()
	return nil, ctx.Err()
}

func info(kind string, estimate driver.Value) *fakeResult {
	return &fakeResult{cols: []string{"kind", "rows"}, rows: [][]driver.Value{{kind, estimate}}}
}

var mysqlUTF8 = on{"@@SESSION.sql_mode", gives(&fakeResult{cols: []string{"m", "c"}, rows: [][]driver.Value{{"ONLY_FULL_GROUP_BY", "utf8mb4"}}})}

// MARK: Achado 2: leitura truncada não baixa o resto

func TestTruncatedReadIsCancelledBeforeClose(t *testing.T) {
	s, f := fakeSession(t, mysqlDialect, answers(mysqlUTF8, on{"FROM big_table", gives(manyRows(5000))}, on{"FROM small", gives(manyRows(3))}))

	resp := Execute(context.Background(), s, &Request{Op: "query", SQL: "SELECT * FROM big_table;", Limit: 100})
	if !resp.OK || resp.Result == nil || !resp.Result.Truncated || len(resp.Result.Rows) != 100 {
		t.Fatalf("truncated read: %+v", resp)
	}
	closed, ok := f.closeOf("FROM big_table")
	if !ok {
		t.Fatal("the result was never closed")
	}
	// O driver do MySQL baixa no Close tudo o que não foi lido, a não ser que a consulta já esteja cancelada.
	if !closed.cancelled {
		t.Fatalf("the query must be cancelled before its rows are closed (%d rows would be downloaded)", closed.unread)
	}
	if closed.unread != 5000-101 {
		t.Fatalf("read %d rows past the limit", 5000-101-closed.unread)
	}

	// Uma leitura que cabe no limite termina normalmente: nada cancelado, nada por ler.
	resp = Execute(context.Background(), s, &Request{Op: "query", SQL: "SELECT * FROM small", Limit: 100})
	if !resp.OK || resp.Result.Truncated || len(resp.Result.Rows) != 3 {
		t.Fatalf("complete read: %+v", resp)
	}
	if closed, _ := f.closeOf("FROM small"); closed.cancelled || closed.unread != 0 {
		t.Fatalf("complete read closed as %+v", closed)
	}
}

func TestCollectErrorsStillSurface(t *testing.T) {
	s, _ := fakeSession(t, sqlServerDialect, answers(on{"FROM nope", failsWith("Invalid object name 'nope'.")}))
	if _, err := collect(context.Background(), s.tx, "SELECT * FROM nope", 10); err == nil || !strings.Contains(err.Error(), "Invalid object name") {
		t.Fatalf("error: %v", err)
	}
}

// MARK: Achado 3: a contagem nunca derruba a abertura da tabela

func rowCountOf(t *testing.T, d dialect, rules ...on) (*RowCount, *fakeDB) {
	t.Helper()
	s, f := fakeSession(t, d, answers(rules...))
	resp := Execute(context.Background(), s, &Request{Op: "rowCount", Schema: "shop", Table: "orders"})
	if !resp.OK || resp.Error != nil || resp.RowCount == nil {
		t.Fatalf("rowCount must always answer: %+v", resp)
	}
	return resp.RowCount, f
}

func TestRowCount(t *testing.T) {
	old := countBudget
	countBudget = 60 * time.Millisecond
	defer func() { countBudget = old }()

	t.Run("big table answers with the estimate and counts nothing", func(t *testing.T) {
		got, f := rowCountOf(t, mysqlDialect, on{"information_schema.tables", gives(info("BASE TABLE", int64(5_000_000)))}, on{"COUNT(*)", failsWith("must not run")})
		if *got != (RowCount{Value: 5_000_000}) || f.sent("COUNT(*)") {
			t.Fatalf("%+v %v", got, f.seen())
		}
	})
	t.Run("small table is counted exactly, with a row cap and a server-side time limit", func(t *testing.T) {
		got, f := rowCountOf(t, mysqlDialect, on{"information_schema.tables", gives(info("BASE TABLE", int64(120)))}, on{"COUNT(*)", gives(oneCell(int64(250)))})
		if *got != (RowCount{Value: 250, Exact: true}) {
			t.Fatalf("%+v", got)
		}
		if !f.sent("SELECT COUNT(*) FROM (SELECT 1 FROM `shop`.`orders` LIMIT 100001)") || !f.sent("SET SESSION max_execution_time = 60") {
			t.Fatalf("queries: %v", f.seen())
		}
	})
	t.Run("a count that never ends comes back unknown, quickly", func(t *testing.T) {
		started := time.Now()
		got, _ := rowCountOf(t, mysqlDialect, on{"information_schema.tables", gives(info("BASE TABLE", nil))}, on{"COUNT(*)", hangs})
		if *got != (RowCount{Unknown: true}) {
			t.Fatalf("%+v", got)
		}
		if elapsed := time.Since(started); elapsed > 3*time.Second {
			t.Fatalf("waited %s for the count", elapsed)
		}
	})
	t.Run("a count that never ends falls back to the estimate when there is one", func(t *testing.T) {
		got, _ := rowCountOf(t, sqlServerDialect, on{"sys.objects", gives(info("U ", int64(900)))}, on{"COUNT(*)", hangs})
		if *got != (RowCount{Value: 900}) {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("a failed count is unknown, not an error", func(t *testing.T) {
		got, _ := rowCountOf(t, oracleDialect, on{"all_tables", failsWith("ORA-00942: table or view does not exist")}, on{"COUNT(*)", failsWith("ORA-01013: user requested cancel of current operation")})
		if *got != (RowCount{Unknown: true}) {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("a table past the cap answers at least the cap", func(t *testing.T) {
		got, _ := rowCountOf(t, oracleDialect, on{"all_tables", gives(info("TABLE", nil))}, on{"COUNT(*)", gives(oneCell("100001"))})
		if *got != (RowCount{Value: 100_000, AtLeast: true}) {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("a view never gets an uncapped count and is never exact", func(t *testing.T) {
		for d, catalog := range map[dialect]string{mysqlDialect: "information_schema.tables", sqlServerDialect: "sys.objects", oracleDialect: "all_views"} {
			kind := map[dialect]string{mysqlDialect: "VIEW", sqlServerDialect: "V ", oracleDialect: "VIEW"}[d]
			got, f := rowCountOf(t, d, on{catalog, gives(info(kind, nil))}, on{"COUNT(*)", gives(oneCell(int64(250)))})
			if *got != (RowCount{Value: 250, Exact: false}) {
				t.Fatalf("%s: %+v", d, got)
			}
			for _, q := range f.seen() {
				if strings.Contains(q, "COUNT(*)") && !strings.Contains(q, "100001") {
					t.Fatalf("%s: uncapped count %q", d, q)
				}
			}
		}
		got, _ := rowCountOf(t, mysqlDialect, on{"information_schema.tables", gives(info("VIEW", nil))}, on{"COUNT(*)", hangs})
		if *got != (RowCount{Unknown: true}) {
			t.Fatalf("slow view: %+v", got)
		}
	})
}

// O app de hoje decodifica rowCount como {value: Int64, exact: Bool}, os dois obrigatórios: "desconhecido" tem de trazer
// os dois, e os campos novos só aparecem quando verdadeiros.
func TestRowCountShapeStaysCompatible(t *testing.T) {
	for want, count := range map[string]RowCount{
		`{"ok":true,"rowCount":{"value":0,"exact":false,"unknown":true}}`:      {Unknown: true},
		`{"ok":true,"rowCount":{"value":100000,"exact":false,"atLeast":true}}`: {Value: 100_000, AtLeast: true},
		`{"ok":true,"rowCount":{"value":250,"exact":true}}`:                    {Value: 250, Exact: true},
		`{"ok":true,"rowCount":{"value":4200,"exact":false}}`:                  {Value: 4200},
	} {
		count := count
		got, err := json.Marshal(Response{OK: true, RowCount: &count})
		if err != nil || string(got) != want {
			t.Errorf("got %s want %s (%v)", got, want, err)
		}
	}
	got, _ := json.Marshal(Response{OK: true, Result: &Result{Columns: []string{"a"}, Rows: [][]string{}, Truncated: false}})
	if string(got) != `{"ok":true,"result":{"columns":["a"],"rows":[],"truncated":false}}` {
		t.Errorf("a plain result must not grow new fields: %s", got)
	}
}

// MARK: Achado 4: ordem das páginas e limites da sessão

func rowsOf(t *testing.T, d dialect, orderBy []string, rules ...on) (*Result, *fakeDB) {
	t.Helper()
	s, f := fakeSession(t, d, answers(rules...))
	resp := Execute(context.Background(), s, &Request{Op: "rows", Schema: "shop", Table: "orders", Limit: 2, Offset: 4, OrderBy: orderBy})
	if !resp.OK || resp.Result == nil {
		t.Fatalf("rows: %+v", resp)
	}
	return resp.Result, f
}

func indexColumns(rows ...[]driver.Value) *fakeResult {
	return &fakeResult{cols: []string{"index", "column", "usable"}, rows: rows}
}

func TestPageOrder(t *testing.T) {
	page := on{"SELECT * FROM", gives(manyRows(3))}

	t.Run("the order in the request is used as it is, without asking the catalog", func(t *testing.T) {
		got, f := rowsOf(t, mysqlDialect, []string{"id"}, page)
		if !f.sent("SELECT * FROM `shop`.`orders` ORDER BY `id` LIMIT 3 OFFSET 4") || f.sent("information_schema.statistics") {
			t.Fatalf("queries: %v", f.seen())
		}
		if !reflect.DeepEqual(got.OrderedBy, []string{"id"}) || got.UnstableOrder || !got.Truncated || len(got.Rows) != 2 {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("without a key in the request, a unique index orders the page", func(t *testing.T) {
		got, f := rowsOf(t, mysqlDialect, nil, page, on{"information_schema.statistics", gives(indexColumns(
			[]driver.Value{"uk_nullable", "code", int64(0)}, // aceita NULL: não serve
			[]driver.Value{"uk_pair", "tenant", int64(1)},
			[]driver.Value{"uk_pair", "number", []byte("1")},
			[]driver.Value{"uk_zzz", "other", int64(1)},
		))})
		if !f.sent("ORDER BY `tenant`, `number` LIMIT 3 OFFSET 4") {
			t.Fatalf("queries: %v", f.seen())
		}
		if !reflect.DeepEqual(got.OrderedBy, []string{"tenant", "number"}) || got.UnstableOrder {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("an index with one unusable column is skipped whole", func(t *testing.T) {
		got, _ := rowsOf(t, oracleDialect, nil, page, on{"all_indexes", gives(indexColumns(
			[]driver.Value{"UK_A", "A", "1"},
			[]driver.Value{"UK_A", "B", "0"},
		))}, on{"all_tables", gives(info("VIEW", nil))})
		if got.OrderedBy != nil || !got.UnstableOrder {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("no stable order: the page is read without one and the answer says so", func(t *testing.T) {
		got, f := rowsOf(t, mysqlDialect, nil, page)
		if !f.sent("SELECT * FROM `shop`.`orders` LIMIT 3 OFFSET 4") || got.OrderedBy != nil || !got.UnstableOrder {
			t.Fatalf("%+v %v", got, f.seen())
		}
		body, _ := json.Marshal(Response{OK: true, Result: got})
		if !strings.Contains(string(body), `"unstableOrder":true`) || strings.Contains(string(body), "orderedBy") {
			t.Fatalf("json: %s", body)
		}
		got, f = rowsOf(t, sqlServerDialect, nil, page)
		if !f.sent("FROM [shop].[orders] ORDER BY (SELECT NULL) OFFSET 4 ROWS FETCH NEXT 3 ROWS ONLY") || !got.UnstableOrder {
			t.Fatalf("%+v %v", got, f.seen())
		}
	})
	t.Run("SQL Server: unique index", func(t *testing.T) {
		got, f := rowsOf(t, sqlServerDialect, nil, page, on{"sys.indexes", gives(indexColumns([]driver.Value{"2", "email", int64(1)}))})
		if !f.sent("ORDER BY [email] OFFSET 4 ROWS FETCH NEXT 3 ROWS ONLY") || got.UnstableOrder {
			t.Fatalf("%+v %v", got, f.seen())
		}
	})
	t.Run("Oracle: a small table without a unique index is paged by ROWID", func(t *testing.T) {
		got, f := rowsOf(t, oracleDialect, nil, page, on{"all_tables", gives(info("TABLE", int64(5000)))})
		if !f.sent(`FROM "shop"."orders" ORDER BY ROWID OFFSET 4 ROWS FETCH NEXT 3 ROWS ONLY`) || !reflect.DeepEqual(got.OrderedBy, []string{"ROWID"}) || got.UnstableOrder {
			t.Fatalf("%+v %v", got, f.seen())
		}
	})
	t.Run("Oracle: a big or never-analyzed table, or a view, is not sorted by ROWID", func(t *testing.T) {
		for _, catalog := range []*fakeResult{info("TABLE", int64(50_000_000)), info("TABLE", nil), info("VIEW", nil)} {
			got, f := rowsOf(t, oracleDialect, nil, page, on{"all_tables", gives(catalog)})
			if f.sent("ROWID") || !got.UnstableOrder {
				t.Fatalf("%+v: %+v %v", catalog.rows, got, f.seen())
			}
		}
	})
	t.Run("an order chosen by the helper that the server refuses falls back to no order", func(t *testing.T) {
		got, f := rowsOf(t, oracleDialect, nil, on{"ORDER BY ROWID", failsWith("ORA-01445: cannot select ROWID from a join view")}, page, on{"all_tables", gives(info("TABLE", int64(10)))})
		if !f.sent(`FROM "shop"."orders" OFFSET 4 ROWS FETCH NEXT 3 ROWS ONLY`) || !got.UnstableOrder || got.OrderedBy != nil {
			t.Fatalf("%+v %v", got, f.seen())
		}
	})
	t.Run("an order from the request that fails is an error, not a silent change", func(t *testing.T) {
		s, _ := fakeSession(t, mysqlDialect, answers(on{"ORDER BY `nope`", failsWith("Unknown column 'nope' in 'order clause'")}))
		resp := Execute(context.Background(), s, &Request{Op: "rows", Table: "orders", Limit: 2, OrderBy: []string{"nope"}})
		if resp.OK || resp.Error == nil || !strings.Contains(resp.Error.Message, "Unknown column") {
			t.Fatalf("%+v", resp)
		}
	})
}

func TestSessionSetup(t *testing.T) {
	has := func(d dialect, part string) bool {
		for _, stmt := range d.sessionSetup() {
			if strings.Contains(stmt, part) {
				return true
			}
		}
		return false
	}
	for d, parts := range map[dialect][]string{
		mysqlDialect:     {"max_execution_time", "max_statement_time", "SET SESSION TRANSACTION READ ONLY"},
		sqlServerDialect: {"SET LOCK_TIMEOUT 10000", "SET DEADLOCK_PRIORITY LOW", "SET IMPLICIT_TRANSACTIONS ON"},
		oracleDialect:    {"ALTER SESSION DISABLE COMMIT IN PROCEDURE"},
	} {
		for _, part := range parts {
			if !has(d, part) {
				t.Errorf("%s session is missing %q", d, part)
			}
		}
	}
	// Nenhum comando de sessão pode parecer "nome de procedure" ao driver do SQL Server (seria mandado como RPC).
	for _, stmt := range sqlServerDialect.sessionSetup() {
		if !strings.Contains(stmt, " ") {
			t.Errorf("%q has no space", stmt)
		}
	}
}

// MARK: o caminho da consulta

func queryOf(t *testing.T, d dialect, sql string, rules ...on) (Response, *fakeDB) {
	t.Helper()
	s, f := fakeSession(t, d, answers(rules...))
	return Execute(context.Background(), s, &Request{Op: "query", SQL: sql, Limit: 10}), f
}

func TestRefusedQueryNeverReachesTheServer(t *testing.T) {
	for d, sql := range map[dialect]string{
		mysqlDialect:     "SELECT 1 /*! INTO OUTFILE '/tmp/x' */",
		sqlServerDialect: "select 1 exec xp_cmdshell 'dir'",
		oracleDialect:    "SELECT dbms_xmlquery.newcontext('begin null; end;') FROM dual",
	} {
		resp, f := queryOf(t, d, sql, mysqlUTF8)
		if resp.OK || resp.Error == nil || resp.Error.Kind != KindInvalid {
			t.Errorf("%s: %+v", d, resp)
		}
		for _, q := range f.seen() {
			if !strings.Contains(q, "@@SESSION.sql_mode") {
				t.Errorf("%s: %q reached the server", d, q)
			}
		}
	}
}

func TestQueryIsCheckedAsItIsSent(t *testing.T) {
	resp, f := queryOf(t, mysqlDialect, "  select 1 ;; \n", mysqlUTF8, on{"select 1", gives(oneCell(int64(1)))})
	if !resp.OK || !reflect.DeepEqual(f.seen(), []string{"SELECT @@SESSION.sql_mode, @@SESSION.character_set_client", "select 1"}) {
		t.Fatalf("%+v %q", resp, f.seen())
	}
	// SQL Server: o texto vai com um espaço na frente, para o driver nunca tratá-lo como nome de procedure.
	resp, f = queryOf(t, sqlServerDialect, "select*from[t]", on{"select", gives(oneCell(int64(1)))})
	if !resp.OK || !reflect.DeepEqual(f.seen(), []string{" select*from[t]"}) {
		t.Fatalf("%+v %q", resp, f.seen())
	}
}

func TestMySQLQueryFollowsTheSessionMode(t *testing.T) {
	mode := func(sqlMode, charset string) on {
		return on{"@@SESSION.sql_mode", gives(&fakeResult{cols: []string{"m", "c"}, rows: [][]driver.Value{{[]byte(sqlMode), []byte(charset)}}})}
	}
	hidden := `select '\', load_file('/etc/passwd') -- '`
	// No modo padrão o texto inteiro é um literal e a consulta é inofensiva.
	if resp, f := queryOf(t, mysqlDialect, hidden, mode("STRICT_TRANS_TABLES", "utf8mb4"), on{"load_file", gives(oneCell("x"))}); !resp.OK || !f.sent("load_file") {
		t.Fatalf("default mode: %+v", resp)
	}
	// Com NO_BACKSLASH_ESCAPES o servidor fecharia o texto na segunda aspa e rodaria LOAD_FILE.
	if resp, f := queryOf(t, mysqlDialect, hidden, mode("STRICT_TRANS_TABLES,NO_BACKSLASH_ESCAPES", "utf8mb4")); resp.OK || f.sent("load_file") {
		t.Fatalf("NO_BACKSLASH_ESCAPES: %+v %q", resp, f.seen())
	}
	// Um servidor que lê a consulta em outro charset: o helper pede UTF-8 e, se não conseguir, não roda a consulta.
	resp, f := queryOf(t, mysqlDialect, "select 1", mode("", "latin1"))
	if resp.OK || resp.Error.Kind != KindInvalid || !strings.Contains(resp.Error.Message, "latin1") || !f.sent("SET NAMES utf8mb4") || f.sent("select 1") {
		t.Fatalf("latin1: %+v %q", resp, f.seen())
	}
	// Sem conseguir ler o modo, a consulta não roda.
	resp, f = queryOf(t, mysqlDialect, "select 1", on{"@@SESSION.sql_mode", failsWith("Unknown system variable")})
	if resp.OK || f.sent("select 1") {
		t.Fatalf("unreadable mode: %+v %q", resp, f.seen())
	}
}

// O go-ora troca caracteres Unicode por ASCII ao converter a consulta para o charset do banco: o que o guard leu como
// um literal viraria código no servidor.
func TestOracleTextIsCheckedAgainstTheDatabaseCharset(t *testing.T) {
	charset := func(name, id string) on {
		return on{"nls_database_parameters", gives(&fakeResult{cols: []string{"value", "id"}, rows: [][]driver.Value{{name, id}}})}
	}
	ran := on{"from dual", gives(oneCell("x"))}
	hidden := "select 'x\u2019 || hr.pkg.f(1) || \u2019y' from dual" // ’ vira ' em US7ASCII, WE8ISO8859P1…
	accents := "select 'São Paulo', 'ação' from dual"

	// Texto só ASCII não pergunta nada ao servidor.
	if resp, f := queryOf(t, oracleDialect, "select 'x' from dual", ran); !resp.OK || f.sent("nls_database_parameters") {
		t.Fatalf("ascii: %+v %q", resp, f.seen())
	}
	for _, tc := range []struct {
		name, id, sql string
		runs          bool
	}{
		{"AL32UTF8", "873", hidden, true}, // ali ’ continua sendo ’, dentro do literal
		{"AL32UTF8", "873", accents, true},
		{"UTF8", "871", accents, true},
		{"UTF8", "871", "select '\U0001F600' from dual", false},
		{"US7ASCII", "1", hidden, false},
		{"US7ASCII", "1", accents, false}, // ã viraria a
		{"WE8ISO8859P1", "31", hidden, false},
		{"WE8ISO8859P1", "31", accents, true},
		{"WE8MSWIN1252", "178", accents, true},
		{"WE8MSWIN1252", "178", "select 1 from dual where 'a\u2000' = 'b'", false}, // espaço largo vira espaço
		{"WE8ISO8859P15", "46", "select '\uFF07' from dual", false},
		{"ZHS16GBK", "852", accents, false},
		{"JA16SJIS", "832", "select '\u30C6' from dual", false},
		{"", "", accents, false}, // charset ilegível
	} {
		resp, f := queryOf(t, oracleDialect, tc.sql, charset(tc.name, tc.id), ran)
		if resp.OK != tc.runs || f.sent("from dual") != tc.runs {
			t.Errorf("%s %q: runs=%v, want %v (%+v)", tc.name, tc.sql, resp.OK, tc.runs, resp.Error)
		}
		if !tc.runs && (resp.Error == nil || resp.Error.Kind != KindInvalid) {
			t.Errorf("%s %q: %+v", tc.name, tc.sql, resp.Error)
		}
	}
	// Em todo charset de um byte que o driver conhece, nenhum caractere aceito chega ao servidor como os bytes de um
	// caractere ASCII (aspa, espaço, letra…).
	charsets := 0
	for id := 1; id < 1000; id++ {
		if converters.MaxBytePerChar(id) != 1 {
			continue
		}
		conv := converters.NewStringConverter(id)
		if conv == nil {
			continue
		}
		charsets++
		ascii := map[byte]bool{}
		for a := rune(0); a < 0x80; a++ {
			// (Um ASCII que o charset não tem, como "{" nos de 7 bits nacionais, sai como o byte de troca: não conta.)
			if sent := conv.Encode(string(a)); len(sent) == 1 && conv.Decode(sent) == string(a) {
				ascii[sent[0]] = true
			}
		}
		for r := rune(0x80); r <= 0xFFFF; r++ {
			if r >= 0xD800 && r <= 0xDFFF || !oracleRuneArrives(conv, r) {
				continue
			}
			if sent := conv.Encode(string(r)); len(sent) != 1 || ascii[sent[0]] {
				t.Fatalf("charset %d: %q is accepted but is sent as % x, the bytes of an ASCII character", id, r, sent)
			}
		}
	}
	if charsets < 50 {
		t.Fatalf("only %d single-byte charsets were checked", charsets)
	}
}

// O DBMS_METADATA confirma por dentro; a sessão do Oracle não deixa PL/SQL confirmar. O helper só religa o COMMIT
// quando a consulta é o DBMS_METADATA sozinho.
func TestOracleMetadataRunsOnlyAlone(t *testing.T) {
	const enable = "ALTER SESSION ENABLE COMMIT IN PROCEDURE"
	ran := on{"dual", gives(oneCell("CREATE TABLE …"))}
	for _, sql := range []string{
		"select dbms_metadata.get_ddl('TABLE', 'ORDERS') from dual",
		"SELECT SYS.DBMS_METADATA.GET_DDL('TABLE','ORDERS','SHOP') AS ddl, dbms_metadata.get_dependent_ddl('INDEX','ORDERS') \"idx\" FROM DUAL;",
	} {
		if resp, f := queryOf(t, oracleDialect, sql, ran); !resp.OK || !reflect.DeepEqual(f.seen()[:1], []string{enable}) || len(f.seen()) != 2 {
			t.Errorf("%q: %+v %q", sql, resp.Error, f.seen())
		}
	}
	for _, sql := range []string{
		"select dbms_metadata.get_ddl('TABLE', 'ORDERS'), f_auto('x') from dual",
		"select dbms_metadata.get_ddl('TABLE', f_auto('x')) from dual",
		"select dbms_metadata.get_ddl('TABLE', table_name) from user_tables",
		"select dbms_metadata.get_ddl('TABLE', 'ORDERS') from dual where f_auto('x') = 1",
		"select dbms_metadata.get_ddl('TABLE', 'ORDERS') from dual, v_auto",
		"select (select dbms_metadata.get_ddl('TABLE', 'ORDERS') from dual) from v_auto",
		"with x as (select f_auto('x') a from dual) select dbms_metadata.get_ddl('TABLE', 'ORDERS') from dual",
		"select f_auto(dbms_metadata.get_ddl('TABLE', 'ORDERS')) from dual",
		"select dbms_metadata.get_ddl('TABLE', 'ORDERS') dbms_metadata from v_auto",
	} {
		if resp, f := queryOf(t, oracleDialect, sql, ran); resp.OK || resp.Error.Kind != KindInvalid || len(f.seen()) != 0 {
			t.Errorf("%q must be refused before anything is sent: %+v %q", sql, resp.Error, f.seen())
		}
	}
	// Uma consulta sem o pacote nunca religa o COMMIT.
	if resp, f := queryOf(t, oracleDialect, "select 'dbms_metadata' from dual", ran); !resp.OK || f.sent(enable) {
		t.Errorf("%+v %q", resp.Error, f.seen())
	}
}
