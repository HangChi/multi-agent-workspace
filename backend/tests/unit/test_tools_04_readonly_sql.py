"""生产工具补齐 #4 单元测试：受控只读 SQL 工具（防火墙、表白名单、CTE、脱敏与行数截断）。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app.executors.sql_tool import (
    ReadOnlySqlQueryExecutor,
    SqlDataSource,
    SqlPolicyError,
    load_configured_sql_datasources,
    validate_readonly_sql,
)


def test_readonly_sql_firewall_blocks_writes_ddl_stacked_and_dangerous_funcs() -> None:
    blocked_queries = [
        "DELETE FROM orders WHERE id = 1",
        "UPDATE users SET role = 'admin'",
        "INSERT INTO logs VALUES (1)",
        "DROP TABLE orders",
        "SELECT 1; DROP TABLE users",
        "SELECT * FROM orders FOR UPDATE",
        "SELECT pg_read_file('/etc/passwd')",
        "EXPLAIN ANALYZE SELECT 1",
        "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d",
    ]
    for bad in blocked_queries:
        with pytest.raises(SqlPolicyError):
            validate_readonly_sql(bad)


def test_readonly_sql_allows_cte_and_enforces_table_whitelist() -> None:
    allowed = frozenset({"orders", "products"})
    ok_sql = """
        -- 统计近 7 日订单额
        WITH recent AS (
            SELECT product_id, amount FROM orders WHERE status = 'paid;ok'
        )
        SELECT p.name, SUM(r.amount) FROM recent r JOIN products p ON p.id = r.product_id GROUP BY p.name;
    """
    cleaned = validate_readonly_sql(ok_sql, allowed_tables=allowed)
    assert cleaned.startswith("-- 统计")
    assert not cleaned.endswith(";")

    with pytest.raises(SqlPolicyError, match="users"):
        validate_readonly_sql("SELECT * FROM users", allowed_tables=allowed)


def test_load_configured_sql_datasources_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "SQL_TOOL_DATASOURCES_JSON",
        json.dumps(
            {
                "bi": {
                    "dsn": "postgresql+asyncpg://ro:pass@db/bi",
                    "description": "BI 只读库",
                    "allowed_tables": ["orders", "daily_metrics"],
                }
            }
        ),
    )
    sources = load_configured_sql_datasources()
    assert len(sources) == 1
    assert sources[0].alias == "bi"
    assert sources[0].allowed_tables == frozenset({"orders", "daily_metrics"})


@pytest.mark.asyncio
async def test_readonly_sql_executor_masks_sensitive_columns_and_truncates(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "analytics.db"
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE customers (id INT, name TEXT, mobile_phone TEXT, api_secret TEXT)"
    )
    conn.executemany(
        "INSERT INTO customers VALUES (?, ?, ?, ?)",
        [
            (1, "Alice", "13800138000", "sk-secret-1"),
            (2, "Bob", "13900139000", "sk-secret-2"),
            (3, "Carol", "13700137000", "sk-secret-3"),
        ],
    )
    conn.commit()
    conn.close()

    # 若未安装 aiosqlite，则直接验证策略拦截与列脱敏辅助函数
    try:
        import aiosqlite  # noqa: F401
    except ImportError:
        from app.executors.sql_tool import _mask_row

        masked = _mask_row(
            {"id": 1, "name": "Alice", "mobile_phone": "13800138000", "api_secret": "sk-1"}
        )
        assert masked["name"] == "Alice"
        assert masked["mobile_phone"] == "[MASKED]"
        assert masked["api_secret"] == "[MASKED]"
        return

    ex = ReadOnlySqlQueryExecutor(
        [
            SqlDataSource(
                alias="bi",
                dsn=f"sqlite+aiosqlite:///{db_file}",
                allowed_tables=frozenset({"customers"}),
            )
        ],
        max_rows=2,
    )
    res = await ex.execute(
        {"datasource": "bi", "sql": "SELECT id, name, mobile_phone, api_secret FROM customers ORDER BY id"}
    )
    assert res["ok"] is True
    assert res["row_count"] == 2
    assert res["truncated"] is True
    assert res["rows"][0]["name"] == "Alice"
    assert res["rows"][0]["mobile_phone"] == "[MASKED]"
    assert res["rows"][0]["api_secret"] == "[MASKED]"
