package main

import (
	"context"
	"database/sql"
	"fmt"
	"strings"
)

// dialect holds everything that differs between the three engines: quoting, placeholders, catalog queries, paging.
type dialect string

const (
	mysqlDialect     dialect = "mysql"
	sqlServerDialect dialect = "sqlserver"
	oracleDialect    dialect = "oracle"
)

type querier interface {
	QueryContext(ctx context.Context, query string, args ...any) (*sql.Rows, error)
}

func (d dialect) quote(name string) string {
	switch d {
	case mysqlDialect:
		return "`" + strings.ReplaceAll(name, "`", "``") + "`"
	case sqlServerDialect:
		return "[" + strings.ReplaceAll(name, "]", "]]") + "]"
	default:
		return `"` + strings.ReplaceAll(name, `"`, `""`) + `"`
	}
}

func (d dialect) qualified(schema, table string) string {
	if schema == "" {
		return d.quote(table)
	}
	return d.quote(schema) + "." + d.quote(table)
}

// ph is the placeholder for the i-th argument (1-based).
func (d dialect) ph(i int) string {
	switch d {
	case sqlServerDialect:
		return fmt.Sprintf("@p%d", i)
	case oracleDialect:
		return fmt.Sprintf(":%d", i)
	default:
		return "?"
	}
}

func (d dialect) pingSQL() string {
	if d == oracleDialect {
		return "SELECT 1 FROM dual"
	}
	return "SELECT 1"
}

// page descreve uma página de uma tabela: de onde, em que ordem e qual janela. pageSQL só monta o texto a partir dela.
type page struct {
	schema, table string
	order         []string // colunas que ordenam, na ordem (do pedido, ou a chave única que o helper achou)
	rowid         bool     // Oracle: ordenar pelo ROWID (tabela sem chave única)
	chosen        bool     // a ordem foi escolhida pelo helper, não veio no pedido
	limit, offset int
	// Paginação por chave: seek é "after", "before" ou "last" (vazio = pular offset linhas) e cursor são os valores da
	// chave da linha vizinha, um por coluna de order. Com seek o offset não entra no SQL: o servidor vai direto ao ponto
	// do índice em vez de ler e jogar fora tudo o que vem antes.
	seek   string
	cursor []any
}

// stable: a página tem uma ordem que não muda entre uma leitura e outra.
func (p page) stable() bool { return len(p.order) > 0 || p.rowid }

// keyset: a página é lida pela chave, não pelo offset.
func (p page) keyset() bool { return p.seek != "" }

// backwards: a leitura vem de trás para a frente (quem lê desvira as linhas antes de responder).
func (p page) backwards() bool { return p.seek == seekBefore || p.seek == seekLast }

// orderedBy é o que a resposta conta ao app.
func (p page) orderedBy() []string {
	if p.rowid {
		return []string{"ROWID"}
	}
	return p.order
}

// pageSQL lê uma página, pedindo uma linha a mais que limit para quem chama saber que havia mais. Os valores do cursor
// vão como parâmetros, nunca no texto.
func (d dialect) pageSQL(p page) (string, []any) {
	where, args := d.whereClause(p)
	offset := p.offset
	if p.keyset() {
		offset = 0
	}
	return "SELECT * FROM " + d.qualified(p.schema, p.table) + where + d.orderClause(p) + d.windowClause(p.limit+1, offset), args
}

// whereClause é "(chave) > (última linha)" por extenso, que os três servidores entendem (a comparação de tuplas não
// existe no SQL Server nem no Oracle, e o MySQL não a usa para entrar no índice):
//
//	a > x                                      uma coluna
//	a >= x AND (a > x OR (a = x AND b > y))    duas; e assim por diante
//
// O limite simples na primeira coluna vem na frente porque é ele que deixa o servidor entrar no índice no ponto certo;
// o OR sozinho nem todo otimizador transforma em faixa.
func (d dialect) whereClause(p page) (string, []any) {
	if (p.seek != seekAfter && p.seek != seekBefore) || len(p.order) == 0 || len(p.cursor) != len(p.order) {
		return "", nil
	}
	op := ">"
	if p.seek == seekBefore {
		op = "<"
	}
	var args []any
	bind := func(v any) string { // os marcadores são numerados na ordem em que aparecem no texto
		args = append(args, v)
		return d.ph(len(args))
	}
	prefix := ""
	if len(p.order) > 1 {
		prefix = d.quote(p.order[0]) + " " + op + "= " + bind(p.cursor[0]) + " AND "
	}
	var compare func(i int) string
	compare = func(i int) string {
		col := d.quote(p.order[i])
		strict := col + " " + op + " " + bind(p.cursor[i])
		if i == len(p.order)-1 {
			return strict
		}
		equal := col + " = " + bind(p.cursor[i])
		return "(" + strict + " OR (" + equal + " AND " + compare(i+1) + "))"
	}
	return " WHERE " + prefix + compare(0), args
}

