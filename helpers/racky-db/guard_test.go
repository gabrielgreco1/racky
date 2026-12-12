package main

import (
	"strings"
	"testing"
)

// Cada caso tem um nome (a classe de contorno ou de leitura legítima) e o comando.
type guardCase struct{ name, sql string }

func expectRefused(t *testing.T, engine string, mode lexMode, cases []guardCase) {
	t.Helper()
	for _, c := range cases {
		if err := checkReadOnly(engine, c.sql, mode); err == nil {
			t.Errorf("%s / %s: %q should be refused", engine, c.name, c.sql)
		} else if oe, ok := err.(*opError); !ok || oe.Kind != KindInvalid {
			t.Errorf("%s / %s: refusal must be kind invalid, got %#v", engine, c.name, err)
		} else {
			t.Logf("%s / %s: %s", engine, c.name, oe.Msg) // com -v: o motivo de cada recusa
		}
	}
}

func expectAllowed(t *testing.T, engine string, mode lexMode, cases []guardCase) {
	t.Helper()
	for _, c := range cases {
		if err := checkReadOnly(engine, c.sql, mode); err != nil {
			t.Errorf("%s / %s: %q should pass: %v", engine, c.name, c.sql, err)
		}
	}
}

// MARK: MySQL / MariaDB

func TestGuardMySQLRefuses(t *testing.T) {
	expectRefused(t, "mysql", lexMode{}, []guardCase{
		// Os três contornos da revisão: o servidor executa o conteúdo de /*! … */.
		{"executable comment hides INTO OUTFILE", "SELECT 1 /*! INTO OUTFILE '/var/lib/mysql-files/x' */"},
		{"executable comment hides LOAD_FILE", "SELECT /*! LOAD_FILE('/etc/passwd') */"},
		{"executable comments turn the read into SET PERSIST", "/*! SET PERSIST max_connections = ( */ SELECT 1 /*! ) */"},
		{"versioned executable comment, SET GLOBAL", "/*!50000 SET GLOBAL read_only = ( */ SELECT 0 /*! ) */"},
		{"MariaDB executable comment", "SELECT 1 /*M! INTO OUTFILE '/tmp/x' */"},
		{"MariaDB versioned executable comment", "/*M!100100 SELECT */ 1"},
		{"executable comment with nothing dangerous", "SELECT /*!80000 1 */"},
		{"plain comment closed early, then code", "select 1 /* /* */ into outfile '/tmp/x' /* */"},
		{"ambiguous comment opener", "select 1 /*/ into outfile '/tmp/x' /*/"},
		{"comment never closed", "select 1 /* into outfile '/tmp/x'"},

		// "--" sem espaço depois não é comentário no MySQL: o resto da linha é código.
		{"double minus is not a comment", "SELECT 1--1 INTO OUTFILE '/tmp/x'"},
		{"double minus glued to a word", "select 5 --load_file('/etc/passwd')\n, load_file('/etc/passwd')"},
		{"lone CR inside a -- comment", "select 1 -- x\rinto outfile '/tmp/x'"},
		{"lone CR inside a # comment", "select 1 # x\rfor update"},
		{"unicode line separator inside a comment", "select 1 -- x\u2028into outfile '/tmp/x'"},
		{"NUL ends a comment in the server", "select 1 -- x\x00\ninto outfile '/tmp/x'"},
		{"control character", "select 1\x0b into outfile '/tmp/x'"},

		// Arquivos do servidor.
		{"INTO OUTFILE", "select * from t into outfile '/tmp/x'"},
		{"INTO DUMPFILE", "select 1 into dumpfile '/tmp/x'"},
		{"INTO variable", "select 1 into @a"},
		{"INTO glued to the variable", "SELECT 1 INTO@a"},
		{"TABLE … INTO OUTFILE", "table t into outfile '/tmp/x'"},
		{"parenthesized SELECT INTO OUTFILE", "(select 1) into outfile '/tmp/x'"},
		{"LOAD_FILE", "select load_file('/etc/passwd')"},
		{"LOAD_FILE with a comment before the parenthesis", "SELECT LOAD_FILE/**/('/etc/passwd')"},
		{"LOAD_FILE with space before the parenthesis", "select load_file  ('/etc/passwd')"},
		{"LOAD_FILE in backticks", "SELECT `load_file`('/etc/passwd')"},
		{"LOAD_FILE in a subquery", "select * from t where a = (select load_file(0x2f6574632f706173737764))"},
		{"LOAD_FILE in SHOW … WHERE", "show tables where load_file('/etc/passwd') is not null"},

		// Travas e sequências.
		{"FOR UPDATE", "select * from t for update"},
		{"FOR SHARE", "select * from t for share"},
		{"LOCK IN SHARE MODE", "select * from t lock in share mode"},
		{"named lock", "select get_lock('x', 10)"},
		{"release all locks", "select release_all_locks()"},
		{"MariaDB sequence NEXTVAL", "select nextval(s)"},
		{"MariaDB sequence NEXT VALUE FOR", "select next value for s"},
		{"MariaDB sequence SETVAL", "select setval(s, 10)"},

		// Funções que mudam o servidor ou saem dele.
		{"shell UDF", "select sys_exec('id')"},
		{"keyring", "select keyring_key_remove('k')"},
		{"audit log", "select audit_log_filter_flush()"},
		{"group replication", "select group_replication_set_as_primary('x')"},
		{"replication failover", "select asynchronous_connection_failover_delete_source('c','h',3306,'')"},
		{"Spider runs SQL elsewhere", "select spider_direct_sql('delete from t', '', 'srv \"s\"')"},
		{"benchmark", "select benchmark(1000000000, sha1('a'))"},
		{"replication wait", "select master_pos_wait('f', 4)"},

		// Dicas do otimizador que mexem na sessão.
		{"SET_VAR hint lifts the time limit", "select /*+ SET_VAR(max_execution_time=0) */ sleep(1000)"},
		{"SET_VAR hint changes sql_mode", "select /*+ set_var(sql_mode='NO_BACKSLASH_ESCAPES') */ 1"},
		{"RESOURCE_GROUP hint", "select /*+ RESOURCE_GROUP(x) */ 1"},

		// Um comando só, e de leitura.
		{"stacked statement", "select 1; drop table t"},
		{"stacked without space", "select 1;delete from t"},
		{"stacked after a comment", "select 1; /* c */ select 2"},
		{"leading semicolon", "; select 1"},
		{"WITH … DELETE", "with c as (select 1 a) delete from t where a in (select a from c)"},
		{"WITH … UPDATE", "with c as (select 1 a) update t, c set t.a = c.a"},
		{"EXPLAIN ANALYZE runs the statement", "explain analyze delete from t"},
		{"EXPLAIN of a write", "explain insert into t values (1)"},
		{"EXPLAIN REPLACE", "explain replace into t values (1)"},
		{"INSERT", "insert into t values (1)"},
		{"UPDATE", "UPDATE t SET a=1"},
		{"DELETE", "delete from t"},
		{"REPLACE", "replace into t values (1)"},
		{"DROP", "drop table t"},
		{"CREATE", "create table x (a int)"},
		{"TRUNCATE", "truncate t"},
		{"CALL", "call p()"},
		{"DO", "do sleep(1)"},
		{"SET", "set @a = 1"},
		{"SET GLOBAL", "set global read_only = 0"},
		{"HANDLER", "handler t open"},
		{"PREPARE", "prepare s from 'drop table t'"},
		{"EXECUTE", "execute s"},
		{"LOAD DATA", "load data infile '/tmp/x' into table t"},
		{"LOCK TABLES", "lock tables t write"},
		{"FLUSH", "flush tables"},
		{"KILL", "kill 5"},
		{"USE", "use mysql"},
		{"BEGIN", "begin"},
		{"COMMIT", "commit"},
		{"START TRANSACTION", "start transaction read write"},
		{"GRANT", "grant all on *.* to 'u'@'h'"},
		{"ANALYZE (MariaDB runs the statement)", "analyze delete from t"},
		{"INSTALL PLUGIN", "install plugin x soname 'x.so'"},
		{"starts with a string", "'select' 1"},
		{"starts with punctuation", "+ select 1"},
		{"empty", ""},
		{"blank", "   "},
		{"only a comment", "-- only a comment"},

		// Aspas: sem fechar é recusa, e uma crase fora de lugar não esconde nada.
		{"string never closed", "select 'abc; drop table t"},
		{"double-quoted string never closed", `select "abc`},
		{"backtick never closed", "select `abc"},
		{"backslash escapes the closing quote", `select 'a\', load_file('/etc/passwd') -- x`},

		// Caracteres fora do ASCII fora de aspas.
		{"no-break space as separator", "select 1\u00a0into\u00a0outfile '/tmp/x'"},
		{"ideographic space", "select\u3000load_file('/etc/passwd')"},
		{"zero-width space inside a name", "select load\u200b_file('/etc/passwd')"},
		{"full-width letters", "select ｌoad_file('/etc/passwd')"},
		{"letter variants a normalizing server would read as ASCII", "select 1 ⅰnto outfile '/tmp/x'"},
		{"mathematical alphabet", "select 1 𝐢nto outfile '/tmp/x'"},
		{"deny word glued to an accented letter (one-byte charset would split it)", "select xàload_file('/etc/passwd')"},
		{"keyword glued to an accented letter", "select 1 fromàinto outfile '/tmp/x'"},
		{"invalid UTF-8", "select 1 \xff into outfile '/tmp/x'"},
	})
}

func TestGuardMySQLAllows(t *testing.T) {
	expectAllowed(t, "mysql", lexMode{}, []guardCase{
		{"select", "select * from t"},
		{"trailing semicolon", "  SELECT 1;"},
		{"trailing semicolons and space", "SELECT 1 ; ; \n"},
		{"CTE", "WITH a AS (SELECT 1) SELECT * FROM a"},
		{"recursive CTE", "with recursive n as (select 1 x union all select x + 1 from n where x < 5) select * from n"},
		{"window function", "select id, row_number() over (partition by a order by b desc) rn, sum(c) over w from t window w as (order by d)"},
		{"SHOW", "show tables"},
		{"SHOW CREATE TABLE", "show create table t"},
		{"SHOW FULL COLUMNS", "show full columns from t like 'a%'"},
		{"SHOW VARIABLES", "show variables like 'max%'"},
		{"SHOW INDEX", "show index from t"},
		{"SHOW GRANTS", "show grants for 'u'@'h'"},
		{"DESCRIBE", "DESCRIBE users"},
		{"DESC with a column", "desc users name"},
		{"EXPLAIN", "explain select 1"},
		{"EXPLAIN FORMAT", "explain format=json select * from t where a = 1"},
		{"EXPLAIN ANALYZE of a read", "explain analyze select * from t"},
		{"EXPLAIN of INSERT() and REPLACE() functions", "explain select insert('abc', 1, 1, 'z'), replace(a, 'x', 'y') from t"},
		{"TABLE", "table t order by a limit 5"},
		{"VALUES", "values row(1, 2), row(3, 4)"},
		{"parenthesized union", "(select 1) union all (select 2) order by 1"},
		{"subquery, join, group", "select a.id, count(*) from a join b on b.a_id = a.id where a.id in (select id from c) group by a.id having count(*) > 1 order by 2 desc limit 10 offset 20"},

		// Comentários comuns.
		{"line comment hides nothing that runs", "select 1 -- ; drop table x"},
		{"line comment then more query", "select 1 -- note\n from t"},
		{"leading line comment", "-- total by day\nselect 1"},
		{"hash comment", "select 1 # delete"},
		{"leading hash comment", "# c\nselect 1"},
		{"block comment with a semicolon", "select /* ; */ 1"},
		{"block comments everywhere", "/* a */ select /* b */ 1 /* c */"},
		{"multi-line block comment", "select 1 /* first line\n second line */ from dual"},
		{"deny words inside a comment", "select 1 /* into outfile load_file for update */"},
		{"comment right before a star", "select 2 /* two */* 3"},
		{"trailing comment after semicolon", "SELECT 1;  -- trailing comment"},
		{"Windows line endings", "select 1 -- c\r\nfrom t\r\n"},
		{"comment ends at end of input", "select 1 --"},
		{"accents inside a comment", "select 1 -- seleção de preços\nfrom t"},
		{"optimizer hint", "select /*+ MAX_EXECUTION_TIME(1000) */ * from t"},
		{"index hint", "select /*+ NO_INDEX_MERGE(t) BKA(t) */ 1 from t"},
		{"double minus is arithmetic", "select 5--1"},

		// Textos com palavras proibidas dentro.
		{"semicolon in a string", "select 'a;b' from t"},
		{"deny words in strings", `select 'INTO OUTFILE', "load_file('/etc/passwd')", 'delete from t; drop table t' from t`},
		{"executable-comment text in a string", "select * from t where note like '%/*! x */%'"},
		{"comment markers in strings", "select '-- not a comment', '# neither', '/* nor this'"},
		{"doubled quote", "select 'it''s' from t"},
		{"backslash-escaped quote", `select 'it\'s; ok' from t`},
		{"backslash-escaped double quote", `select "it\"s; ok"`},
		{"backslash at the end of a string", `select 'c:\\dir\\' from t`},
		{"quote characters inside the other kind", `select "it's", 'say "hi"' from t`},
		{"function name as a string", `select "load_file", 'get_lock'`},
		{"backtick names that are keywords", "select `update`, `into`, `delete` from `outfile`"},
		{"backtick with a doubled backtick", "select `a``b` from t"},

		// Formas que parecem suspeitas e não são.
		{"REPLACE and INSERT functions", "select replace(a, 'x', 'y'), insert('abc', 1, 1, 'z') from t"},
		{"user and system variables", "select @@version, @@global.max_connections, @v := 1"},
		{"JSON operators", "select a->'$.x', a->>'$.y' from t"},
		{"hex literal made of deny letters", "select * from t where h = 0xDBCC or h = 0xADD"},
		{"number forms", "select 1e5, 0x41, b'01', X'4D', .5, 1.5e-3"},
		{"accented names", "select descrição, preço from tabela_de_preços"},
		{"names that contain deny words", "select share, locked, updated_at, deleted, into_stock, for_update from stock_locks"},
		{"columns named like functions", "select benchmark, setval, get_lock, `load_file` from results"},
		{"SLEEP is bounded by the session limit", "select sleep(1)"},
		{"names starting with a digit", "select * from 2fa_tokens"},
		{"dollar signs are name characters here", "select a$b, $$ from t"},
	})
}

// O sql_mode do servidor muda onde um texto termina: o guard usa o modo lido da sessão.
func TestGuardMySQLFollowsTheServerMode(t *testing.T) {
	noBackslash := parseMySQLMode("ONLY_FULL_GROUP_BY,NO_BACKSLASH_ESCAPES")
	ansi := parseMySQLMode("REAL_AS_FLOAT,PIPES_AS_CONCAT,ANSI_QUOTES,IGNORE_SPACE,ONLY_FULL_GROUP_BY,ANSI")
	mssql := parseMySQLMode("PIPES_AS_CONCAT,ANSI_QUOTES,IGNORE_SPACE,MSSQL,NO_KEY_OPTIONS")
	if !noBackslash.noBackslash || noBackslash.ansiQuotes || !ansi.ansiQuotes || ansi.noBackslash || !mssql.brackets || !mssql.ansiQuotes || (parseMySQLMode("") != lexMode{}) {
		t.Fatalf("modes: %+v %+v %+v", noBackslash, ansi, mssql)
	}
	// Com NO_BACKSLASH_ESCAPES, '\' é um texto completo e o que vem depois é código.
	hidden := `select '\', load_file('/etc/passwd') -- '`
	expectRefused(t, "mysql", noBackslash, []guardCase{{"backslash is literal in this mode", hidden}})
	expectAllowed(t, "mysql", lexMode{}, []guardCase{{"same text is one string by default", hidden}})
	expectAllowed(t, "mysql", noBackslash, []guardCase{{"plain query in this mode", `select 'c:\', a from t`}})
	// Com ANSI_QUOTES, "x" é um nome: pode chamar função e a barra não escapa.
	expectRefused(t, "mysql", ansi, []guardCase{
		{"function name in double quotes", `select "load_file"('/etc/passwd')`},
		{"backslash does not escape inside a quoted name", `select "a\", load_file('/etc/passwd') -- "`},
	})
	expectAllowed(t, "mysql", ansi, []guardCase{{"quoted names", `select "update", "into" from "delete"`}})
	// MariaDB com sql_mode=MSSQL: [x] é um nome, e uma aspa dentro dele não abre texto.
	expectRefused(t, "mysql", mssql, []guardCase{{"bracket name with a quote inside", `select 1 as [a'], load_file('/etc/passwd'), 2 as ['b]`}})
}

// MARK: SQL Server

func TestGuardSQLServerRefuses(t *testing.T) {
	expectRefused(t, "sqlserver", lexMode{}, []guardCase{
		// Comandos empilhados: o T-SQL não precisa de ponto e vírgula entre eles.
		{"stacked DELETE without semicolon", "SELECT 1 DELETE FROM t"},
		{"stacked EXEC without semicolon", "select 1 exec xp_cmdshell 'dir'"},
		{"stacked with semicolon", "select 1; drop table t"},
		{"stacked after EXEC", "exec sp_help; drop table t"},
		{"semicolon then EXEC", "select 1 from t; exec sp_help"},
		{"stacked after a bracket name", "select 1 [a] delete from t"},
		{"stacked after a quoted name", `select "a" delete from t`},
		{"stacked after a string", "select 'a'delete from t"},
		{"number glued to a keyword", "select 1EXEC xp_cmdshell 'dir'"},
		{"number glued to INTO", "select 1INTO x from t"},
		{"money literal glued to a keyword", "select $1EXEC xp_cmdshell 'dir'"},
		{"float glued to a keyword", "select 1e1EXEC xp_cmdshell 'dir'"},
		{"ADD SIGNATURE", "select 1 add signature to dbo.p by certificate c"},
		{"Synapse RENAME OBJECT", "select 1 rename object dbo.t to u"},
		{"Service Broker SEND", "select 1 send on conversation @h ('x')"},
		{"no-break space as separator", "select 1\u00a0exec\u00a0xp_cmdshell 'dir'"},
		{"CTE then DELETE", "with a as (select 1 x) delete from t"},
		{"MERGE after SELECT", "select 1 merge t using s on 1 = 1 when matched then delete"},
		{"TRUNCATE after SELECT", "select 1 truncate table t"},
		{"BULK INSERT after SELECT", "select 1 bulk insert t from 'f'"},

		// EXEC: só a família sp_help, com argumentos simples.
		{"EXEC of a string", "exec ('drop table t')"},
		{"EXEC of a string, then a label named like a read procedure", "EXEC ('delete from t') sp_help:"},
		{"EXEC with a return variable", "exec @rc = sp_help"},
		{"EXEC then another statement", "exec sp_help 'x' exec xp_cmdshell 'dir'"},
		{"EXEC then SELECT", "exec sp_help 'x' select 1"},
		{"EXEC then a one-word statement", "exec sp_help 'x' checkpoint"},
		{"EXEC then DELETE", "EXEC sp_help 'x'; DELETE t"},
		{"deny word as a bare argument", "exec sp_help shutdown"},
		{"extended procedure", "exec xp_cmdshell 'dir'"},
		{"extended procedure in brackets", "exec [xp_cmdshell] 'dir'"},
		{"extended procedure with schema", "exec sys.xp_cmdshell 'dir'"},
		{"extended procedure in another database", "exec master..xp_cmdshell 'dir'"},
		{"dynamic SQL", "exec sp_executesql N'drop table t'"},
		{"user procedure", "exec my_proc"},
		{"read procedure of another schema", "exec otherdb.dbo.sp_help"},
		{"EXEC alone", "execute"},
		{"EXEC with options", "exec sp_help 'x' with recompile"},
		{"sp_spaceused updating usage (positional)", "exec sp_spaceused 'dbo.t', 'true'"},
		{"sp_spaceused updating usage (named)", "exec sp_spaceused @updateusage = 'true'"},
		{"variable as an argument", "exec sp_help @@version"},
		{"ODBC call escape", "select 1 {call xp_cmdshell 'dir'}"},

		// O driver manda "nome.nome" sem espaços como chamada de procedure.
		{"looks like a procedure name to the driver", "select.xp_cmdshell"},
		{"looks like a three-part procedure name", "with.sys.sp_executesql"},

		// Escrita, esquema, fluxo, sessão.
		{"INSERT", "insert t values (1)"},
		{"UPDATE", "update t set a = 1"},
		{"DROP", "drop table t"},
		{"SELECT INTO", "select * into #tmp from t"},
		{"DECLARE", "declare @a int; select 1"},
		{"USE", "use master"},
		{"WAITFOR", "waitfor delay '00:00:10'"},
		{"WAITFOR after SELECT", "select 1 waitfor delay '0:0:10'"},
		{"WHILE loop", "select 1 while 1 = 1 select 1"},
		{"IF", "select 1 if 1 = 1 select 2"},
		{"PRINT", "select 1 print 'x'"},
		{"RAISERROR WITH LOG", "select 1 raiserror('x', 10, 1) with log"},
		{"CHECKPOINT", "select 1 checkpoint"},
		{"SET", "select 1 set nocount on"},
		{"BACKUP", "backup database x to disk='y'"},
		{"KILL", "select 1 kill 55"},
		{"DBCC", "select 1 dbcc freeproccache"},
		{"SHUTDOWN", "select 1 shutdown"},
		{"RECONFIGURE", "select 1 reconfigure"},
		{"REVERT", "select 1 revert"},
		{"DISABLE TRIGGER", "select 1 disable trigger x on t"},
		{"Service Broker RECEIVE", "select 1 receive top (1) * from q"},
		{"Service Broker END CONVERSATION", "select 1 end conversation @h"},
		{"COMMIT", "select 1 commit"},
		{"GOTO", "select 1 goto done"},

		// Arquivo e rede a partir de um SELECT.
		{"OPENROWSET", "select * from openrowset('x','y','z')"},
		{"OPENROWSET BULK", "select * from openrowset(bulk 'c:\\x.txt', single_clob) as f"},
		{"OPENQUERY", "select * from openquery(srv, 'delete from t')"},
		{"OPENDATASOURCE", "select * from opendatasource('SQLNCLI', 'Data Source=x').db.dbo.t"},
		{"trace file", "select * from sys.fn_trace_gettable('c:\\x.trc', default)"},
		{"audit file, bracketed", "select * from [sys].[fn_get_audit_file]('x', null, null)"},
		{"directory listing", "select * from sys.dm_os_enumerate_filesystem('c:\\', '*')"},

		// Sequências e travas.
		{"sequence", "select next value for dbo.seq"},
		{"exclusive table lock", "select * from t with (tablockx, holdlock)"},
		{"update lock", "select * from t with (updlock, rowlock)"},
		{"serializable hint", "select * from t with (serializable)"},

		// Aspas e comentários.
		{"backtick is not a quote here", "select `a` from t"},
		{"string never closed", "select 'abc"},
		{"bracket never closed", "select [abc"},
		{"comment never closed", "select 1 /* x"},
		{"nested comment never closed", "select 1 /* a /* b */ delete from t"},
		{"code between two comments", "select 1 /* a */ delete from t /* b */"},
		{"ambiguous nested comment", "select 1 /* a /*/ b */ */"},
		{"lone CR inside a comment", "select 1 -- x\rdelete from t"},
		{"empty", ""},
	})
}

