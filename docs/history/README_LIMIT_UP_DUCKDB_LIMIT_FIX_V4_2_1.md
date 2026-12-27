# V4.2.1 limit_up DuckDB reserved word fix

Fixes server startup failure:

```text
_duckdb.ParserException: syntax error at or near "limit"
LINE 21:             limit TEXT,
```

Reason: `limit` is a DuckDB SQL keyword. The `daban_limit_list_d` DDL now quotes the column name:

```sql
"limit" TEXT,
PRIMARY KEY (trade_date, ts_code, "limit")
```

No data migration is needed if the server failed during startup before creating this table.

After replacing code:

```bat
pip install -e .
trade-view-server --config config/settings.yaml run
```