func (d dialect) orderClause(p page) string {
	var terms []string
	for _, c := range p.order {
		terms = append(terms, d.quote(c))
	}
	if p.rowid && d == oracleDialect {
		terms = []string{"ROWID"}
	}
	if len(terms) == 0 {
		if d == sqlServerDialect {
			return " ORDER BY (SELECT NULL)" // OFFSET/FETCH exige um ORDER BY; este não ordena nada
		}
		return ""
	}
	if p.backwards() {
		for i := range terms {
			terms[i] += " DESC"
		}
	}
	return " ORDER BY " + strings.Join(terms, ", ")
}

func (d dialect) windowClause(rows, offset int) string {
	if d == mysqlDialect {
		return fmt.Sprintf(" LIMIT %d OFFSET %d", rows, offset)
	}
	return fmt.Sprintf(" OFFSET %d ROWS FETCH NEXT %d ROWS ONLY", offset, rows)
}

// cappedCountSQL conta no máximo max linhas: o custo fica limitado mesmo numa tabela enorme sem estatística.
func (d dialect) cappedCountSQL(schema, table string, max int) string {
	from := d.qualified(schema, table)
	switch d {
	case mysqlDialect:
		return fmt.Sprintf("SELECT COUNT(*) FROM (SELECT 1 FROM %s LIMIT %d) AS racky_count", from, max)
	case sqlServerDialect:
		return fmt.Sprintf("SELECT COUNT(*) FROM (SELECT TOP (%d) 1 AS racky_one FROM %s) AS racky_count", max, from)
	default:
		return fmt.Sprintf("SELECT COUNT(*) FROM (SELECT 1 FROM %s WHERE ROWNUM <= %d)", from, max)
	}
}

var oracleSystemOwners = `'SYS','SYSTEM','XDB','CTXSYS','MDSYS','ORDSYS','ORDDATA','ORDPLUGINS','OUTLN','DBSNMP','APPQOSSYS','AUDSYS',` +
	`'GSMADMIN_INTERNAL','GSMCATUSER','GSMUSER','LBACSYS','DVSYS','DVF','OJVMSYS','WMSYS','OLAPSYS','SI_INFORMTN_SCHEMA','ORACLE_OCM',` +
	`'REMOTE_SCHEDULER_AGENT','DIP','ANONYMOUS','XS$NULL','GGSYS','DBSFWUSER','SYSBACKUP','SYSDG','SYSKM','SYSRAC','PUBLIC',` +
	`'MDDATA','FLOWS_FILES','EXFSYS','SPATIAL_CSW_ADMIN_USR','SPATIAL_WFS_ADMIN_USR','DGPDB_INT','SYS$UMF'`