func TestGuardSQLServerAllows(t *testing.T) {
	expectAllowed(t, "sqlserver", lexMode{}, []guardCase{
		{"TOP", "SELECT TOP 5 * FROM t"},
		{"OFFSET FETCH", "select * from dbo.t order by id offset 10 rows fetch next 5 rows only"},
		{"CTE", "with a as (select 1 x) select * from a"},
		{"CTE with the customary leading semicolon", ";WITH a AS (select 1 x), b as (select x from a) select * from b;"},
		{"window function", "select row_number() over (partition by a order by b) rn, lag(c) over (order by d) from t"},
		{"NOLOCK hint", "select * from t with (nolock) where a = 1"},
		{"query hint", "select * from t option (maxdop 1, recompile)"},
		{"FOR JSON", "select a, b from t for json path"},
		{"linked server read", "select * from srv.db.dbo.t"},
		{"system views", "select name from sys.objects where type = 'U'"},
		{"table functions", "select value from string_split('a,b', ',') cross apply openjson('[1]')"},
		{"scalar functions", "select iif(a = 1, 'x', 'y'), isnull(b, 0), cast(c as varchar(10)), @@version from t"},
		{"hex literal made of deny letters", "select * from t where h = 0xDBCC"},

		// Nomes e textos com palavras proibidas.
		{"bracket name that is a keyword", "select [update] from t"},
		{"bracket names", "SELECT [into], 'insert' FROM [drop]"},
		{"bracket with an escaped bracket", "select [a]]b] from t"},
		{"a bracket name can hold anything", "select [a]] delete from t --] from x"},
		{"double-quoted names", `select 1 as [exec], 2 as "into"`},
		{"deny words in strings", "select 'DELETE' as w, N'exec xp_cmdshell', 'it''s; drop table t' from t"},
		{"names that contain deny words", "select updated_at, is_deleted, executed_by, setting from settings"},
		{"columns named like statements that are not reserved words", "select signature, conversation, rename, counter from documents"},
		{"column named like a file function", "select fn_dblog from t"},

		// Comentários.
		{"line comment", "select * from t -- delete\nwhere a = 1"},
		{"block comment with deny words", "select /* drop table t; exec xp_cmdshell */ 1"},
		{"nested block comment", "select /* a /* nested */ still a comment: delete from t */ 1"},
		{"comment right before a star", "select 2 /* two */* 3"},

		// EXEC da família sp_help.
		{"sp_help", "exec sp_help"},
		{"sp_help with a string", "exec sp_help 'dbo.t'"},
		{"sp_help with schema", "exec sys.sp_help 'dbo.t'"},
		{"sp_help with a bare name", "exec sp_help t"},
		{"sp_help with a bracket name", "exec sp_help [dbo.t]"},
		{"sp_helptext with a national string", "EXEC sp_helptext N'dbo.v'"},
		{"sp_columns with named arguments", "EXECUTE sp_columns @table_name = 'x', @table_owner = 'dbo'"},
		{"sp_tables with NULL", "exec sp_tables null, 'dbo', null, '''TABLE'''"},
		{"sp_spaceused of one table", "exec sp_spaceused 'dbo.t';"},
	})
}

