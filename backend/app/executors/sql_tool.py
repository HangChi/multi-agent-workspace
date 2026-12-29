"""受控只读 SQL 查询工具：`sql_query`（BI / 运营数据分析专用）。

五道安全防线：
1. **词法只读防火墙**：剥离注释与字符串字面量后严禁多语句（`;`）、写/DDL/提权/文件读取函数与 `FOR UPDATE` 锁；
2. **表白名单门禁**：数据源可声明 `allowed_tables`，仅放行白名单内的表（兼容 `WITH` CTE 临时表）；
3. **数据库事务只读 + 超时熔断**：PostgreSQL 下强制 `SET TRANSACTION READ ONLY` 与 `SET LOCAL statement_timeout`；
4. **行数与字节有界**：最多取回 `max_rows`（默认 200，上限 500）行并截断超长单元格；
5. **敏感列自动脱敏**：列名命中 `password`/`secret`/`token`/`ciphertext`/`phone`/`id_card` 等自动替换为 `[MASKED]`。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.executors.base import ToolExecutor

logger = structlog.get_logger(__name__)

SQL_QUERY_TOOL = "sql_query"

_FORBIDDEN_SQL_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "TRUNCATE",
        "CREATE",
        "REPLACE",
        "MERGE",
        "GRANT",
        "REVOKE",
        "COPY",
        "CALL",
        "DO",
        "EXECUTE",
        "PREPARE",
        "DEALLOCATE",
        "SET",
        "RESET",
        "LOCK",
        "VACUUM",
        "CLUSTER",
        "REINDEX",
        "LOAD",
        "OUTFILE",
        "DUMPFILE",
        "INTO",
        "PG_READ_FILE",
        "PG_READ_BINARY_FILE",
        "PG_LS_DIR",
        "PG_STAT_FILE",
        "LO_IMPORT",
        "LO_EXPORT",
        "DBLINK",
        "PG_TERMINATE_BACKEND",
        "PG_CANCEL_BACKEND",
    }
)

_SENSITIVE_COL_MARKERS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "hash",
    "ciphertext",
    "private_key",
    "credential",
    "id_card",
    "ssn",
    "phone",
    "mobile",
)

_STRING_OR_COMMENT_RE = re.compile(
    r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*[\s\S]*?\*/"
)
_CTE_NAME_RE = re.compile(
    r"\b(?:WITH(?:\s+RECURSIVE)?|,)\s+([a-zA-Z_][a-zA-Z0-9_]*)\s+AS\s*\(",
    re.IGNORECASE,
)
_TABLE_REF_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+([a-zA-Z_][a-zA-Z0-9_.\"]*)",
    re.IGNORECASE,
)
_FOR_LOCK_RE = re.compile(
    r"\bFOR\s+(?:UPDATE|NO\s+KEY\s+UPDATE|SHARE|KEY\s+SHARE)\b", re.IGNORECASE
)


class SqlPolicyError(ValueError):
    """SQL 只读策略校验失败。"""


@dataclass(frozen=True)
class SqlDataSource:
    alias: str
    dsn: str
    description: str = ""
    allowed_tables: frozenset[str] = field(default_factory=frozenset)


def _strip_comments_and_strings(sql: str) -> str:
    """将字符串字面量替换为 `''`、注释替换为空格，仅保留可执行 SQL 骨架供静态审查。"""

    def _repl(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok.startswith("'"):
            return "''"
        if tok.startswith('"'):
            return tok  # 保留双引号标识符以便表名校验
        return " "

    return _STRING_OR_COMMENT_RE.sub(_repl, sql)


def validate_readonly_sql(
    sql: str,
    *,
    allowed_tables: frozenset[str] | set[str] | None = None,
) -> str:
    """校验 SQL 严格为单条只读查询；非法时抛出 `SqlPolicyError`。"""
    cleaned = (sql or "").strip()
    if not cleaned:
        raise SqlPolicyError("sql 不能为空")
    if len(cleaned) > 16_000:
        raise SqlPolicyError("sql 长度超过 16000 字符上限")

    skeleton = _strip_comments_and_strings(cleaned).strip()
    # 允许末尾有一个分号，但不允许语句中间出现分号（拦截堆叠注入）
    if skeleton.endswith(";"):
        skeleton = skeleton[:-1].rstrip()
        cleaned = cleaned.rstrip()
        if cleaned.endswith(";"):
            cleaned = cleaned[:-1].rstrip()
    if ";" in skeleton:
        raise SqlPolicyError("禁止在单次查询中执行多条 SQL 语句")

    words = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", skeleton)
    if not words:
        raise SqlPolicyError("未检测到有效 SQL 关键字")

    first = words[0].upper()
    if first not in {"SELECT", "WITH", "EXPLAIN"}:
        raise SqlPolicyError(f"仅允许 SELECT / WITH / EXPLAIN 只读查询（收到 {first}）")
    if first == "EXPLAIN" and len(words) > 1 and words[1].upper() == "ANALYZE":
        raise SqlPolicyError("禁止执行 EXPLAIN ANALYZE（请使用纯 EXPLAIN 或 SELECT）")

    if _FOR_LOCK_RE.search(skeleton):
        raise SqlPolicyError("禁止在只读查询中使用行级锁子句（FOR UPDATE / FOR SHARE）")

    for w in words:
        up = w.upper()
        if up in _FORBIDDEN_SQL_KEYWORDS:
            raise SqlPolicyError(f"SQL 包含被只读策略禁止的关键字/函数：{up}")

    if allowed_tables:
        allowed_lower = {t.strip().lower() for t in allowed_tables if t.strip()}
        cte_names = {m.group(1).lower() for m in _CTE_NAME_RE.finditer(skeleton)}
        referenced = _TABLE_REF_RE.findall(skeleton)
        for raw_ref in referenced:
            norm = raw_ref.replace('"', "").strip().lower()
            short = norm.split(".")[-1]
            if norm in cte_names or short in cte_names:
                continue
            if norm not in allowed_lower and short not in allowed_lower:
                raise SqlPolicyError(
                    f"表 `{raw_ref}` 不在数据源允许白名单内（允许：{', '.join(sorted(allowed_lower))}）"
                )

    return cleaned


def _mask_row(row: Mapping[Any, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in row.items():
        k_str = str(key)
        low = k_str.lower()
        if any(marker in low for marker in _SENSITIVE_COL_MARKERS):
            out[k_str] = "[MASKED]"
            continue
        if isinstance(val, (datetime, date)):
            out[k_str] = val.isoformat()
        elif isinstance(val, Decimal):
            out[k_str] = float(val)
        elif isinstance(val, bytes):
            out[k_str] = f"<bytes:{len(val)}>"
        elif isinstance(val, str) and len(val) > 500:
            out[k_str] = val[:500] + "…"
        else:
            out[k_str] = val
    return out


def load_configured_sql_datasources() -> list[SqlDataSource]:
    """从配置 `SQL_TOOL_DATASOURCES_JSON` 解析已登记的受控只读数据源列表。"""
    raw = (
        os.getenv("SQL_TOOL_DATASOURCES_JSON")
        or settings.sql_tool_datasources_json
        or ""
    ).strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("sql_tool_datasources_json_invalid")
        return []
    if not isinstance(parsed, dict):
        return []
    sources: list[SqlDataSource] = []
    for alias, cfg in parsed.items():
        if not isinstance(cfg, dict):
            continue
        dsn = str(cfg.get("dsn") or "").strip()
        if not alias or not dsn:
            continue
        raw_tables = cfg.get("allowed_tables")
        allowed = (
            frozenset(str(t).strip() for t in raw_tables if str(t).strip())
            if isinstance(raw_tables, list)
            else frozenset()
        )
        sources.append(
            SqlDataSource(
                alias=str(alias).strip(),
                dsn=dsn,
                description=str(cfg.get("description") or "").strip(),
                allowed_tables=allowed,
            )
        )
    return sources


class ReadOnlySqlQueryExecutor(ToolExecutor):
    """受控只读数据库查询工具执行器。"""

    name = SQL_QUERY_TOOL
    read_only = True

    def __init__(
        self,
        datasources: list[SqlDataSource],
        *,
        max_rows: int | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self._sources: dict[str, SqlDataSource] = {s.alias: s for s in datasources}
        self._max_rows = max(
            1, min(500, int(max_rows or settings.sql_tool_max_rows or 200))
        )
        self._timeout_seconds = max(
            1.0, float(timeout_seconds or settings.sql_tool_timeout_seconds or 15.0)
        )

    def schema(self) -> dict[str, Any]:
        aliases = list(self._sources.keys())
        desc_parts = [
            f"{s.alias}（{s.description or '只读数据源'}"
            + (
                f"；允许表：{', '.join(sorted(s.allowed_tables))}"
                if s.allowed_tables
                else ""
            )
            + "）"
            for s in self._sources.values()
        ]
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "在受控只读数据源上执行 SELECT 查询以完成数据分析与运营统计。"
                    "禁止写操作、DDL 与多语句，敏感列自动脱敏。"
                    f"可用数据源：{'; '.join(desc_parts)}"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "datasource": {
                            "type": "string",
                            "enum": aliases,
                            "description": "目标只读数据源别名",
                        },
                        "sql": {
                            "type": "string",
                            "description": "单条只读 SELECT / WITH 查询语句",
                        },
                        "limit": {
                            "type": "integer",
                            "description": f"最多返回行数（1..{self._max_rows}，默认 {min(100, self._max_rows)}）",
                        },
                    },
                    "required": ["datasource", "sql"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        alias = str(arguments.get("datasource") or "").strip()
        sql_raw = str(arguments.get("sql") or "")
        source = self._sources.get(alias)
        if source is None:
            return {
                "ok": False,
                "error": f"未知数据源 {alias!r}，可选：{list(self._sources)}",
            }

        try:
            safe_sql = validate_readonly_sql(
                sql_raw, allowed_tables=source.allowed_tables or None
            )
        except SqlPolicyError as exc:
            return {"ok": False, "error": f"SQL 只读策略拒绝：{exc}"}

        try:
            req_limit = int(arguments.get("limit", min(100, self._max_rows)))
        except (TypeError, ValueError):
            req_limit = min(100, self._max_rows)
        row_cap = max(1, min(self._max_rows, req_limit))

        engine = create_async_engine(source.dsn, poolclass=NullPool)
        try:

            async def _run_query() -> tuple[list[str], list[dict[str, Any]], bool]:
                async with engine.connect() as conn:
                    dialect_name = conn.dialect.name
                    if dialect_name == "postgresql":
                        await conn.execute(text("SET TRANSACTION READ ONLY"))
                        timeout_ms = int(self._timeout_seconds * 1000)
                        await conn.execute(
                            text(f"SET LOCAL statement_timeout = {timeout_ms}")
                        )
                    result = await conn.execute(text(safe_sql))
                    columns = list(result.keys())
                    fetched = result.mappings().fetchmany(row_cap + 1)
                    truncated = len(fetched) > row_cap
                    rows = [_mask_row(r) for r in fetched[:row_cap]]
                    return columns, rows, truncated

            columns, rows, truncated = await asyncio.wait_for(
                _run_query(), timeout=self._timeout_seconds
            )
            return {
                "ok": True,
                "datasource": alias,
                "columns": columns,
                "row_count": len(rows),
                "truncated": truncated,
                "rows": rows,
            }
        except TimeoutError:
            return {
                "ok": False,
                "error": f"SQL 查询超时（>{self._timeout_seconds:.0f}s）",
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"SQL 执行失败：{type(exc).__name__}: {exc}"}
        finally:
            await engine.dispose()
