package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/signal"
	"syscall"
	"time"
)

func main() {
	// stdout carries exactly one JSON document; nothing else is ever printed (and never the request).
	out := json.NewEncoder(os.Stdout)
	req, err := ParseRequest(os.Stdin)
	if err != nil {
		_ = out.Encode(fail(err))
		os.Exit(0)
	}
	deadline := time.Duration(req.TimeoutSeconds * float64(time.Second))
	// O app encerra o helper com SIGTERM quando o usuário para uma consulta (ou desiste da leitura). Em vez de morrer na hora
	// e deixar o comando rodando no servidor, o helper cancela o contexto: o driver avisa o servidor (o "attention" do SQL
	// Server, o "break" do Oracle) e, no MySQL/MariaDB, `run` manda um KILL QUERY por outra conexão. O app manda SIGKILL um
	// segundo depois, se ainda for preciso.
	signalled, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()
	ctx, cancel := context.WithTimeout(signalled, deadline)
	defer cancel()
	// Some drivers ignore a cancelled context while blocked on the socket: this timer ends the process regardless.
	watchdog := time.AfterFunc(deadline+2*time.Second, func() {
		_ = out.Encode(Response{Error: &ErrorBody{Kind: KindTimeout, Message: "The server did not answer in time."}})
		os.Exit(0)
	})
	defer watchdog.Stop()
	_ = out.Encode(run(ctx, req))
}

func run(ctx context.Context, req *Request) Response {
	t, err := ParseDSN(req.Engine, req.Dsn)
	if err != nil {
		return fail(err)
	}
	s, err := openSession(ctx, dialect(req.Engine), t)
	if err != nil {
		return fail(err, t.secrets...)
	}
	defer s.close()
	resp := Execute(ctx, s, req)
	// Parado pelo app (contexto cancelado), não pelo prazo (esse o próprio servidor aplica).
	if s.d == mysqlDialect && s.id != 0 && errors.Is(ctx.Err(), context.Canceled) {
		stopOnServer(t, s.id)
	}
	if resp.Error != nil {
		resp.Error.Message = scrub(resp.Error.Message, t.secrets...)
	}
	return resp
}