// MARK: Oracle

func TestGuardOracleRefuses(t *testing.T) {
	expectRefused(t, "oracle", lexMode{}, []guardCase{
		// O contorno da revisão: PL/SQL dinâmico com transação autônoma, dentro de um texto.
		{"DBMS_XMLQUERY runs an autonomous block", "SELECT dbms_xmlquery.newcontext('declare pragma autonomous_transaction; begin execute immediate ''delete from t''; commit; end;') FROM dual"},
		{"same, in quoted names", `SELECT "DBMS_XMLQUERY"."NEWCONTEXT"('declare pragma autonomous_transaction; begin null; end;') FROM dual`},
		{"same, with SYS", "select sys.dbms_xmlquery.getxml('select 1 from dual') from dual"},
		{"same, with spaces around the dot", "select dbms_xmlgen . getxml('select 1 from dual') from dual"},
		{"same, with a comment before the dot", "select dbms_xmlgen/**/.getxml('select 1 from dual') from dual"},
		{"DBMS_XMLGEN", "select dbms_xmlgen.getxmltype('select count(*) from t') from dual"},
		{"DBMS_SQL", "select dbms_sql.open_cursor from dual"},
		{"DBMS_JAVA", "select dbms_java.runjava('x') from dual"},
		{"DBMS_AQ", "select dbms_aq.x(1) from dual"},
		{"DBMS_PIPE", "select dbms_pipe.send_message('p') from dual"},
		{"DBMS_SCHEDULER", "select dbms_scheduler.x from dual"},
		{"DBMS_LOCK", "select dbms_lock.sleep(1) from dual"},
		{"DBMS_XPLAN takes a predicate it concatenates", "select * from table(dbms_xplan.display('PLAN_TABLE', null, 'BASIC', '1=1'))"},
		{"UTL_HTTP", "select utl_http.request('http://x') from dual"},
		{"UTL_HTTP in quoted names", `select "UTL_HTTP"."REQUEST"('http://x') from dual`},
		{"UTL_FILE", "select utl_file.fopen('D', 'f', 'w') from dual"},
		{"UTL_INADDR", "select utl_inaddr.get_host_address('x') from dual"},
		{"pure package, other function", "select dbms_lob.fileexists(b) from t"},
		{"pure package used as a name", "select * from dbms_lob"},
		{"APEX web call", "select apex_web_service.make_rest_request('http://x', 'GET') from dual"},

		// q'[…]': o texto com delimitador próprio não pode esconder código.
		{"q-quote with a quote inside hides a call", "SELECT q'[']', dbms_xmlquery.newcontext('x'), q'[']' FROM dual"},
		{"q-quote hides a package call", "select q'[']' || hr.pkg.f(1) || q'[']' from dual"},
		{"nq-quote hides a call", "select nq'!'!', utl_file.fopen('D', 'f', 'w'), nq'!'!' from dual"},
		{"q-quote never closed", "select q'[abc from dual"},
		{"q-quote with a space delimiter", "select q' x ' from dual"},
		{"q-quote with a non-ASCII delimiter", "select q'ééé' from dual"},
		{"quote glued to a word ending in q", "select faq'[x]' from dual"},

		// Chamadas qualificadas: pacote, esquema ou objeto.
		{"package function", "select pkg.f(1) from dual"},
		{"schema function", "select hr.f(1) from dual"},
		{"schema package function", "select hr.audit_pkg.log_read(1) from dual"},
		{"quoted package function", `select "HR"."PKG"."F"(1) from dual`},
		{"vulnerable CTXSYS package by synonym", "select drithsx.sn(1, 'x') from dual"},
		{"pipelined package function", "select * from table(pkg.rows_of(1))"},
		{"method on an expression", "select xmltype('<a/>').transform(x).getclobval2() from dual"},
		{"network type", "select httpuritype('http://x').getclob() from dual"},
		{"database URI type", "select dburitype('/HR/EMP').getxml() from dual"},
		{"server file through BFILE", "select xmltype(bfilename('D', 'f'), 0) from dual"},

		// PL/SQL dentro da consulta, travas, sequências, links, tabelas externas.
		{"WITH FUNCTION", "with function f return number is pragma autonomous_transaction; begin delete from t; commit; return 1; end; select f from dual"},
		{"WITH FUNCTION without semicolons", "with function f return number is begin return 1 end select f from dual"},
		{"WITH PROCEDURE", "with procedure p is begin null end select 1 from dual"},
		{"FOR UPDATE", "select * from t for update"},
		{"FOR UPDATE SKIP LOCKED", "select * from t for update skip locked"},
		{"sequence", "select s.nextval from dual"},
		{"database link", "select * from t@remote"},
		{"function over a database link", "select f@remote(1) from dual"},
		{"inline external table", "select * from external ((c varchar2(10)) type oracle_loader default directory d location ('f'))"},
		{"external table pointed at another file", "select * from ext_t external modify (location ('other.csv'))"},
		{"OLAP DML through a table function", "select * from table(olap_table('aw duration session', '', 'sql execute immediate x', 'measure m from v'))"},
		{"web toolkit", "select htp.p('x') from dual"},
		{"package function without parentheses that is not on the list (seen live: it consumes a sequence)", "select dbms_scheduler.generate_job_name from dual"},
		{"pure package, function not on the list, no parentheses", "select dbms_random.seed from dual"},
		{"package name alone", "select dbms_random from dual"},
		{"allowed member then a call on it", "select dbms_random.value.x(1) from dual"},

		// Um comando só, e de leitura.
		{"stacked statement", "select 1 from dual; drop table t"},
		{"PL/SQL block", "begin null; end;"},
		{"INSERT", "insert into t values (1)"},
		{"DELETE", "delete from t"},
		{"MERGE", "merge into t using s on (1=1) when matched then update set a=1"},
		{"CALL", "call p()"},
		{"ALTER SESSION", "alter session set x=1"},
		{"EXPLAIN PLAN writes the plan table", "explain plan for select 1 from dual"},
		{"LOCK TABLE", "lock table t in exclusive mode"},
		{"number glued to a keyword", "select 1into x from dual"},

		// Aspas e comentários.
		{"backtick is not a quote here", "select `a` from dual"},
		{"string never closed", "select 'abc from dual"},
		{"comment never closed", "select 1 from dual /* x"},
		{"lone CR inside a comment", "select 1 from dual -- x\rfor update"},
		{"no-break space", "select 1\u00a0from dual"},
	})
}

