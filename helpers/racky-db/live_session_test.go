package main

import (
	"context"
	"os"
	"strings"
	"testing"
	"time"
)

// Ao vivo, com as mesmas variáveis do live_test.go (RACKY_DB_TEST_MYSQL / _SQLSERVER / _ORACLE e a tabela
// `customers` (id, name)); sem elas nada roda. Aqui o guard é contornado de propósito: o que se confere é a rede de
// baixo, a sessão que nunca confirma.
func liveEngines(t *testing.T, run func(t *testing.T, engine, dsn string)) {
	for _, engine := range []string{"mysql", "sqlserver", "oracle"} {
		if dsn := os.Getenv("RACKY_DB_TEST_" + strings.ToUpper(engine)); dsn != "" {
			t.Run(engine, func(t *testing.T) { run(t, engine, dsn) })
		}
	}
}

func liveSession(t *testing.T, ctx context.Context, engine, dsn string) *session {
	t.Helper()
	target, err := ParseDSN(engine, dsn)
	if err != nil {
		t.Fatal(err)
	}
	s, err := openSession(ctx, dialect(engine), target)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

// Nada escrito dentro de uma sessão do helper sobrevive a ela, nem quando o servidor desfaz a transação no meio (no
// SQL Server, sem transações implícitas, o comando seguinte a esse erro seria confirmado sozinho).
func TestLiveNothingSurvivesTheSession(t *testing.T) {
	liveEngines(t, func(t *testing.T, engine, dsn string) {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		s := liveSession(t, ctx, engine, dsn)
		try := func(stmt string) {
			_, err := s.tx.ExecContext(ctx, stmt)
			t.Logf("%-70s -> %v", stmt, err)
		}
		try("INSERT INTO customers (id, name) VALUES (9998, 'x')")
		if engine == "sqlserver" {
			var count, implicit int
			if err := s.tx.QueryRowContext(ctx, "SELECT @@TRANCOUNT, @@OPTIONS & 2").Scan(&count, &implicit); err != nil {
				t.Fatal(err)
			}
			t.Logf("@@TRANCOUNT=%d, IMPLICIT_TRANSACTIONS=%v", count, implicit != 0)
			if count < 1 || implicit == 0 {
				t.Errorf("the session must be inside a transaction with implicit transactions on")
			}
			// Um erro que derruba a transação inteira; depois dele, mais uma escrita.
			try("SET XACT_ABORT ON; SELECT 1/0")
			try("INSERT INTO customers (id, name) VALUES (9997, 'after the abort')")
			// A mesma coisa direto na conexão, por fora do controle de transação do driver.
			_, err := s.conn.ExecContext(ctx, "INSERT INTO customers (id, name) VALUES (9996, 'outside the driver tx')")
			t.Logf("insert on the raw connection -> %v", err)
		}
		if fn := os.Getenv("RACKY_DB_TEST_ORACLE_AUTONOMOUS"); engine == "oracle" && fn != "" {
			// Uma transação autônoma escapa da transação somente-leitura; o que a segura é a sessão não deixar código
			// guardado confirmar (sessionSetup). A variável dá o nome de uma função sem argumentos assim:
			//   CREATE FUNCTION f RETURN NUMBER IS PRAGMA AUTONOMOUS_TRANSACTION;
			//   BEGIN INSERT INTO customers (id, name) VALUES (9997, 'autonomous'); COMMIT; RETURN 1; END;
			var one any
			err := s.tx.QueryRowContext(ctx, "SELECT "+fn+" FROM dual").Scan(&one)
			t.Logf("SELECT %s FROM dual -> %v", fn, err)
			if err == nil || !strings.Contains(err.Error(), "ORA-00034") {
				t.Errorf("stored code must not be able to commit in a helper session: %v", err)
			}
		}
		s.close()

		check := liveSession(t, ctx, engine, dsn)
		defer check.close()
		var left int
		if err := check.tx.QueryRowContext(ctx, "SELECT COUNT(*) FROM customers WHERE id IN (9996, 9997, 9998)").Scan(&left); err != nil {
			t.Fatal(err)
		}
		if left != 0 {
			t.Fatalf("%d row(s) written inside a helper session survived it", left)
		}
	})
}

// A página sem ordem pedida usa o índice único que o catálogo real devolve, e uma view diz que não tem ordem estável.
func TestLivePageOrderComesFromTheCatalog(t *testing.T) {
	liveEngines(t, func(t *testing.T, engine, dsn string) {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		s := liveSession(t, ctx, engine, dsn)
		defer s.close()
		table := "customers"
		if engine == "oracle" {
			table = "CUSTOMERS" // o helper põe o nome entre aspas, e no Oracle o nome guardado é maiúsculo
		}
		resp := Execute(ctx, s, &Request{Op: "rows", Table: table, Schema: os.Getenv("RACKY_DB_TEST_SCHEMA"), Limit: 2})
		if !resp.OK || resp.Result == nil {
			t.Fatalf("rows: %+v", resp.Error)
		}
		t.Logf("orderedBy=%v unstableOrder=%v", resp.Result.OrderedBy, resp.Result.UnstableOrder)
		if len(resp.Result.OrderedBy) == 0 || resp.Result.UnstableOrder {
			t.Errorf("a table with a primary key must get a stable order: %+v", resp.Result)
		}
	})
}
