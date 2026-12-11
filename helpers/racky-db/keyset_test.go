package main

import (
	"context"
	"database/sql/driver"
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"

	mssql "github.com/microsoft/go-mssqldb"
)

// Paginação por chave: o SQL que cada servidor recebe, os cursores que a resposta devolve e quando o helper volta ao
// offset.

func TestKeysetSQL(t *testing.T) {
	type want struct {
		sql  string
		args []any
	}
	check := func(name string, d dialect, p page, w want) {
		t.Helper()
		got, args := d.pageSQL(p)
		if got != w.sql || !reflect.DeepEqual(args, w.args) {
			t.Errorf("%s:\n got %s %v\nwant %s %v", name, got, args, w.sql, w.args)
		}
	}
	one := page{schema: "shop", table: "orders", order: []string{"id"}, limit: 100, offset: 5000}
	after := one
	after.seek, after.cursor = seekAfter, []any{int64(700)}
	// O offset do pedido não entra: a página começa na chave.
	check("mysql after", mysqlDialect, after, want{"SELECT * FROM `shop`.`orders` WHERE `id` > ? ORDER BY `id` LIMIT 101 OFFSET 0", []any{int64(700)}})
	check("sqlserver after", sqlServerDialect, after, want{"SELECT * FROM [shop].[orders] WHERE [id] > @p1 ORDER BY [id] OFFSET 0 ROWS FETCH NEXT 101 ROWS ONLY", []any{int64(700)}})
	check("oracle after", oracleDialect, after, want{`SELECT * FROM "shop"."orders" WHERE "id" > :1 ORDER BY "id" OFFSET 0 ROWS FETCH NEXT 101 ROWS ONLY`, []any{int64(700)}})

	before := one
	before.seek, before.cursor = seekBefore, []any{int64(700)}
	check("mysql before", mysqlDialect, before, want{"SELECT * FROM `shop`.`orders` WHERE `id` < ? ORDER BY `id` DESC LIMIT 101 OFFSET 0", []any{int64(700)}})

	last := one
	last.seek = seekLast
	check("mysql last", mysqlDialect, last, want{"SELECT * FROM `shop`.`orders` ORDER BY `id` DESC LIMIT 101 OFFSET 0", nil})
	check("oracle last", oracleDialect, last, want{`SELECT * FROM "shop"."orders" ORDER BY "id" DESC OFFSET 0 ROWS FETCH NEXT 101 ROWS ONLY`, nil})

	// Chave composta: os parâmetros saem na ordem em que os marcadores aparecem no texto.
	pair := page{schema: "s", table: "t", order: []string{"a", "b"}, limit: 10, seek: seekAfter, cursor: []any{int64(1), "x"}}
	check("mysql pair", mysqlDialect, pair, want{
		"SELECT * FROM `s`.`t` WHERE `a` >= ? AND (`a` > ? OR (`a` = ? AND `b` > ?)) ORDER BY `a`, `b` LIMIT 11 OFFSET 0",
		[]any{int64(1), int64(1), int64(1), "x"}})
	pair.seek = seekBefore
	check("sqlserver pair before", sqlServerDialect, pair, want{
		"SELECT * FROM [s].[t] WHERE [a] <= @p1 AND ([a] < @p2 OR ([a] = @p3 AND [b] < @p4)) ORDER BY [a] DESC, [b] DESC OFFSET 0 ROWS FETCH NEXT 11 ROWS ONLY",
		[]any{int64(1), int64(1), int64(1), "x"}})
	triple := page{schema: "s", table: "t", order: []string{"a", "b", "c"}, limit: 10, seek: seekAfter, cursor: []any{int64(1), int64(2), int64(3)}}
	check("oracle triple", oracleDialect, triple, want{
		`SELECT * FROM "s"."t" WHERE "a" >= :1 AND ("a" > :2 OR ("a" = :3 AND ("b" > :4 OR ("b" = :5 AND "c" > :6)))) ORDER BY "a", "b", "c" OFFSET 0 ROWS FETCH NEXT 11 ROWS ONLY`,
		[]any{int64(1), int64(1), int64(1), int64(2), int64(2), int64(3)}})

	// Um cursor que não casa com a chave não vira WHERE nenhum.
	broken := one
	broken.seek, broken.cursor = seekAfter, []any{int64(1), int64(2)}
	if got, args := mysqlDialect.pageSQL(broken); strings.Contains(got, "WHERE") || args != nil {
		t.Errorf("a cursor of the wrong size must not filter: %s %v", got, args)
	}
}