func TestGuardOracleAllows(t *testing.T) {
	expectAllowed(t, "oracle", lexMode{}, []guardCase{
		{"select", "SELECT * FROM dual"},
		{"CTE", "with a as (select 1 x from dual) select * from a"},
		{"window function", "select row_number() over (partition by a order by b) rn from t"},
		{"aggregates", "select to_char(sysdate, 'YYYY-MM-DD'), nvl(a, 0), listagg(n, ',') within group (order by n) from t group by a"},
		{"schema-qualified tables and columns", "select hr.emp.name from hr.emp"},
		{"join with a parenthesized condition", "select * from hr.emp e join hr.dept d on (d.id = e.dept_id)"},
		{"old outer join", "select e.name, d.name from emp e, dept d where e.dept_id = d.id(+) and d.x (+) = 1"},
		{"IN after a qualified column", "select * from t x where x.a in (select b from u) fetch first 5 rows only"},
		{"flashback read", "select * from t as of timestamp (systimestamp - interval '1' minute)"},
		{"EXTRACT", "select extract(year from t.d) from t"},
		{"sequence current value", "select s.currval from dual"},
		{"dictionary views", "select count(*) from v$session s, sys.all_tables a where a.owner = s.username"},
		{"optimizer hint", "select /*+ FULL(t) PARALLEL(4) */ * from t"},
		{"accented names", "select nome, descrição from preços"},

		// Pacotes puros e métodos de XMLType.
		{"DBMS_LOB.SUBSTR", "select dbms_lob.substr(c, 100, 1), dbms_lob.getlength(c) from t"},
		{"SYS.DBMS_LOB", "select sys.dbms_lob.getlength(c) from t"},
		{"DBMS_METADATA.GET_DDL", "select dbms_metadata.get_ddl('TABLE', 'EMP', 'HR') from dual"},
		{"DBMS_RANDOM", "select dbms_random.value(1, 10) from dual"},
		{"UTL_RAW", "select utl_raw.cast_to_varchar2(r) from t"},
		{"spatial as text", "select sdo_util.to_wktgeometry(g) from t"},
		{"XMLType method", "select t.x.getclobval(), t.x.extract('/a').getstringval() from t"},
		{"collection constructor", "select column_value from table(sys.odcivarchar2list('a', 'b'))"},

		// Textos e nomes com palavras proibidas.
		{"doubled quote", "select 'x'';y' from dual"},
		{"quoted name that is a keyword", `select "DELETE", "into" from t`},
		{"deny words in a string", "select 'utl_http.request(''x''); drop table t' from dual"},
		{"q-quote with quotes and deny words", "select q'[it's a 'quoted' text; with DELETE and utl_http.request('x')]' from dual"},
		{"q-quote delimiters", "select q'{a}', Q'<b>', nq'!c!', q'(d)', q'#e#' from dual"},
		{"q-quote ends only at delimiter plus quote", "select q'['] ' || hr.pkg.f(1) || q'[']' from dual"},
		{"national string", "select N'insert into' from dual"},
		{"names that contain deny words", "select updated_at, deleted, lock_id, external_id from t"},
		{"columns named like denied types", "select external, httpuritype, bfilename from t where external in (1, 2)"},
		{"pure package function without parentheses", "select * from t order by dbms_random.value"},
		{"pure package function without parentheses, with SYS", "select sys.dbms_random.value, dbms_random.normal from dual"},

		// Comentários.
		{"line comment", "select * from t -- delete\nwhere a = 1"},
		{"block comment with deny words", "select 1 from dual /* utl_file dbms_xmlquery for update */"},
		{"trailing semicolon", "select 1 from dual;"},
	})
}

