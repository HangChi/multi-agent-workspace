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
            {
                "id": 1,
                "name": "Alice",
                "mobile_phone": "13800138000",
                "api_secret": "sk-1",
            }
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
        {
            "datasource": "bi",
            "sql": "SELECT id, name, mobile_phone, api_secret FROM customers ORDER BY id",
        }
    )
    assert res["ok"] is True
    assert res["row_count"] == 2
    assert res["truncated"] is True
    assert res["rows"][0]["name"] == "Alice"
    assert res["rows"][0]["mobile_phone"] == "[MASKED]"
    assert res["rows"][0]["api_secret"] == "[MASKED]"


def test_mask_row_and_load_datasources_edge_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, date, datetime
    from decimal import Decimal

    from app.executors.sql_tool import _mask_row

    masked = _mask_row(
        {
            "created_at": datetime(2026, 12, 29, 10, 0, tzinfo=UTC),
            "biz_date": date(2026, 12, 29),
            "amount": Decimal("12.34"),
            "blob": b"\x01\x02\x03",
            "long_text": "x" * 600,
            "user_token": "tok-123",
        }
    )
    assert masked["created_at"].startswith("2026-12-29")
    assert masked["biz_date"] == "2026-12-29"
    assert masked["amount"] == 12.34
    assert masked["blob"] == "<bytes:3>"
    assert masked["long_text"].endswith("…") and len(masked["long_text"]) == 501
    assert masked["user_token"] == "[MASKED]"

    # 空配置、非法 JSON、非字典与残缺项容错
    monkeypatch.setenv("SQL_TOOL_DATASOURCES_JSON", "")
    assert load_configured_sql_datasources() == []
    monkeypatch.setenv("SQL_TOOL_DATASOURCES_JSON", "{invalid json")
    assert load_configured_sql_datasources() == []
    monkeypatch.setenv("SQL_TOOL_DATASOURCES_JSON", '["not-a-dict"]')
    assert load_configured_sql_datasources() == []
    monkeypatch.setenv(
        "SQL_TOOL_DATASOURCES_JSON",
        '{"bad_cfg": "str", "no_dsn": {"dsn": ""}, "ok": {"dsn": "postgresql+asyncpg://u:p@h/db"}}',
    )
    loaded = load_configured_sql_datasources()
    assert len(loaded) == 1 and loaded[0].alias == "ok"


@pytest.mark.asyncio
async def test_readonly_sql_executor_pg_session_timeout_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from typing import Any

    from app.executors import sql_tool as sql_mod

    executed_sqls: list[str] = []
    mode = ["ok"]

    class _FakeResult:
        def keys(self) -> list[str]:
            return ["id", "name", "api_secret"]

        def mappings(self) -> Any:
            return SimpleNamespace(
                fetchmany=lambda _n: [
                    {"id": 1, "name": "Alice", "api_secret": "s1"},
                    {"id": 2, "name": "Bob", "api_secret": "s2"},
                    {"id": 3, "name": "Carol", "api_secret": "s3"},
                ]
            )

    class _FakeConn:
        dialect = SimpleNamespace(name="postgresql")

        async def execute(self, stmt: Any) -> Any:
            executed_sqls.append(str(stmt))
            if mode[0] == "timeout":
                raise TimeoutError("statement timeout")
            if mode[0] == "boom":
                raise RuntimeError("connection lost")
            return _FakeResult()

    class _FakeEngine:
        def __init__(self) -> None:
            self.disposed = False

        @asynccontextmanager
        async def connect(self):
            yield _FakeConn()

        async def dispose(self) -> None:
            self.disposed = True

    engines: list[_FakeEngine] = []

    def _fake_create_engine(_dsn: str, **_kw: Any) -> _FakeEngine:
        eng = _FakeEngine()
        engines.append(eng)
        return eng

    monkeypatch.setattr(sql_mod, "create_async_engine", _fake_create_engine)

    ex = ReadOnlySqlQueryExecutor(
        [
            SqlDataSource(
                alias="bi",
                dsn="postgresql+asyncpg://ro:pw@localhost/bi",
                description="经营指标库",
                allowed_tables=frozenset({"orders"}),
            )
        ],
        max_rows=2,
        timeout_seconds=5.0,
    )
    schema = ex.schema()
    assert schema["function"]["parameters"]["properties"]["datasource"]["enum"] == [
        "bi"
    ]
    assert "orders" in schema["function"]["description"]

    # 未知数据源与策略拒绝
    unknown = await ex.execute({"datasource": "nope", "sql": "SELECT 1"})
    assert unknown["ok"] is False and "未知数据源" in unknown["error"]

    policy_denied = await ex.execute({"datasource": "bi", "sql": "DELETE FROM orders"})
    assert policy_denied["ok"] is False and "SQL 只读策略拒绝" in policy_denied["error"]

    # PostgreSQL 正常执行（设置 READ ONLY + statement_timeout + 行截断 + 敏感列脱敏）
    res = await ex.execute(
        {
            "datasource": "bi",
            "sql": "SELECT id, name, api_secret FROM orders",
            "limit": "bad",
        }
    )
    assert res["ok"] is True
    assert res["row_count"] == 2
    assert res["truncated"] is True
    assert res["rows"][0]["api_secret"] == "[MASKED]"
    assert any("SET TRANSACTION READ ONLY" in s for s in executed_sqls)
    assert any("statement_timeout = 5000" in s for s in executed_sqls)
    assert engines[-1].disposed is True

    # 超时与异常错误路径
    mode[0] = "timeout"
    t_res = await ex.execute({"datasource": "bi", "sql": "SELECT id FROM orders"})
    assert t_res["ok"] is False and "超时" in t_res["error"]

    mode[0] = "boom"
    e_res = await ex.execute({"datasource": "bi", "sql": "SELECT id FROM orders"})
    assert e_res["ok"] is False and "RuntimeError" in e_res["error"]
