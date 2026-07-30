"""时间工具。

全项目唯一的时间来源：一律使用 UTC aware datetime，
序列化为 ISO 8601 字符串（带 +00:00 偏移）。
"""

from datetime import UTC, datetime


def now() -> datetime:
    """当前 UTC 时间（aware）。"""
    return datetime.now(UTC)


def to_iso(dt: datetime) -> str:
    """序列化为 ISO 8601 字符串。"""
    return dt.isoformat()


def parse_iso(s: str) -> datetime:
    """解析 ISO 8601 字符串。naive 输入一律按 UTC 解释。"""
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt
