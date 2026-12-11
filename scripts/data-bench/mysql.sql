-- Tabelas para medir e conferir a paginação pela chave do helper (helpers/racky-db) num MySQL 8.4 descartável.
-- Uso (porta e senha à escolha; apague o container e o volume no fim):
--   docker run -d --name racky-dbtest-mysql -e MYSQL_ROOT_PASSWORD=<senha> -e MYSQL_DATABASE=bench -p 127.0.0.1:<porta>:3306 mysql:8.4
--   docker exec -i racky-dbtest-mysql mysql -uroot -p<senha> bench < scripts/data-bench/mysql.sql
--   cd helpers/racky-db && RACKY_DB_TEST_MYSQL='mysql://root:<senha>@127.0.0.1:<porta>/bench?tls=false' RACKY_DB_TEST_SCHEMA=bench \
--     RACKY_DB_TEST_KEYSET=big_pk,big_composite,big_code,k_time,k_bin,k_unsigned,k_date,k_neg,k_unique go test -run TestLive ./...
-- big_pk tem 5 milhões de linhas (uns 600 MB em disco); as k_* são pequenas e cobrem os tipos de chave.
SET SESSION cte_max_recursion_depth = 20000000;
CREATE TABLE big_pk (
  id BIGINT NOT NULL PRIMARY KEY,
  tenant INT NOT NULL,
  created_at DATETIME NOT NULL,
  amount DECIMAL(10,2) NOT NULL,
  status VARCHAR(16) NOT NULL,
  KEY big_pk_created_at (created_at)
);
INSERT INTO big_pk
WITH RECURSIVE seq AS (SELECT 1 n UNION ALL SELECT n + 1 FROM seq WHERE n < 5000000)
SELECT n, (n * 7919) % 5000, TIMESTAMPADD(SECOND, n % 31536000, '2020-01-01'), ((n * 2654435761) % 1000000) / 100, ELT(1 + (n * 31) % 5, 'new','paid','shipped','refunded','void') FROM seq;
CREATE TABLE big_nopk (id BIGINT NOT NULL, tenant INT NOT NULL, created_at DATETIME NOT NULL, amount DECIMAL(10,2) NOT NULL, status VARCHAR(16) NOT NULL);
INSERT INTO big_nopk SELECT * FROM big_pk;
CREATE TABLE big_composite (tenant INT NOT NULL, seq INT NOT NULL, note VARCHAR(40), PRIMARY KEY (tenant, seq));
INSERT INTO big_composite
WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 1999999)
SELECT n % 2000, FLOOR(n / 2000), CONCAT('note ', n) FROM seq;
CREATE TABLE big_code (code VARCHAR(40) NOT NULL PRIMARY KEY, n INT NOT NULL) COLLATE utf8mb4_0900_ai_ci;
INSERT INTO big_code
WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 499999)
SELECT CONCAT(ELT(1 + n % 4, 'a-', 'B-', 'é-', 'Z '), MD5(n)), n FROM seq;
CREATE TABLE customers (id INT NOT NULL PRIMARY KEY, name VARCHAR(40));
INSERT INTO customers VALUES (1, 'Ada'), (2, 'Grace');
CREATE VIEW big_view AS SELECT id, tenant, created_at, amount, status FROM big_pk WHERE status <> 'void';
ANALYZE TABLE big_pk, big_nopk, big_composite, big_code;
SELECT table_name, table_rows, ROUND((data_length + index_length) / 1048576) AS mb FROM information_schema.tables WHERE table_schema = 'bench';
SET SESSION cte_max_recursion_depth = 100000;
CREATE TABLE k_time (ts DATETIME(6) NOT NULL, n INT NOT NULL, v VARCHAR(10), PRIMARY KEY (ts, n));
INSERT INTO k_time WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 19999)
SELECT TIMESTAMPADD(MICROSECOND, (n DIV 3) * 250000, '2026-01-01 00:00:00'), n % 3 - 1, 'x' FROM seq;
CREATE TABLE k_bin (id BINARY(16) NOT NULL PRIMARY KEY, n INT);
INSERT INTO k_bin WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 19999) SELECT UNHEX(MD5(n)), n FROM seq;
CREATE TABLE k_unsigned (id BIGINT UNSIGNED NOT NULL PRIMARY KEY, n INT);
INSERT INTO k_unsigned WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 19999)
SELECT IF(n % 2 = 0, n, 18446744073709551615 - n), n FROM seq;
CREATE TABLE k_date (d DATE NOT NULL, code CHAR(8) NOT NULL, n INT, PRIMARY KEY (d, code));
INSERT INTO k_date WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 19999)
SELECT DATE_ADD('2020-01-01', INTERVAL (n DIV 50) DAY), LPAD(HEX(n % 50 * 7919), 8, ' '), n FROM seq;
CREATE TABLE k_neg (id INT NOT NULL PRIMARY KEY, n INT);
INSERT INTO k_neg WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 19999) SELECT n - 10000, n FROM seq;
CREATE TABLE k_decimal (id DECIMAL(20,4) NOT NULL PRIMARY KEY, n INT);
INSERT INTO k_decimal WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 999) SELECT n / 7, n FROM seq;
CREATE TABLE k_unique (a INT NULL, b INT NOT NULL, c VARCHAR(8) NOT NULL, UNIQUE KEY uk_nullable (a), UNIQUE KEY uk_bc (b, c));
INSERT INTO k_unique WITH RECURSIVE seq AS (SELECT 0 n UNION ALL SELECT n + 1 FROM seq WHERE n < 19999) SELECT IF(n % 5 = 0, NULL, n), n DIV 100, CONCAT('c', n % 100) FROM seq;
