"""Repository 基类 - 提供 Cypher 查询执行工具。

所有 repo 继承此类以获得：
  - 统一的连接访问
  - 参数化查询执行
  - 节点/关系存在性检查
  - 通用 fetch_one/fetch_all + payload 自动解码
  - 手动事务上下文（``transaction``）
"""

import json
import logging
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable
from kuzu import Connection

from src.graph.connection import get_connection

logger = logging.getLogger(__name__)


def _new_id() -> str:
    """生成唯一 ID（UUID4 hex，32 字符）。"""
    return uuid.uuid4().hex


def _now_iso() -> str:
    """返回 ISO 8601 格式的 UTC 当前时间（字符串）。"""
    return datetime.now(timezone.utc).isoformat()


def _now_dt():
    """返回 kuzu TIMESTAMP 兼容的当前时间（naive datetime，向后兼容旧 schema）。

    注意：新代码应优先使用 now_utc()。此处保留是为了在 schema 迁移完成前
    与现有数据（naive local TIMESTAMP 列）兼容。
    """
    return datetime.now().replace(microsecond=0)


def _now_utc() -> datetime:
    """返回 tz-aware UTC datetime（去掉微秒，避免 kuzu binder 报错）。"""
    return datetime.now(timezone.utc).replace(microsecond=0)


def unpack_payload(node: dict | None) -> dict:
    """统一把节点 dict 的 payload 字段从 JSON 字符串解码为 dict。

    若 payload 已经是 dict（或不存在），原样返回（不存在的返回 {}）。
    替代散落各处的 ``json.loads(node["payload"])`` 样板。
    """
    if not node:
        return {}
    pl = node.get("payload", {})
    if isinstance(pl, str):
        try:
            decoded = json.loads(pl)
            return decoded if isinstance(decoded, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}
    return pl if isinstance(pl, dict) else {}


class BaseRepo:
    """各节点/关系表的 Repository 基类。"""

    def __init__(self, conn: Connection | None = None):
        self.conn = conn or get_connection()

    def execute(self, query: str, params: dict[str, Any] | None = None) -> Any:
        """执行一条 Cypher 查询。

        Args:
            query: Cypher 查询语句
            params: 命名参数

        Returns:
            查询结果（kuzu QueryResult，可迭代）
        """
        if params is None:
            params = {}
        return self.conn.execute(query, params)

    @contextmanager
    def transaction(self):
        """手动事务上下文。

        kuzu 的 Connection 默认 auto-commit，本上下文在退出时显式查询是否
        出错：若 with 块内抛异常，调用方应自行决定回滚策略（kuzu 当前版本
        对未提交的事务没有显式 ROLLBACK API，部分写入可能已落地）。

        本上下文的主要价值是：把多步 create+link 操作在逻辑上分组，便于
        后续升级到真正的批量事务 API，且统一异常日志。
        """
        try:
            yield self
        except Exception as e:
            logger.error(f"[db] 事务内异常（部分写入可能已落地）: {e}", exc_info=True)
            raise

    # ── 通用结果读取工具 ────────────────────────────────

    def fetch_one(self, query: str, params: dict | None = None,
                  payload_node: bool = True) -> dict | None:
        """执行查询并返回首个节点 dict（或 None）。

        Args:
            query: 应返回 ``RETURN n`` 形式的 Cypher（取 ``row[0]``）
            params: 命名参数
            payload_node: 是否把 ``payload`` 字段从 JSON 字符串解码为 dict
        """
        result = self.execute(query, params)
        if not result.has_next():
            return None
        node = dict(result.get_next()[0])
        if payload_node and "payload" in node:
            node["payload"] = unpack_payload(node)
        return node

    def fetch_all(self, query: str, params: dict | None = None,
                  payload_node: bool = True) -> list[dict]:
        """执行查询并返回所有节点 dict 列表。

        与 fetch_one 对应，自动解码 payload。
        """
        result = self.execute(query, params)
        items: list[dict] = []
        while result.has_next():
            node = dict(result.get_next()[0])
            if payload_node and "payload" in node:
                node["payload"] = unpack_payload(node)
            items.append(node)
        return items

    def exists(self, table: str, id_val: str) -> bool:
        """检查指定表中是否存在给定 ID 的节点。

        Args:
            table: 节点表名
            id_val: 节点 ID

        Returns:
            True 表示存在
        """
        result = self.execute(
            f"MATCH (n:{table}) WHERE n.id = $id RETURN n.id",
            {"id": id_val},
        )
        return result.has_next()

    @staticmethod
    def new_id() -> str:
        return _new_id()

    @staticmethod
    def now():
        """返回 kuzu TIMESTAMP 兼容的当前时间（naive datetime，向后兼容）。"""
        return _now_dt()

    @staticmethod
    def now_iso() -> str:
        """返回 ISO 8601 时间字符串（用于字符串比较等场景）。"""
        return _now_iso()

    @staticmethod
    def now_utc() -> datetime:
        """返回 tz-aware UTC datetime（推荐新代码使用）。"""
        return _now_utc()
