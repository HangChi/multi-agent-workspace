"""SQL 查询安全辅助函数（B-05）。"""

from __future__ import annotations

LIKE_ESCAPE_CHAR = "\\"


def escape_like_contains(raw_term: str) -> str:
    """转义用户输入中的 `\\`、`%`、`_` 通配符并包裹为 `%...%` 子串匹配模式。"""
    escaped = raw_term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
