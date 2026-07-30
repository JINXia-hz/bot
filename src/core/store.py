"""数据层：kuzu 连接管理 + Node/因果边 CRUD + 全部命名查询。

图中只有一张节点表 Node 和一张因果边表 CAUSED：
  (cause)-[:CAUSED]->(effect)  表示 "effect 由 cause 推导/引发"。

查询分两类：
  - 索引列（kind / event_id / subject / created_at）在 Cypher 中过滤；
  - payload 内字段一律取出后在 Python 侧过滤（payload 只存不查）。
"""

import json
import logging
import shutil
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from kuzu import Connection, Database

from src.config import get_settings
from src.core.node import Kind, Node
from src.core.time import now, parse_iso

logger = logging.getLogger(__name__)

_DDL = [
    """
    CREATE NODE TABLE IF NOT EXISTS Node (
        id STRING PRIMARY KEY,
        kind STRING,
        event_id STRING,
        subject STRING,
        payload STRING,
        created_at TIMESTAMP
    )
    """,
    "CREATE REL TABLE IF NOT EXISTS CAUSED (FROM Node TO Node)",
]


def new_id() -> str:
    """生成唯一 ID。"""
    return uuid.uuid4().hex


# ── 连接管理（模块级单例，可注入替代） ─────────────────────

_db: Database | None = None
_conn: Connection | None = None
_lock = threading.RLock()  # kuzu Connection 非线程安全，统一在此加锁


def get_connection() -> Connection:
    """获取（或创建）全局 kuzu 连接。"""
    global _db, _conn
    if _conn is None:
        db_path = get_settings().db_path.resolve()
        logger.info(f"[store] 数据库路径: {db_path}")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _db = Database(str(db_path))
            _conn = Connection(_db)
        except RuntimeError as e:
            if not str(db_path).isascii():
                raise RuntimeError(
                    f"无法打开 kuzu 数据库: {db_path}\n"
                    "路径包含中文或特殊字符，请在 .env 中将 KUZU_DB_PATH "
                    "设置为纯英文绝对路径（例如 D:/kuzu_data/bot.kuzu）。"
                ) from e
            raise
        for stmt in _DDL:
            _conn.execute(stmt)
    return _conn


def close_connection() -> None:
    """关闭连接（测试隔离用）。"""
    global _db, _conn
    _conn = None
    _db = None


def reset_database() -> None:
    """关闭连接并删除数据库文件/目录（仅开发/测试）。"""
    import gc

    close_connection()
    gc.collect()  # 确保 kuzu Database 释放文件句柄（Windows）
    db_path = get_settings().db_path
    for candidate in (db_path, db_path.with_name(db_path.name + ".wal")):
        if candidate.is_dir():
            shutil.rmtree(candidate, ignore_errors=True)
        elif candidate.exists():
            candidate.unlink()