// MARK: o que vale para todos

func TestGuardMessagesAreClear(t *testing.T) {
	err := CheckReadOnly("mysql", "DELETE FROM t")
	if err == nil || !strings.Contains(err.Error(), "only reads") || !strings.Contains(err.Error(), "DELETE") {
		t.Fatalf("message: %v", err)
	}
	if oe, ok := err.(*opError); !ok || oe.Kind != KindInvalid {
		t.Fatalf("kind: %#v", err)
	}
	for sql, want := range map[string]string{
		"SELECT 1 /*! INTO OUTFILE 'x' */": "/*!",
		"select 1; drop table t":           "one statement at a time",
		"select load_file('/etc/passwd')":  "LOAD_FILE",
		"":                                 "Write a query first",
	} {
		if err := CheckReadOnly("mysql", sql); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%q: message %v should mention %q", sql, err, want)
		}
	}
	if err := CheckReadOnly("oracle", "select hr.pkg.f(1) from dual"); err == nil || !strings.Contains(err.Error(), "HR.PKG.F") {
		t.Errorf("oracle call message: %v", err)
	}
	if err := CheckReadOnly("db2", "select 1"); err == nil {
		t.Error("unknown engine should be refused")
	}
}

func TestGuardDoesNotConfuseQuotedWords(t *testing.T) {
	// Uma coluna ou um valor com nome de palavra-chave não é a palavra-chave.
	if err := CheckReadOnly("sqlserver", "SELECT [into], 'insert' FROM [drop]"); err != nil {
		t.Fatal(err)
	}
	// Um texto sem fechar é recusado: o servidor pode terminá-lo em outro ponto, e o que sobra seria código.
	if err := CheckReadOnly("mysql", "select 'abc; drop table t"); err == nil {
		t.Fatal("an unterminated string must be refused")
	}
}

func TestWordForms(t *testing.T) {
	has := func(forms []string, want string) bool {
		for _, f := range forms {
			if f == want {
				return true
			}
		}
		return false
	}
	for word, want := range map[string]string{"1INTO": "INTO", "1EXEC": "EXEC", "0X41INTO": "INTO", "1E5DELETE": "DELETE", "XÀLOAD_FILE": "LOAD_FILE", "FROMÀINTO": "INTO"} {
		if !has(wordForms(word), want) {
			t.Errorf("wordForms(%q) = %v, missing %q", word, wordForms(word), want)
		}
	}
	for _, word := range []string{"0XDBCC", "0XADD", "12345", "UPDATED_AT"} {
		if forms := wordForms(word); len(forms) != 1 {
			t.Errorf("wordForms(%q) = %v, want only itself", word, forms)
		}
	}
	// Um prefixo numérico enorme não vira uma lista enorme de formas.
	if forms := wordForms(strings.Repeat("1A", 50_000) + "ZINTO"); len(forms) > maxNumberPrefix+2 || !has(forms, "ZINTO") {
		t.Errorf("long word: %d forms", len(forms))
	}
}

// O guard nunca pode quebrar (panic) com um texto qualquer, e o que ele aceita tem de continuar aceito depois de tirar o
// espaço e o ponto e vírgula do fim, que é o texto que de fato vai para o servidor.
func FuzzGuard(f *testing.F) {
	for _, seed := range []string{
		"select 1", "select 'a\\', 1 -- '", "select q'[']' from dual", "select /*+ x */ 1 /* /* */ */", "exec sp_help 'x', @a = N'b'",
		"select [a]]b], \"c\"\"d\", `e``f`", "select 1--1", "select 1 # x\r\n", "with a as (select 1) select * from a;", "select a.b(+), c.d.e(1)",
		"select 0x41, 1e5, $1, @v, #t", "select nq'!x!', q'", "/*", "'", "\"", "`", "[", "--", "select é, 'ç' -- ã\n", "select 1 /*! 2 */",
	} {
		f.Add(seed)
	}
	modes := []lexMode{{}, {noBackslash: true}, {ansiQuotes: true}, {ansiQuotes: true, brackets: true}, {noBackslash: true, ansiQuotes: true}}
	f.Fuzz(func(t *testing.T, sql string) {
		for _, engine := range []string{"mysql", "sqlserver", "oracle"} {
			for _, mode := range modes {
				if checkReadOnly(engine, sql, mode) != nil {
					continue
				}
				sent := strings.TrimRight(strings.TrimSpace(sql), "; \t\r\n")
				if err := checkReadOnly(engine, sent, mode); err != nil {
					t.Fatalf("%s %+v: %q passes but what is sent, %q, is refused: %v", engine, mode, sql, sent, err)
				}
			}
		}
	})
}
