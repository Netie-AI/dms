-- Small generic MySQL seed for tests/test_mysql_dialect_live.py (DMS_MYSQL_DIALECT).
-- Use it when no other seeded MySQL is at hand. Load as an admin, then give the
-- test a read-only login:
--
--   mysql -h <host> -u <admin> -p < tests/fixtures/mysql_dialect_seed.sql
--   CREATE USER 'dms_ro'@'%' IDENTIFIED BY '<password>';
--   GRANT SELECT ON dms_dialect_seed.* TO 'dms_ro'@'%';
--
-- Same rows as tests/fixtures/mysql_fake.py SHOP_TABLES.

CREATE DATABASE IF NOT EXISTS dms_dialect_seed;
USE dms_dialect_seed;

DROP TABLE IF EXISTS orders;
CREATE TABLE orders (
  order_id INT PRIMARY KEY,
  region_code VARCHAR(8) NOT NULL,
  region VARCHAR(32) NOT NULL,
  status VARCHAR(16) NOT NULL,
  order_date DATE NOT NULL,
  amount DECIMAL(12, 2) NOT NULL
);

INSERT INTO orders VALUES
  (1, 'N', 'North', 'Shipped', '2024-01-05', 120.50),
  (2, 'N', 'North', 'Pending', '2024-01-20', 80.00),
  (3, 'S', 'South', 'Shipped', '2024-02-02', 200.00),
  (4, 'S', 'south', 'shipped', '2024-02-14', 50.25),
  (5, 'E', 'East', 'Cancelled', '2024-03-01', 300.00),
  (6, 'N', 'North', 'Shipped', '2024-03-09', 99.75);
