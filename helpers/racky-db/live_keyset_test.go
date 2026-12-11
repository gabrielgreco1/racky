package main

import (
	"context"
	"os"
	"reflect"
	"strings"
	"testing"
	"time"
)

// Ao vivo: a paginação por chave devolve as mesmas linhas, na mesma ordem, que a paginação por offset. Além das variáveis
// do live_test.go, RACKY_DB_TEST_KEYSET traz as tabelas a percorrer, separadas por vírgula (cada uma com chave primária
// ou índice único); sem ela nada roda. Tabelas de até 3 milhões de linhas são percorridas inteiras, para a frente e
// para trás; as maiores, só as pontas.
func TestLiveKeysetMatchesOffset(t *testing.T) {
	tables := strings.Split(os.Getenv("RACKY_DB_TEST_KEYSET"), ",")
	if tables[0] == "" {
		t.Skip("RACKY_DB_TEST_KEYSET is not set")
	}
	schema := os.Getenv("RACKY_DB_TEST_SCHEMA")
	liveEngines(t, func(t *testing.T, engine, dsn string) {
		for _, table := range tables {
			t.Run(table, func(t *testing.T) {
				ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
				defer cancel()
				// Uma sessão por leitura, como o helper de verdade (um processo por pedido): uma leitura cortada no limite
				// cancela a consulta, e o driver do MySQL fecha a conexão junto.
				read := func(req Request) *Result {
					t.Helper()
					s := liveSession(t, ctx, engine, dsn)
					defer s.close()
					req.Op, req.Schema, req.Table = "rows", schema, table
					resp := Execute(ctx, s, &req)
					if !resp.OK {
						t.Fatalf("%+v: %+v", req, resp.Error)
					}
					return resp.Result
				}
				var total int
				counting := liveSession(t, ctx, engine, dsn)
				err := counting.tx.QueryRowContext(ctx, "SELECT COUNT(*) FROM "+counting.d.qualified(schema, table)).Scan(&total)
				counting.close()
				if err != nil {
					t.Fatal(err)
				}
				const size = 5000
				first := read(Request{Limit: size})
				if first.FirstKey == nil || first.LastKey == nil || first.UnstableOrder {
					t.Fatalf("no cursor on the first page: orderedBy=%v unstable=%v", first.OrderedBy, first.UnstableOrder)
				}
				t.Logf("%d rows, ordered by %v, cursor %v … %v", total, first.OrderedBy, first.FirstKey, first.LastKey)

				// Para a frente: cada página pela chave é igual à página pelo offset.
				whole := total <= 3_000_000
				page, offset, seen := first, 0, len(first.Rows)
				for page.Truncated && (whole || offset < 3*size) {
					offset += size
					next := read(Request{Limit: size, Offset: offset, Seek: seekAfter, Cursor: page.LastKey})
					if !next.Keyset {
						t.Fatalf("offset %d: the helper fell back to the offset", offset)
					}
					// Conferir com o offset custa cada vez mais; nas tabelas inteiras, uma página a cada 20.
					if !whole || (offset/size)%20 == 1 {
						if want := read(Request{Limit: size, Offset: offset}); !reflect.DeepEqual(next.Rows, want.Rows) || next.Truncated != want.Truncated {
							t.Fatalf("offset %d: the keyset page differs from the offset page (first rows %v / %v)", offset, head(next), head(want))
						}
					}
					seen += len(next.Rows)
					page = next
				}
				if whole && seen != total {
					t.Fatalf("walked %d rows forward, the table has %d", seen, total)
				}

				// A última página, sem contar a tabela: as mesmas linhas que o offset do fim.
				last := read(Request{Limit: size, Seek: seekLast})
				tail := read(Request{Limit: size, Offset: max(total-size, 0)})
				if !last.Keyset || !reflect.DeepEqual(last.Rows, tail.Rows) {
					t.Fatalf("the last page differs from the offset page (%v / %v)", head(last), head(tail))
				}
				if last.Truncated != (total > size) {
					t.Fatalf("last page: truncated=%v with %d rows", last.Truncated, total)
				}

				// Para trás a partir do fim.
				page, offset, seen = last, max(total-size, 0), len(last.Rows)
				for page.Truncated && (whole || offset > total-4*size) {
					offset = max(offset-size, 0)
					prev := read(Request{Limit: size, Seek: seekBefore, Cursor: page.FirstKey})
					if !prev.Keyset {
						t.Fatalf("offset %d: the helper fell back to the offset", offset)
					}
					if !whole {
						if want := read(Request{Limit: size, Offset: offset}); !reflect.DeepEqual(prev.Rows, want.Rows) {
							t.Fatalf("offset %d backwards: the keyset page differs (%v / %v)", offset, head(prev), head(want))
						}
					}
					seen += len(prev.Rows)
					page = prev
				}
				if whole && seen != total {
					t.Fatalf("walked %d rows backwards, the table has %d", seen, total)
				}
				if whole && !reflect.DeepEqual(page.Rows[0], first.Rows[0]) {
					t.Fatalf("walking back did not end at the first row: %v / %v", page.Rows[0], first.Rows[0])
				}
			})
		}
	})
}

func head(r *Result) []string {
	if len(r.Rows) == 0 {
		return nil
	}
	return r.Rows[0]
}
