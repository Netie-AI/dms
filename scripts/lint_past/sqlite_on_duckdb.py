"""Past shape: SQLite SQL sent to the DuckDB warehouse."""

SQL_GROUP = "SELECT GROUP_CONCAT(name) FROM customers"
SQL_STRFTIME = "SELECT strftime('%Y', ordered) FROM orders"
SQL_NOW = "SELECT datetime('now')"
