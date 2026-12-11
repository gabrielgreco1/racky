package main

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"io"
	"strings"
	"sync"
	"testing"
)

// Um driver falso de database/sql para testar o que o helper pede ao banco sem banco nenhum. Cada consulta é respondida
// por reply; o driver anota o texto recebido e, ao fechar um resultado, se o contexto da consulta já estava cancelado
// e quantas linhas ficaram por ler (o que o go-sql-driver baixaria até o fim no Close).
type fakeDB struct {
	mu      sync.Mutex
	reply   func(ctx context.Context, query string) (*fakeResult, error)
	queries []string
	closes  []fakeClose
}

type fakeResult struct {
	cols []string
	rows [][]driver.Value
}

type fakeClose struct {
	query     string
	cancelled bool // o contexto da consulta estava cancelado quando o Close chegou
	unread    int  // linhas que o Close teria de baixar
}

func (f *fakeDB) seen() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.queries...)
}

// sent: alguma consulta recebida contém o trecho?
func (f *fakeDB) sent(part string) bool {
	for _, q := range f.seen() {
		if strings.Contains(q, part) {
			return true
		}
	}
	return false
}

func (f *fakeDB) closeOf(part string) (fakeClose, bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	for _, c := range f.closes {
		if strings.Contains(c.query, part) {
			return c, true
		}
	}
	return fakeClose{}, false
}

func (f *fakeDB) Connect(context.Context) (driver.Conn, error) { return &fakeConn{f}, nil }
func (f *fakeDB) Driver() driver.Driver                        { return fakeDriver{} }

type fakeDriver struct{}

func (fakeDriver) Open(string) (driver.Conn, error) { return nil, errors.New("use the connector") }

type fakeConn struct{ db *fakeDB }

func (c *fakeConn) Prepare(string) (driver.Stmt, error) { return nil, errors.New("not used") }
func (c *fakeConn) Close() error                        { return nil }
func (c *fakeConn) Begin() (driver.Tx, error)           { return fakeTx{}, nil }
func (c *fakeConn) BeginTx(context.Context, driver.TxOptions) (driver.Tx, error) {
	return fakeTx{}, nil
}

func (c *fakeConn) run(ctx context.Context, query string) (*fakeResult, error) {
	c.db.mu.Lock()
	c.db.queries = append(c.db.queries, query)
	reply := c.db.reply
	c.db.mu.Unlock()
	if reply == nil {
		return &fakeResult{}, nil
	}
	res, err := reply(ctx, query)
	if err != nil {
		return nil, err
	}
	if res == nil {
		res = &fakeResult{}
	}
	return res, nil
}

func (c *fakeConn) QueryContext(ctx context.Context, query string, _ []driver.NamedValue) (driver.Rows, error) {
	res, err := c.run(ctx, query)
	if err != nil {
		return nil, err
	}
	return &fakeRows{db: c.db, ctx: ctx, query: query, res: res}, nil
}

func (c *fakeConn) ExecContext(ctx context.Context, query string, _ []driver.NamedValue) (driver.Result, error) {
	if _, err := c.run(ctx, query); err != nil {
		return nil, err
	}
	return driver.RowsAffected(0), nil
}

type fakeTx struct{}

func (fakeTx) Commit() error   { return errors.New("the helper never commits") }
func (fakeTx) Rollback() error { return nil }

type fakeRows struct {
	db    *fakeDB
	ctx   context.Context
	query string
	res   *fakeResult
	next  int
}

func (r *fakeRows) Columns() []string { return r.res.cols }

func (r *fakeRows) Next(dest []driver.Value) error {
	if r.next >= len(r.res.rows) {
		return io.EOF
	}
	copy(dest, r.res.rows[r.next])
	r.next++
	return nil
}

func (r *fakeRows) Close() error {
	r.db.mu.Lock()
	defer r.db.mu.Unlock()
	r.db.closes = append(r.db.closes, fakeClose{query: r.query, cancelled: r.ctx.Err() != nil, unread: len(r.res.rows) - r.next})
	return nil
}

// fakeSession abre uma sessão do helper sobre o driver falso.
func fakeSession(t *testing.T, d dialect, reply func(ctx context.Context, query string) (*fakeResult, error)) (*session, *fakeDB) {
	t.Helper()
	f := &fakeDB{reply: reply}
	db := sql.OpenDB(f)
	conn, err := db.Conn(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	tx, err := conn.BeginTx(context.Background(), nil)
	if err != nil {
		t.Fatal(err)
	}
	s := &session{d: d, conn: conn, tx: tx, db: db}
	t.Cleanup(s.close)
	return s, f
}

func oneCell(v driver.Value) *fakeResult {
	return &fakeResult{cols: []string{"c"}, rows: [][]driver.Value{{v}}}
}

func manyRows(n int) *fakeResult {
	res := &fakeResult{cols: []string{"id", "name"}}
	for i := 0; i < n; i++ {
		res.rows = append(res.rows, []driver.Value{int64(i), "row"})
	}
	return res
}