func typed(cols []string, types []string, rows ...[]driver.Value) *fakeResult {
	return &fakeResult{cols: cols, types: types, rows: rows}
}

func ordersPage(ids ...int64) *fakeResult {
	res := &fakeResult{cols: []string{"id", "name"}, types: []string{"BIGINT", "VARCHAR"}}
	for _, id := range ids {
		res.rows = append(res.rows, []driver.Value{id, "row"})
	}
	return res
}

func rowsRequest(t *testing.T, d dialect, req Request, rules ...on) (*Result, *fakeDB) {
	t.Helper()
	s, f := fakeSession(t, d, answers(rules...))
	req.Op, req.Schema, req.Table = "rows", "shop", "orders"
	if req.Limit == 0 {
		req.Limit = 2
	}
	resp := Execute(context.Background(), s, &req)
	if !resp.OK || resp.Result == nil {
		t.Fatalf("rows: %+v", resp)
	}
	return resp.Result, f
}

func ids(res *Result) []string {
	var out []string
	for _, r := range res.Rows {
		out = append(out, r[0])
	}
	return out
}

func TestKeysetPages(t *testing.T) {
	t.Run("a page ordered by a key carries the key of its first and last row", func(t *testing.T) {
		got, f := rowsRequest(t, mysqlDialect, Request{OrderBy: []string{"id"}}, on{"SELECT * FROM", gives(ordersPage(10, 11, 12))})
		if !f.sent("ORDER BY `id` LIMIT 3 OFFSET 0") {
			t.Fatalf("queries: %v", f.seen())
		}
		if !reflect.DeepEqual(got.FirstKey, []string{"i:10"}) || !reflect.DeepEqual(got.LastKey, []string{"i:11"}) || got.Keyset || !got.Truncated {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("after: the next page starts at the key, whatever the offset says", func(t *testing.T) {
		got, f := rowsRequest(t, mysqlDialect, Request{OrderBy: []string{"id"}, Offset: 9_999_900, Seek: seekAfter, Cursor: []string{"i:11"}},
			on{"SELECT * FROM", gives(ordersPage(12, 13, 14))})
		if !f.sent("WHERE `id` > ? ORDER BY `id` LIMIT 3 OFFSET 0") || f.sent("OFFSET 9999900") {
			t.Fatalf("queries: %v", f.seen())
		}
		if args := f.argsOf("WHERE `id` > ?"); !reflect.DeepEqual(args, []driver.Value{int64(11)}) {
			t.Fatalf("args: %#v", args)
		}
		if !got.Keyset || !reflect.DeepEqual(ids(got), []string{"12", "13"}) || !reflect.DeepEqual(got.LastKey, []string{"i:13"}) || !got.Truncated {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("before: read backwards, answered in key order, truncated means rows before", func(t *testing.T) {
		got, f := rowsRequest(t, mysqlDialect, Request{OrderBy: []string{"id"}, Seek: seekBefore, Cursor: []string{"i:12"}},
			on{"SELECT * FROM", gives(ordersPage(11, 10, 9))})
		if !f.sent("WHERE `id` < ? ORDER BY `id` DESC LIMIT 3 OFFSET 0") {
			t.Fatalf("queries: %v", f.seen())
		}
		if !reflect.DeepEqual(ids(got), []string{"10", "11"}) || !reflect.DeepEqual(got.FirstKey, []string{"i:10"}) || !reflect.DeepEqual(got.LastKey, []string{"i:11"}) || !got.Truncated || !got.Keyset {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("last: the end of the table without counting it", func(t *testing.T) {
		got, f := rowsRequest(t, sqlServerDialect, Request{Seek: seekLast}, on{"SELECT * FROM", gives(ordersPage(99, 98))},
			on{"sys.indexes", gives(indexColumns([]driver.Value{"1", "id", int64(1)}))})
		if !f.sent("FROM [shop].[orders] ORDER BY [id] DESC OFFSET 0 ROWS FETCH NEXT 3 ROWS ONLY") {
			t.Fatalf("queries: %v", f.seen())
		}
		if !reflect.DeepEqual(ids(got), []string{"98", "99"}) || got.Truncated || !got.Keyset || !reflect.DeepEqual(got.OrderedBy, []string{"id"}) {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("composite key chosen by the helper", func(t *testing.T) {
		page := typed([]string{"TENANT", "NUMBER", "note"}, []string{"NUMBER", "VARCHAR2", "VARCHAR2"},
			[]driver.Value{int64(7), "A-1", "x"}, []driver.Value{int64(7), "A-2", "y"})
		got, f := rowsRequest(t, oracleDialect, Request{Seek: seekAfter, Cursor: []string{"i:7", "s:A-0"}}, on{"SELECT * FROM", gives(page)},
			on{"all_indexes", gives(indexColumns([]driver.Value{"PK", "TENANT", "1"}, []driver.Value{"PK", "NUMBER", "1"}))})
		if !f.sent(`WHERE "TENANT" >= :1 AND ("TENANT" > :2 OR ("TENANT" = :3 AND "NUMBER" > :4)) ORDER BY "TENANT", "NUMBER" OFFSET 0 ROWS`) {
			t.Fatalf("queries: %v", f.seen())
		}
		if args := f.argsOf(`"TENANT" >= :1`); !reflect.DeepEqual(args, []driver.Value{int64(7), int64(7), int64(7), "A-0"}) {
			t.Fatalf("args: %#v", args)
		}
		if !reflect.DeepEqual(got.FirstKey, []string{"i:7", "s:A-1"}) || !reflect.DeepEqual(got.LastKey, []string{"i:7", "s:A-2"}) || !got.Keyset {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("no key: the seek is ignored, the offset is used and the answer says the order is not stable", func(t *testing.T) {
		got, f := rowsRequest(t, mysqlDialect, Request{Offset: 4, Seek: seekAfter, Cursor: []string{"i:11"}}, on{"SELECT * FROM", gives(ordersPage(1, 2))})
		if !f.sent("SELECT * FROM `shop`.`orders` LIMIT 3 OFFSET 4") || got.Keyset || !got.UnstableOrder || got.FirstKey != nil {
			t.Fatalf("%+v %v", got, f.seen())
		}
		got, f = rowsRequest(t, mysqlDialect, Request{Offset: 4, Seek: seekLast}, on{"SELECT * FROM", gives(ordersPage(1, 2))})
		if !f.sent("SELECT * FROM `shop`.`orders` LIMIT 3 OFFSET 4") || got.Keyset {
			t.Fatalf("%+v %v", got, f.seen())
		}
	})
	t.Run("a key the server refuses to compare falls back to the offset, in the same order", func(t *testing.T) {
		got, f := rowsRequest(t, mysqlDialect, Request{OrderBy: []string{"id"}, Offset: 4, Seek: seekAfter, Cursor: []string{"i:11"}},
			on{"WHERE", failsWith("Illegal mix of collations")}, on{"SELECT * FROM", gives(ordersPage(5, 6))})
		if !f.sent("SELECT * FROM `shop`.`orders` ORDER BY `id` LIMIT 3 OFFSET 4") || got.Keyset || got.UnstableOrder {
			t.Fatalf("%+v %v", got, f.seen())
		}
	})
	t.Run("a cursor that does not fit the key is ignored", func(t *testing.T) {
		for _, cursor := range [][]string{{"i:1", "i:2"}, {"x"}, {"i:abc"}, {"q:1"}} {
			got, f := rowsRequest(t, mysqlDialect, Request{OrderBy: []string{"id"}, Offset: 4, Seek: seekAfter, Cursor: cursor}, on{"SELECT * FROM", gives(ordersPage(5))})
			if !f.sent("ORDER BY `id` LIMIT 3 OFFSET 4") || got.Keyset {
				t.Fatalf("%v: %+v %v", cursor, got, f.seen())
			}
		}
	})
	t.Run("a key of a type that does not compare exactly gets no cursor", func(t *testing.T) {
		for _, kind := range []string{"DECIMAL", "DOUBLE", "FLOAT", "ENUM", "JSON", "GEOMETRY", ""} {
			page := typed([]string{"id"}, []string{kind}, []driver.Value{[]byte("1.50")}, []driver.Value{[]byte("2.50")})
			got, _ := rowsRequest(t, mysqlDialect, Request{OrderBy: []string{"id"}}, on{"SELECT * FROM", gives(page)})
			if got.FirstKey != nil || got.LastKey != nil || got.UnstableOrder {
				t.Fatalf("%s: %+v", kind, got)
			}
		}
		// Uma data do SQL Server ou do Oracle chega como time.Time: fica de fora.
		page := typed([]string{"id"}, []string{"NUMBER"}, []driver.Value{float64(1.5)})
		if got, _ := rowsRequest(t, oracleDialect, Request{OrderBy: []string{"id"}}, on{"SELECT * FROM", gives(page)}); got.FirstKey != nil {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("the key column missing from the result gives no cursor", func(t *testing.T) {
		got, _ := rowsRequest(t, mysqlDialect, Request{OrderBy: []string{"other"}}, on{"SELECT * FROM", gives(ordersPage(1, 2))})
		if got.FirstKey != nil {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("an empty page has no cursor", func(t *testing.T) {
		got, _ := rowsRequest(t, mysqlDialect, Request{OrderBy: []string{"id"}, Seek: seekAfter, Cursor: []string{"i:11"}}, on{"SELECT * FROM", gives(ordersPage())})
		if got.FirstKey != nil || got.LastKey != nil || !got.Keyset || len(got.Rows) != 0 {
			t.Fatalf("%+v", got)
		}
	})
	t.Run("Oracle ROWID order is not seekable", func(t *testing.T) {
		got, f := rowsRequest(t, oracleDialect, Request{Offset: 4, Seek: seekLast}, on{"SELECT * FROM", gives(ordersPage(1, 2))}, on{"all_tables", gives(info("TABLE", int64(5000)))})
		if !f.sent("ORDER BY ROWID OFFSET 4 ROWS") || got.Keyset || got.FirstKey != nil {
			t.Fatalf("%+v %v", got, f.seen())
		}
	})
}

func TestKeyCursorTypes(t *testing.T) {
	var guid mssql.UniqueIdentifier
	_ = guid.Scan("6F9619FF-8B86-D011-B42D-00C04FC964FF")
	raw, _ := guid.Value()
	for _, c := range []struct {
		d      dialect
		value  any
		kind   string
		cursor string
		back   any
	}{
		{mysqlDialect, int64(-5), "INT", "i:-5", int64(-5)},
		{mysqlDialect, []byte("42"), "BIGINT", "i:42", int64(42)},
		{mysqlDialect, uint64(18446744073709551615), "UNSIGNED BIGINT", "u:18446744073709551615", uint64(18446744073709551615)},
		{mysqlDialect, []byte("18446744073709551615"), "UNSIGNED BIGINT", "u:18446744073709551615", uint64(18446744073709551615)},
		{mysqlDialect, []byte("São Paulo"), "VARCHAR", "s:São Paulo", "São Paulo"},
		{mysqlDialect, []byte("2026-01-02 03:04:05"), "DATETIME", "s:2026-01-02 03:04:05", "2026-01-02 03:04:05"},
		{mysqlDialect, []byte{0x00, 0xff}, "BINARY", "b:00ff", []byte{0x00, 0xff}},
		{sqlServerDialect, int64(9), "BIGINT", "i:9", int64(9)},
		{sqlServerDialect, "abc", "VARCHAR", "v:abc", mssql.VarChar("abc")},
		{sqlServerDialect, "abc", "NVARCHAR", "s:abc", "abc"},
		{sqlServerDialect, raw, "UNIQUEIDENTIFIER", "s:6F9619FF-8B86-D011-B42D-00C04FC964FF", "6F9619FF-8B86-D011-B42D-00C04FC964FF"},
		{oracleDialect, "12345678901234567", "NUMBER", "i:12345678901234567", int64(12345678901234567)},
		{oracleDialect, int64(7), "NUMBER", "i:7", int64(7)},
		{oracleDialect, "ACME", "VARCHAR2", "s:ACME", "ACME"},
	} {
		got, ok := c.d.encodeKey(c.value, c.kind)
		if !ok || got != c.cursor {
			t.Errorf("%s %v (%s): got %q %v, want %q", c.d, c.value, c.kind, got, ok, c.cursor)
			continue
		}
		back, ok := decodeCursor([]string{got})
		if !ok || !reflect.DeepEqual(back, []any{c.back}) {
			t.Errorf("%s %q decodes to %#v (%v), want %#v", c.d, got, back, ok, c.back)
		}
	}
	for _, c := range []struct {
		d     dialect
		value any
		kind  string
	}{
		{mysqlDialect, nil, "INT"},                    // NULL numa chave
		{mysqlDialect, []byte("1.5"), "DECIMAL"},      // comparado como ponto flutuante
		{mysqlDialect, float64(1.5), "DOUBLE"},        //
		{mysqlDialect, []byte("a"), "ENUM"},           // ordena pela posição, não pelo texto
		{mysqlDialect, int64(2026), "YEAR"},           //
		{mysqlDialect, []byte{0xff, 0xfe}, "VARCHAR"}, // texto que não é UTF-8
		{sqlServerDialect, "2026-01-02", "DATETIME"},  // o formato depende do idioma da sessão
		{sqlServerDialect, []byte{1, 2}, "VARBINARY"}, //
		{oracleDialect, "12.5", "NUMBER"},             // o separador decimal depende da sessão
		{oracleDialect, "x", "ROWID"},                 //
	} {
		if got, ok := c.d.encodeKey(c.value, c.kind); ok {
			t.Errorf("%s %v (%s) must not become a cursor, got %q", c.d, c.value, c.kind, got)
		}
	}
	for _, bad := range [][]string{nil, {}, {""}, {"i"}, {"i:"}, {"u:-1"}, {"b:zz"}, {"z:1"}} {
		if got, ok := decodeCursor(bad); ok {
			t.Errorf("%v must not decode, got %#v", bad, got)
		}
	}
}

func TestSeekRequestValidation(t *testing.T) {
	parse := func(extra string) error {
		_, err := ParseRequest(strings.NewReader(`{"op":"rows","engine":"mysql","dsn":"mysql://u:p@h/db","table":"t"` + extra + `}`))
		return err
	}
	for _, ok := range []string{``, `,"seek":"last"`, `,"seek":"after","cursor":["i:1"]`, `,"seek":"before","cursor":["s:a","i:2"]`} {
		if err := parse(ok); err != nil {
			t.Errorf("%s: %v", ok, err)
		}
	}
	for _, bad := range []string{`,"seek":"after"`, `,"seek":"before","cursor":[]`, `,"seek":"sideways"`} {
		if err := parse(bad); err == nil {
			t.Errorf("%s must be refused", bad)
		}
	}
}

func TestCutCellsAreCounted(t *testing.T) {
	long := strings.Repeat("x", maxCell+10)
	s, _ := fakeSession(t, mysqlDialect, answers(mysqlUTF8, on{"select", gives(typed([]string{"a", "b"}, nil,
		[]driver.Value{long, "short"}, []driver.Value{[]byte(long), long}))}))
	resp := Execute(context.Background(), s, &Request{Op: "query", SQL: "select a, b from t", Limit: 10})
	if !resp.OK || resp.Result.CutCells != 3 {
		t.Fatalf("%+v", resp)
	}
	body, _ := json.Marshal(resp)
	if !strings.Contains(string(body), `"cutCells":3`) {
		t.Fatalf("json: %.200s", body)
	}
}

// Um BIT do MySQL chega como bytes: a célula mostra o número, não caracteres de controle.
func TestBitCellsAreNumbers(t *testing.T) {
	for _, c := range []struct {
		raw  []byte
		want string
	}{{[]byte{0}, "0"}, {[]byte{1}, "1"}, {[]byte{0x01, 0x00}, "256"}, {[]byte{0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff}, "18446744073709551615"}} {
		if got, cut := formatCell(c.raw, "BIT"); got != c.want || cut {
			t.Errorf("BIT %v = %q (cut %v), want %q", c.raw, got, cut, c.want)
		}
	}
	if got, _ := formatCell([]byte("abc"), "VARCHAR"); got != "abc" {
		t.Errorf("a text column must stay text: %q", got)
	}
}

// O teto de tempo do próprio servidor (MySQL 3024, MariaDB 1969) é "timeout", com a mensagem que o app mostra.
func TestTheServersOwnTimeCapIsATimeout(t *testing.T) {
	for _, msg := range []string{
		"Error 3024 (HY000): Query execution was interrupted, maximum statement execution time exceeded",
		"Error 1969 (70100): Query execution was interrupted (max_statement_time exceeded)",
	} {
		if body := classify(errors.New(msg)); body.Kind != KindTimeout {
			t.Errorf("%q classified as %q", msg, body.Kind)
		}
	}
}