// catalog lists schemas and their tables and views with estimated rows (from the engine's own statistics, so it stays cheap).
func (d dialect) catalog(ctx context.Context, q querier) ([]Schema, error) {
	var schemaSQL, tableSQL string
	switch d {
	case mysqlDialect:
		schemaSQL = `SELECT schema_name FROM information_schema.schemata
			WHERE schema_name NOT IN ('mysql','information_schema','performance_schema','sys') ORDER BY schema_name`
		tableSQL = `SELECT table_schema, table_name, table_type, table_rows FROM information_schema.tables
			WHERE table_schema NOT IN ('mysql','information_schema','performance_schema','sys') ORDER BY table_schema, table_name`
	case sqlServerDialect:
		schemaSQL = `SELECT name FROM sys.schemas WHERE name NOT IN ('sys','INFORMATION_SCHEMA','guest') AND name NOT LIKE 'db[_]%' ORDER BY (CASE WHEN name = 'dbo' THEN 0 ELSE 1 END), name`
		tableSQL = `SELECT s.name, o.name, o.type,
				(SELECT SUM(p.rows) FROM sys.partitions p WHERE p.object_id = o.object_id AND p.index_id IN (0, 1))
			FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id
			WHERE o.type IN ('U', 'V') AND o.is_ms_shipped = 0 ORDER BY s.name, o.name`
	default:
		schemaSQL = `SELECT USER FROM dual UNION SELECT DISTINCT owner FROM all_tables WHERE owner NOT IN (` + oracleSystemOwners + `) AND owner NOT LIKE 'APEX\_%' ESCAPE '\'
			UNION SELECT DISTINCT owner FROM all_views WHERE owner NOT IN (` + oracleSystemOwners + `) AND owner NOT LIKE 'APEX\_%' ESCAPE '\'`
		tableSQL = `SELECT owner, table_name, 'TABLE', num_rows FROM all_tables
				WHERE owner NOT IN (` + oracleSystemOwners + `) AND owner NOT LIKE 'APEX\_%' ESCAPE '\' AND dropped = 'NO' AND table_name NOT LIKE 'BIN$%'
			UNION ALL SELECT owner, view_name, 'VIEW', NULL FROM all_views
				WHERE owner NOT IN (` + oracleSystemOwners + `) AND owner NOT LIKE 'APEX\_%' ESCAPE '\'
			ORDER BY 1, 2`
	}
	names, err := stringColumn(ctx, q, schemaSQL)
	if err != nil {
		return nil, err
	}
	rows, err := q.QueryContext(ctx, tableSQL)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	bySchema := map[string][]Table{}
	for rows.Next() {
		var schema, name, kind string
		var est sql.NullInt64
		var estAny any
		if err := rows.Scan(&schema, &name, &kind, &estAny); err != nil {
			return nil, err
		}
		est = toNullInt(estAny)
		t := Table{Name: name, IsView: kind == "VIEW" || kind == "V"}
		if !t.IsView && est.Valid && est.Int64 >= 0 {
			v := est.Int64
			t.EstimatedRows = &v
		}
		bySchema[schema] = append(bySchema[schema], t)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	seen := map[string]bool{}
	var out []Schema
	if d == oracleDialect { // the connected user first, then the rest alphabetically
		current, _ := stringColumn(ctx, q, "SELECT USER FROM dual")
		sortFirst(names, current)
	}
	for _, n := range names {
		if seen[n] {
			continue
		}
		seen[n] = true
		out = append(out, Schema{Name: n, Tables: orEmpty(bySchema[n])})
	}
	for n, t := range bySchema { // a table in a schema the schema query did not list
		if !seen[n] {
			out = append(out, Schema{Name: n, Tables: t})
		}
	}
	return out, nil
}

func orEmpty(t []Table) []Table {
	if t == nil {
		return []Table{}
	}
	return t
}

func sortFirst(names []string, first []string) {
	if len(first) == 0 {
		return
	}
	for i, n := range names {
		if n == first[0] {
			names[0], names[i] = names[i], names[0]
			return
		}
	}
}

func stringColumn(ctx context.Context, q querier, query string, args ...any) ([]string, error) {
	rows, err := q.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []string
	for rows.Next() {
		var v sql.NullString
		if err := rows.Scan(&v); err != nil {
			return nil, err
		}
		out = append(out, v.String)
	}
	return out, rows.Err()
}

func toNullInt(v any) sql.NullInt64 {
	switch x := v.(type) {
	case nil:
		return sql.NullInt64{}
	case int64:
		return sql.NullInt64{Int64: x, Valid: true}
	case int32:
		return sql.NullInt64{Int64: int64(x), Valid: true}
	case uint64:
		return sql.NullInt64{Int64: int64(x), Valid: true}
	case int:
		return sql.NullInt64{Int64: int64(x), Valid: true}
	case float64:
		return sql.NullInt64{Int64: int64(x), Valid: true}
	case []byte:
		var n int64
		if _, err := fmt.Sscan(string(x), &n); err == nil {
			return sql.NullInt64{Int64: n, Valid: true}
		}
	case string:
		var n int64
		if _, err := fmt.Sscan(x, &n); err == nil {
			return sql.NullInt64{Int64: n, Valid: true}
		}
	}
	return sql.NullInt64{}
}

// columns lists a table's columns in order, with a short type, nullability and primary-key membership.
func (d dialect) columns(ctx context.Context, q querier, schema, table string) ([]Column, error) {
	var query string
	switch d {
	case mysqlDialect:
		query = `SELECT column_name, column_type, is_nullable, column_key FROM information_schema.columns
			WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position`
	case sqlServerDialect:
		query = `SELECT column_name, data_type, is_nullable, character_maximum_length, numeric_precision, numeric_scale
			FROM information_schema.columns WHERE table_schema = @p1 AND table_name = @p2 ORDER BY ordinal_position`
	default:
		query = `SELECT column_name, data_type, nullable, data_length, data_precision, data_scale, char_length
			FROM all_tab_columns WHERE owner = :1 AND table_name = :2 ORDER BY column_id`
	}
	rows, err := q.QueryContext(ctx, query, schema, table)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Column
	for rows.Next() {
		vals := make([]any, 7)
		ptrs := make([]any, 7)
		for i := range vals {
			ptrs[i] = &vals[i]
		}
		n := map[dialect]int{mysqlDialect: 4, sqlServerDialect: 6, oracleDialect: 7}[d]
		if err := rows.Scan(ptrs[:n]...); err != nil {
			return nil, err
		}
		c := Column{Name: text(vals[0])}
		nullable := strings.ToUpper(text(vals[2]))
		c.Nullable = nullable == "YES" || nullable == "Y"
		switch d {
		case mysqlDialect:
			c.Type = text(vals[1])
			c.IsKey = text(vals[3]) == "PRI"
		case sqlServerDialect:
			c.Type = sqlServerType(text(vals[1]), toNullInt(vals[3]), toNullInt(vals[4]), toNullInt(vals[5]))
		default:
			c.Type = oracleType(text(vals[1]), toNullInt(vals[3]), toNullInt(vals[4]), toNullInt(vals[5]), toNullInt(vals[6]))
		}
		out = append(out, c)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	rows.Close()
	if d != mysqlDialect && len(out) > 0 {
		keys, err := d.keyColumns(ctx, q, schema, table)
		if err == nil { // the key marks are a nicety: a catalog that refuses this read still lists the columns
			for i := range out {
				out[i].IsKey = keys[out[i].Name]
			}
		}
	}
	return out, nil
}

func (d dialect) keyColumns(ctx context.Context, q querier, schema, table string) (map[string]bool, error) {
	var query string
	if d == sqlServerDialect {
		query = `SELECT k.column_name FROM information_schema.table_constraints tc
			JOIN information_schema.key_column_usage k ON k.constraint_name = tc.constraint_name AND k.constraint_schema = tc.constraint_schema
			WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = @p1 AND tc.table_name = @p2`
	} else {
		query = `SELECT cc.column_name FROM all_constraints c JOIN all_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
			WHERE c.constraint_type = 'P' AND c.owner = :1 AND c.table_name = :2`
	}
	names, err := stringColumn(ctx, q, query, schema, table)
	if err != nil {
		return nil, err
	}
	out := map[string]bool{}
	for _, n := range names {
		out[n] = true
	}
	return out, nil
}

func sqlServerType(base string, length, precision, scale sql.NullInt64) string {
	switch strings.ToLower(base) {
	case "char", "varchar", "nchar", "nvarchar", "binary", "varbinary":
		if length.Valid {
			if length.Int64 < 0 {
				return base + "(max)"
			}
			return fmt.Sprintf("%s(%d)", base, length.Int64)
		}
	case "decimal", "numeric":
		if precision.Valid {
			return fmt.Sprintf("%s(%d,%d)", base, precision.Int64, scale.Int64)
		}
	}
	return base
}

func oracleType(base string, length, precision, scale, charLength sql.NullInt64) string {
	switch strings.ToUpper(base) {
	case "VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR":
		if charLength.Valid && charLength.Int64 > 0 {
			return fmt.Sprintf("%s(%d)", base, charLength.Int64)
		}
	case "RAW":
		if length.Valid {
			return fmt.Sprintf("RAW(%d)", length.Int64)
		}
	case "NUMBER":
		if precision.Valid {
			if scale.Valid && scale.Int64 != 0 {
				return fmt.Sprintf("NUMBER(%d,%d)", precision.Int64, scale.Int64)
			}
			return fmt.Sprintf("NUMBER(%d)", precision.Int64)
		}
	}
	return base
}

// tableInfo é o que o catálogo sabe de um objeto: se é tabela ou view e a estimativa de linhas do próprio servidor.
type tableInfo struct {
	kind     string // "table", "view" ou "" (não achou: sinônimo, sem permissão no catálogo)
	estimate *int64 // nil em views e em tabelas nunca analisadas
}

func (d dialect) tableInfo(ctx context.Context, q querier, schema, table string) tableInfo {
	var query string
	var args []any
	switch d {
	case mysqlDialect:
		query, args = `SELECT table_type, table_rows FROM information_schema.tables WHERE table_schema = ? AND table_name = ?`, []any{schema, table}
		if schema == "" { // sem esquema no pedido: o banco da conexão
			query, args = `SELECT table_type, table_rows FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = ?`, []any{table}
		}
	case sqlServerDialect:
		query, args = `SELECT o.type, (SELECT SUM(p.rows) FROM sys.partitions p WHERE p.object_id = o.object_id AND p.index_id IN (0, 1))
			FROM sys.objects o WHERE o.object_id = OBJECT_ID(@p1)`, []any{d.qualified(schema, table)}
	default:
		query, args = `SELECT 'TABLE', num_rows FROM all_tables WHERE owner = :1 AND table_name = :2
			UNION ALL SELECT 'VIEW', NULL FROM all_views WHERE owner = :3 AND view_name = :4`, []any{schema, table, schema, table}
	}
	var info tableInfo
	rows, err := q.QueryContext(ctx, query, args...)
	if err != nil {
		return info
	}
	defer rows.Close()
	if rows.Next() {
		var kind, est any
		if rows.Scan(&kind, &est) == nil {
			switch strings.ToUpper(strings.TrimSpace(text(kind))) {
			case "BASE TABLE", "TABLE", "U":
				info.kind = "table"
				if n := toNullInt(est); n.Valid && n.Int64 >= 0 {
					info.estimate = &n.Int64
				}
			case "VIEW", "SYSTEM VIEW", "V":
				info.kind = "view"
			}
		}
	}
	return info
}

// uniqueKey acha as colunas de um índice único que ordenam a tabela sem empate: a chave primária, ou o primeiro índice
// único cujas colunas não aceitam NULL (no SQL Server um índice único aceita um só NULL, então serve como está). É uma
// ordem barata, porque o índice já existe. Devolve nil quando não há (view, tabela sem índice único) ou o catálogo
// não respondeu.
func (d dialect) uniqueKey(ctx context.Context, q querier, schema, table string) []string {
	var query string
	var args []any
	// Colunas: nome do índice, nome da coluna, "a coluna serve" (1/0), na ordem das colunas dentro de cada índice.
	switch d {
	case mysqlDialect:
		query, args = `SELECT index_name, column_name, CASE WHEN column_name IS NOT NULL AND sub_part IS NULL AND COALESCE(nullable, '') <> 'YES' THEN 1 ELSE 0 END
			FROM information_schema.statistics
			WHERE table_schema = ? AND table_name = ? AND non_unique = 0
			ORDER BY CASE WHEN index_name = 'PRIMARY' THEN 0 ELSE 1 END, index_name, seq_in_index`, []any{schema, table}
	case sqlServerDialect:
		query, args = `SELECT CAST(i.index_id AS varchar(12)), c.name, 1
			FROM sys.indexes i
			JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
			JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
			WHERE i.object_id = OBJECT_ID(@p1) AND i.is_unique = 1 AND i.is_disabled = 0 AND i.is_hypothetical = 0 AND i.has_filter = 0 AND ic.is_included_column = 0
			ORDER BY CASE WHEN i.is_primary_key = 1 THEN 0 ELSE 1 END, i.index_id, ic.key_ordinal`, []any{d.qualified(schema, table)}
	default:
		query, args = `SELECT i.index_name, ic.column_name, CASE WHEN tc.nullable = 'N' THEN 1 ELSE 0 END
			FROM all_indexes i
			JOIN all_ind_columns ic ON ic.index_owner = i.owner AND ic.index_name = i.index_name
			LEFT JOIN all_tab_columns tc ON tc.owner = i.table_owner AND tc.table_name = i.table_name AND tc.column_name = ic.column_name
			WHERE i.table_owner = :1 AND i.table_name = :2 AND i.uniqueness = 'UNIQUE'
			ORDER BY i.index_name, ic.column_position`, []any{schema, table}
	}
	rows, err := q.QueryContext(ctx, query, args...)
	if err != nil {
		return nil
	}
	defer rows.Close()
	type index struct {
		name    string
		columns []string
		usable  bool
	}
	var indexes []*index
	for rows.Next() {
		var name, column, ok any
		if err := rows.Scan(&name, &column, &ok); err != nil {
			return nil
		}
		if len(indexes) == 0 || indexes[len(indexes)-1].name != text(name) {
			indexes = append(indexes, &index{name: text(name), usable: true})
		}
		ix := indexes[len(indexes)-1]
		ix.columns = append(ix.columns, text(column))
		if n := toNullInt(ok); !n.Valid || n.Int64 != 1 || text(column) == "" {
			ix.usable = false
		}
	}
	if rows.Err() != nil {
		return nil
	}
	for _, ix := range indexes {
		if ix.usable && len(ix.columns) > 0 {
			return ix.columns
		}
	}
	return nil
}

// text is a catalog cell (string or bytes depending on the driver) as a string.
func text(v any) string {
	switch x := v.(type) {
	case nil:
		return ""
	case string:
		return x
	case []byte:
		return string(x)
	}
	return fmt.Sprint(v)
}