class Store:
    """Node 与因果边的唯一访问入口。"""

    def __init__(self, conn: Connection | None = None):
        self.conn = conn or get_connection()

    # ── 基础执行 ────────────────────────────────

    def execute(self, query: str, params: dict[str, Any] | None = None) -> Any:
        with _lock:
            return self.conn.execute(query, params or {})

    def _fetch_all(self, query: str, params: dict[str, Any] | None = None) -> list[Node]:
        result = self.execute(query, params)
        nodes = []
        while result.has_next():
            row = result.get_next()
            nodes.append(_to_node(row[0]))
        return nodes

    # ── 写入 ────────────────────────────────────

    def add(self, node: Node) -> Node:
        """持久化节点（id 缺省时自动生成）。"""
        if not node.id:
            node.id = new_id()
        self.execute(
            "CREATE (n:Node {id: $id, kind: $kind, event_id: $event_id, "
            "subject: $subject, payload: $payload, created_at: $created_at})",
            {
                "id": node.id,
                "kind": node.kind,
                "event_id": node.event_id,
                "subject": node.subject,
                "payload": json.dumps(node.payload, ensure_ascii=False),
                "created_at": _as_kuzu_ts(node.created_at),
            },
        )
        return node

    def link(self, cause_id: str, effect_id: str) -> None:
        """建立因果边：cause → effect。"""
        self.execute(
            "MATCH (a:Node {id: $a}), (b:Node {id: $b}) CREATE (a)-[:CAUSED]->(b)",
            {"a": cause_id, "b": effect_id},
        )

    def set_status(self, node_id: str, status: str) -> None:
        """推进管理类节点（event/reservation/reply）的 payload.status。

        这是节点不可变性的唯一例外，仅允许管理容器使用。
        """
        node = self.get(node_id)
        if node is None:
            raise KeyError(f"节点不存在: {node_id}")
        node.payload["status"] = status
        self.execute(
            "MATCH (n:Node {id: $id}) SET n.payload = $payload",
            {"id": node_id, "payload": json.dumps(node.payload, ensure_ascii=False)},
        )

    # ── 单点读取 ────────────────────────────────

    def get(self, node_id: str) -> Node | None:
        nodes = self._fetch_all("MATCH (n:Node) WHERE n.id = $id RETURN n", {"id": node_id})
        return nodes[0] if nodes else None

    def nodes_of(self, kind: str, event_id: str = "", limit: int = 500) -> list[Node]:
        """按 kind（可选事件）取节点，按时间升序。"""
        query = "MATCH (n:Node) WHERE n.kind = $kind"
        params: dict[str, Any] = {"kind": kind}
        if event_id:
            query += " AND n.event_id = $event_id"
            params["event_id"] = event_id
        query += " RETURN n ORDER BY n.created_at"
        nodes = self._fetch_all(query, params)
        return nodes[-limit:] if limit else nodes

    # ── 因果追溯 ────────────────────────────────

    def causes(self, node_id: str) -> list[Node]:
        """该节点的全部直接前因。"""
        return self._fetch_all(
            "MATCH (a:Node)-[:CAUSED]->(b:Node) WHERE b.id = $id RETURN a",
            {"id": node_id},
        )

    def effects(self, node_id: str) -> list[Node]:
        """该节点的全部直接后果。"""
        return self._fetch_all(
            "MATCH (a:Node)-[:CAUSED]->(b:Node) WHERE a.id = $id RETURN b",
            {"id": node_id},
        )

    # ── 消息 ────────────────────────────────────

    def interval_messages(self, group_id: str, window_minutes: int, limit: int) -> list[Node]:
        """取上一条有向消息之后的区间消息；无则回退到时间窗口。"""
        directed = self._fetch_all(
            "MATCH (n:Node) WHERE n.kind = $kind AND n.subject <> '' "
            "RETURN n ORDER BY n.created_at DESC",
            {"kind": Kind.MESSAGE},
        )
        # 找到该群最近一条有向消息
        last_directed_at: datetime | None = None
        for m in directed:
            if m.payload.get("group_id") == group_id and m.payload.get("is_directed"):
                last_directed_at = m.created_at
                break
        if last_directed_at is None:
            last_directed_at = now() - timedelta(minutes=window_minutes)

        msgs = self._fetch_all(
            "MATCH (n:Node) WHERE n.kind = $kind AND n.created_at > $since "
            "RETURN n ORDER BY n.created_at",
            {"kind": Kind.MESSAGE, "since": _as_kuzu_ts(last_directed_at)},
        )
        return [m for m in msgs if m.payload.get("group_id") == group_id][-limit:]

    def recent_by_senders(self, senders: list[str], limit_each: int) -> dict[str, list[Node]]:
        """每个发言者最近的 limit_each 条消息（时间升序）。"""
        result: dict[str, list[Node]] = {}
        for sender in senders:
            msgs = self._fetch_all(
                "MATCH (n:Node) WHERE n.kind = $kind AND n.subject = $sender "
                "RETURN n ORDER BY n.created_at DESC",
                {"kind": Kind.MESSAGE, "sender": sender},
            )
            result[sender] = list(reversed(msgs[:limit_each]))
        return result

    def cleanup_old_undirected(self, retention_minutes: int) -> int:
        """清理过期无向消息，返回清理条数。"""
        cutoff = now() - timedelta(minutes=retention_minutes)
        old = self._fetch_all(
            "MATCH (n:Node) WHERE n.kind = $kind AND n.created_at < $cutoff RETURN n",
            {"kind": Kind.MESSAGE, "cutoff": _as_kuzu_ts(cutoff)},
        )
        victims = [m for m in old if not m.payload.get("is_directed")]
        if victims:
            self.execute(
                "MATCH (n:Node) WHERE n.id IN $ids DETACH DELETE n",
                {"ids": [m.id for m in victims]},
            )
        return len(victims)

    def list_messages(
        self,
        group_id: str | None = None,
        is_directed: bool | None = None,
        limit: int = 100,
    ) -> list[Node]:
        """管理后台用：消息流筛选。"""
        msgs = self._fetch_all(
            "MATCH (n:Node) WHERE n.kind = $kind RETURN n ORDER BY n.created_at DESC",
            {"kind": Kind.MESSAGE},
        )
        out = []
        for m in msgs:
            if group_id and m.payload.get("group_id") != group_id:
                continue
            if is_directed is not None and bool(m.payload.get("is_directed")) != is_directed:
                continue
            out.append(m)
            if len(out) >= limit:
                break
        return out

    # ── 事件 ────────────────────────────────────

    def create_event(self, title: str, auto_settle_hours: int, created_by: str = "") -> Node:
        """创建事件节点（active，含自动结算时间）。"""
        auto_at = now() + timedelta(hours=auto_settle_hours)
        event = self.add(
            Node(
                kind=Kind.EVENT,
                subject=created_by,
                payload={
                    "title": title,
                    "status": "active",
                    "auto_settle_at": auto_at.isoformat(),
                },
            )
        )
        return event

    def active_events(self) -> list[Node]:
        return [e for e in self.nodes_of(Kind.EVENT) if e.payload.get("status") == "active"]

    def find_event_by_title(self, title: str, active_only: bool = True) -> Node | None:
        """按标题精确匹配事件。"""
        pool = self.active_events() if active_only else self.nodes_of(Kind.EVENT)
        for e in pool:
            if e.payload.get("title") == title:
                return e
        return None

    def find_event_like(self, title: str) -> Node | None:
        """按标题模糊匹配活跃事件（包含关系，双向）。"""
        if not title:
            return None
        for e in self.active_events():
            t = e.payload.get("title", "")
            if t and (t in title or title in t):
                return e
        return None

    def due_events(self, at: datetime) -> list[Node]:
        """到自动结算时间仍活跃的事件。"""
        out = []
        for e in self.active_events():
            raw = e.payload.get("auto_settle_at")
            if raw and parse_iso(raw) <= at:
                out.append(e)
        return out

    def event_participants(self, event_id: str) -> list[str]:
        """事件参与者（participant 节点 + 支出者并集，去重保序）。"""
        seen: list[str] = []
        for n in self.nodes_of(Kind.PARTICIPANT, event_id):
            if n.subject and n.subject not in seen:
                seen.append(n.subject)
        for n in self.nodes_of(Kind.EXPENSE, event_id):
            if n.subject and n.subject not in seen:
                seen.append(n.subject)
        return seen

    def user_active_events(self, subject: str) -> list[Node]:
        """某人参与的活跃事件。"""
        return [e for e in self.active_events() if subject in self.event_participants(e.id)]

    # ── 支出 / 余额 / 债务 ───────────────────────

    def event_expenses(self, event_id: str) -> list[Node]:
        return self.nodes_of(Kind.EXPENSE, event_id)

    def latest_balance(self, event_id: str) -> Node | None:
        balances = self.nodes_of(Kind.BALANCE, event_id)
        return balances[-1] if balances else None

    def _settled_amount_by_debt(self) -> dict[str, float]:
        """每条 debt 已被清偿的总额（按因果边 debt → debt_settled 追溯）。"""
        settled: dict[str, float] = {}
        for s in self.nodes_of(Kind.DEBT_SETTLED):
            for cause in self.causes(s.id):
                if cause.kind == Kind.DEBT:
                    settled[cause.id] = settled.get(cause.id, 0.0) + float(
                        s.payload.get("amount", 0)
                    )
        return settled

    def _outstanding(self, debts: list[Node]) -> list[dict[str, Any]]:
        """债务节点 → 未清余额列表 [{debt_id, debtor, creditor, event_id, remaining}]。"""
        settled = self._settled_amount_by_debt()
        out = []
        for d in debts:
            amount = float(d.payload.get("amount", 0))
            remaining = round(amount - settled.get(d.id, 0.0), 2)
            if remaining > 0:
                out.append(
                    {
                        "debt_id": d.id,
                        "debtor": d.payload.get("debtor", ""),
                        "creditor": d.payload.get("creditor", ""),
                        "event_id": d.event_id,
                        "remaining": remaining,
                    }
                )
        return out

    def event_debts(self, event_id: str) -> list[dict[str, Any]]:
        """事件内未清债务（已扣除清偿部分）。"""
        return self._outstanding(self.nodes_of(Kind.DEBT, event_id))

    def global_debts_between(self, debtor: str, creditor: str) -> list[dict[str, Any]]:
        """两人之间跨事件的全部未清债务（按金额升序，供穿透还款）。"""
        debts = [
            d
            for d in self.nodes_of(Kind.DEBT)
            if d.payload.get("debtor") == debtor and d.payload.get("creditor") == creditor
        ]
        return sorted(self._outstanding(debts), key=lambda x: x["remaining"])

    def global_debt_summary(self, subject: str) -> dict[str, Any]:
        """某人跨全部事件的欠款聚合。"""
        debts = [
            d
            for d in self.nodes_of(Kind.DEBT)
            if subject in (d.payload.get("debtor"), d.payload.get("creditor"))
        ]
        outstanding = self._outstanding(debts)
        total_owe = sum(x["remaining"] for x in outstanding if x["debtor"] == subject)
        total_owed = sum(x["remaining"] for x in outstanding if x["creditor"] == subject)
        return {
            "total_owe": round(total_owe, 2),
            "total_owed": round(total_owed, 2),
            "net": round(total_owed - total_owe, 2),
            "details": outstanding,
        }

    # ── 预定 / 定时回复 / 结算 ───────────────────

    def due_reservations(self, at: datetime) -> list[Node]:
        """到期且未激活的预定。"""
        out = []
        for r in self.nodes_of(Kind.RESERVATION):
            if r.payload.get("status") != "pending":
                continue
            raw = r.payload.get("time")
            if raw and parse_iso(raw) <= at:
                out.append(r)
        return out

    def due_replies(self, at: datetime) -> list[Node]:
        """到期且未发送的定时回复。"""
        out = []
        for r in self.nodes_of(Kind.REPLY):
            if r.payload.get("status") != "pending":
                continue
            raw = r.payload.get("schedule_at")
            if raw and parse_iso(raw) <= at:
                out.append(r)
        return out

    def event_settlements(self, event_id: str) -> list[Node]:
        return self.nodes_of(Kind.SETTLEMENT, event_id)

    # ── 管理后台 ────────────────────────────────

    def stats(self) -> dict[str, int]:
        """各 kind 节点数量与因果边数量。"""
        counts: dict[str, int] = {}
        result = self.execute("MATCH (n:Node) RETURN n.kind AS kind, count(*) AS cnt")
        while result.has_next():
            row = result.get_next()
            counts[row[0]] = row[1]
        edges = self.execute("MATCH ()-[r:CAUSED]->() RETURN count(r)")
        counts["_edges"] = edges.get_next()[0] if edges.has_next() else 0
        return counts

    def list_nodes(
        self,
        kind: str | None = None,
        event_id: str | None = None,
        limit: int = 100,
    ) -> list[Node]:
        """管理后台用：节点浏览。"""
        query = "MATCH (n:Node)"
        conds, params = [], {}
        if kind:
            conds.append("n.kind = $kind")
            params["kind"] = kind
        if event_id:
            conds.append("n.event_id = $event_id")
            params["event_id"] = event_id
        if conds:
            query += " WHERE " + " AND ".join(conds)
        query += " RETURN n ORDER BY n.created_at DESC"
        return self._fetch_all(query, params)[:limit]


# ── 行 ↔ Node 转换 ─────────────────────────────


def _to_node(row: dict[str, Any]) -> Node:
    raw_payload = row.get("payload") or "{}"
    try:
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) else dict(raw_payload)
    except (json.JSONDecodeError, TypeError):
        logger.warning(f"[store] 节点 {row.get('id')} payload 解析失败，按空处理")
        payload = {}
    created = row.get("created_at")
    if isinstance(created, datetime) and created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return Node(
        id=row.get("id", ""),
        kind=row.get("kind", ""),
        event_id=row.get("event_id") or "",
        subject=row.get("subject") or "",
        payload=payload,
        created_at=created if isinstance(created, datetime) else now(),
    )


def _as_kuzu_ts(dt: datetime) -> datetime:
    """kuzu TIMESTAMP 列为 naive；统一存 UTC naive。"""
    if dt.tzinfo is not None:
        return dt.astimezone(UTC).replace(tzinfo=None)
    return dt
