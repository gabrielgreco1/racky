-- Tabelas para medir e conferir a paginação pela chave do conector Postgres num PostgreSQL 18 descartável.
-- Uso (porta e senha à escolha; apague o container e o volume no fim):
--   docker run -d --name racky-dbtest-pg -e POSTGRES_PASSWORD=<senha> -p 127.0.0.1:<porta>:5432 -v racky-dbtest-pg-data:/var/lib/postgresql postgres:18
--   docker exec -i racky-dbtest-pg psql -U postgres -v ON_ERROR_STOP=1 < scripts/data-bench/postgres.sql
--   RACKY_PG_BIG_URL='postgresql://postgres:<senha>@127.0.0.1:<porta>/postgres?sslmode=disable' \
--     swift test --package-path Packages/RackyKit --skip-build --filter PostgresKeysetLiveTests
-- big_pk e big_nopk têm 10 milhões de linhas cada (1,7 GB em disco no total); as walk_* e key_* são pequenas e são percorridas inteiras.
-- O schema `shop` e `public.nopk` são os que PostgresLiveTests e DataPostgresLiveTests esperam (RACKY_PG_TEST_URL, senha `testpass`).
\timing on
CREATE UNLOGGED TABLE big_pk (id bigint PRIMARY KEY, tenant int NOT NULL, created_at timestamptz NOT NULL, amount numeric(10,2) NOT NULL, status text NOT NULL);
INSERT INTO big_pk
SELECT g, (g * 7919) % 5000, timestamptz '2020-01-01' + (g % 31536000) * interval '1 second', ((g * 2654435761) % 1000000) / 100.0,
       (ARRAY['new','paid','shipped','refunded','void'])[1 + ((g * 31) % 5)::int]
FROM generate_series(1::bigint, 10000000::bigint) g;
CREATE INDEX big_pk_created_at ON big_pk (created_at);
CREATE UNLOGGED TABLE big_nopk AS SELECT * FROM big_pk;
-- A chave em ordem diferente da ordem das colunas: (seq, tenant).
CREATE UNLOGGED TABLE big_composite (tenant int NOT NULL, seq int NOT NULL, note text, PRIMARY KEY (seq, tenant));
INSERT INTO big_composite SELECT g % 2000, g / 2000, 'note ' || g FROM generate_series(0, 1999999) g;
CREATE UNLOGGED TABLE big_wide (id bigint PRIMARY KEY, title text NOT NULL, body text NOT NULL);
INSERT INTO big_wide SELECT g, 'doc ' || g, (SELECT string_agg(md5((g * 100 + i)::text), ' ') FROM generate_series(1, 60) i) FROM generate_series(1, 50000) g;
CREATE VIEW big_view AS SELECT id, tenant, created_at, amount, status FROM big_pk WHERE status <> 'void';
-- Tabelas pequenas, percorridas inteiras.
CREATE TABLE walk_pk (id int PRIMARY KEY, v text);
INSERT INTO walk_pk SELECT g * 3 - 20000, 'v' || g FROM generate_series(1, 12345) g;
CREATE TABLE walk_nopk (n int, pad text);
INSERT INTO walk_nopk SELECT g, repeat('x', 200) FROM generate_series(1, 60000) g;
-- Buracos: um trecho grande de blocos vazios no meio e linhas enormes (poucas por bloco).
DELETE FROM walk_nopk WHERE n BETWEEN 2000 AND 52000 AND n % 5000 <> 0;
CREATE TABLE walk_wide (n int, body text);
ALTER TABLE walk_wide ALTER COLUMN body SET STORAGE PLAIN;
INSERT INTO walk_wide SELECT g, repeat(md5(g::text), 180) FROM generate_series(1, 700) g;
CREATE TABLE key_text (k text PRIMARY KEY, n int);
INSERT INTO key_text SELECT md5(g::text) || CASE g % 7 WHEN 0 THEN E' it''s' WHEN 1 THEN E' back\\slash' WHEN 2 THEN E' \\'' or 1=1 --' WHEN 3 THEN ' São "quoted"' WHEN 4 THEN E' tab\there' WHEN 5 THEN ' $racky$ $$' ELSE '' END, g FROM generate_series(1, 3000) g;
INSERT INTO key_text VALUES ('', -1), (E'\\', -2), (E'''', -3), (E'\\''', -4), ('NULL', -5);
CREATE TABLE key_mixed (day date NOT NULL, at timestamptz NOT NULL, id uuid NOT NULL, price numeric(12,4) NOT NULL, tag varchar(8) NOT NULL, n int, PRIMARY KEY (day, at, id, price, tag));
INSERT INTO key_mixed SELECT date '2026-01-01' + (g % 40), timestamptz '2026-01-01 00:00:00.123456+00' + (g % 97) * interval '1.000001 second', md5(g::text)::uuid, (g % 13) * 1.2345 - 5, chr(65 + g % 26) || (g % 3), g FROM generate_series(1, 4000) g;
CREATE TABLE key_bytea (id bytea PRIMARY KEY, n int);
INSERT INTO key_bytea SELECT decode(md5(g::text), 'hex'), g FROM generate_series(1, 2000) g;
CREATE TABLE parts (id int NOT NULL, v text) PARTITION BY RANGE (id);
CREATE TABLE parts_a PARTITION OF parts FOR VALUES FROM (0) TO (500);
CREATE TABLE parts_b PARTITION OF parts FOR VALUES FROM (500) TO (2000);
INSERT INTO parts SELECT g, 'p' || g FROM generate_series(0, 999) g;
CREATE MATERIALIZED VIEW walk_mat AS SELECT id, v FROM walk_pk WHERE id % 2 = 0;
CREATE TABLE "Odd ""Name" ("Key Col" int PRIMARY KEY, "select" text);
INSERT INTO "Odd ""Name" SELECT g, 'x' FROM generate_series(1, 350) g;
CREATE TABLE never_analyzed (id int, v text) WITH (autovacuum_enabled = false);
INSERT INTO never_analyzed SELECT g, 'x' FROM generate_series(1, 250000) g;
-- O que os PostgresLiveTests antigos esperam.
CREATE SCHEMA shop;
CREATE TABLE shop.books (id int PRIMARY KEY, title text, price numeric(8,2), added timestamptz, tags jsonb);
INSERT INTO shop.books SELECT g, 'Book ' || g, g * 1.5, now(), '{"k": 1}' FROM generate_series(1, 250) g;
CREATE VIEW shop.cheap AS SELECT * FROM shop.books WHERE price < 50;
CREATE TABLE public.nopk (a int, doc jsonb);
INSERT INTO public.nopk VALUES (1, '{"k": 1}'), (2, '{"k": 2}');
VACUUM ANALYZE big_pk; VACUUM ANALYZE big_nopk; VACUUM ANALYZE big_composite; VACUUM ANALYZE big_wide; VACUUM ANALYZE walk_pk; VACUUM ANALYZE walk_nopk; VACUUM ANALYZE walk_wide; VACUUM ANALYZE key_text; VACUUM ANALYZE key_mixed; VACUUM ANALYZE key_bytea; VACUUM ANALYZE shop.books; VACUUM ANALYZE parts;
SELECT relname, pg_size_pretty(pg_total_relation_size(oid)), reltuples::bigint FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','m','p') ORDER BY 1;
