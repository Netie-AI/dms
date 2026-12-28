# SQLite vs DuckDB STRFTIME arg order and all-NULL computed columns

Keywords: STRFTIME, SQLite, DuckDB, argument order, NULL, self-repair, sql_loop, plain_path, BIRD

Main idea: Connected SQLite SQL runs on DuckDB. SQLite is `STRFTIME('%Y', date)`; DuckDB is `STRFTIME(date, '%Y')`. Format-first on a string date binds as NULL or fails to bind, so age and year columns come back `None`. Rewrite SQLite-ordered `TimeToStr` nodes (first arg a format literal starting with `%`) to DuckDB order with a TIMESTAMP cast before execute; leave native DuckDB calls byte-identical. A non-empty result whose computed expression column is NULL on every row gets one sql_loop repair turn instead of being served. Prompt names the DuckDB form. Zero benchmark hardcoding.

Not PASS: live BIRD Mini-Dev unmeasured.
