"""图查询服务 - 所有读取查询的单一真相源。

本模块合并了原 ``GraphSearcher`` + 各 repo 中的非 CRUD 查询 +
``ContextAssembler`` 的内联 Cypher。这样消除了"三处重复 Cypher"的结构杂乱：

  - 规则引擎通过 ``Clause.graph(query_name, ...)`` 调用
  - Orchestrator / Admin 直接调用具体方法
  - ContextAssembler 调用 ``active_events_light`` 等

设计原则：
  - 纯检索层，不含业务规则（如"小债先还"的排序已移到 action_handler）
  - 所有 payload 字段自动解码（通过 ``unpack_payload``）
  - 时间比较统一用 naive datetime（与现有 TIMESTAMP 列存数据一致）；
    后续 schema 升级到 UTC tz-aware 后再切换为 ``now_utc``
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from kuzu import Connection

from src.graph.connection import get_connection
from src.graph.base_repo import unpack_payload

logger = logging.getLogger(__name__)


def _now_naive() -> datetime:
    """与现有 TIMESTAMP 列一致的 naive datetime（写入用 now()，比较也应一致）。"""
    return datetime.now().replace(microsecond=0)


def _now_iso() -> str:
    """UTC ISO 字符串（仅用于与字符串形式存储的时间比较，向后兼容）。"""
    return datetime.now(timezone.utc).isoformat()


class QueryService:
    """图数据库读取查询的统一入口。

    历史上查询散落在 ``GraphSearcher``（规则引擎用）、各 ``*Repo``（上层用）、
    ``ContextAssembler``（LLM 上下文用）三处，导致 7+ 处逐字重复且发生漂移
    （例如时区不一致）。本类合并它们为单一真相源。

    所有方法返回 dict 或 list[dict]，payload 字段已自动解码。
    """

    def __init__(self, conn: Connection | None = None):
        self.conn = conn or get_connection()

    # ── 查询分发（供规则引擎 ``Clause.graph`` 调用） ─────────

    def execute(self, query_name: str, params: dict[str, Any]) -> Any:
        """按名字分发到具体查询方法。

        规则引擎通过 ``getattr`` 反射调用 ``_q_<name>``。
        """
        method = getattr(self, f"_q_{query_name}", None)
        if method is None:
            raise ValueError(f"未知图查询: {query_name}")
        return method(params)

    # ═══════════════════════════════════════════════════
    # 内部工具
    # ═══════════════════════════════════════════════════

    def _fetch_all_nodes(self, query: str, params: dict | None = None) -> list[dict]:
        """执行查询，返回节点 dict 列表，payload 自动解码。"""
        result = self.conn.execute(query, params or {})
        items: list[dict] = []
        while result.has_next():
            node = dict(result.get_next()[0])
            if "payload" in node:
                node["payload"] = unpack_payload(node)
            items.append(node)
        return items

    def _fetch_one_node(self, query: str, params: dict | None = None) -> dict | None:
        """执行查询，返回首个节点 dict（或 None），payload 自动解码。"""
        result = self.conn.execute(query, params or {})
        if not result.has_next():
            return None
        node = dict(result.get_next()[0])
        if "payload" in node:
            node["payload"] = unpack_payload(node)
        return node

    # ═══════════════════════════════════════════════════
    # 事件类查询
    # ═══════════════════════════════════════════════════

    def get_event(self, event_id: str) -> dict | None:
        """按 id 获取事件（合并原 ``EventRepo.get`` + ``_q_get_event``）。"""
        if not event_id:
            return None
        return self._fetch_one_node(
            "MATCH (e:Event {id: $id}) RETURN e",
            {"id": event_id},
        )

    def find_event_by_title(self, title: str) -> dict | None:
        """按标题精确匹配（注意：非模糊）。

        历史命名是 ``find_event_by_title``，docstring 曾误标"模糊搜索"。
        实际 Cypher 是 ``e.title = $title``。模糊搜索请用 ``find_event_like``。
        """
        if not title:
            return None
        return self._fetch_one_node(
            "MATCH (e:Event) WHERE e.title = $title RETURN e LIMIT 1",
            {"title": title},
        )

    def find_event_like(self, title: str) -> dict | None:
        """按标题模糊匹配（CONTAINS），仅限 active 事件。"""
        if not title:
            return None
        return self._fetch_one_node(
            "MATCH (e:Event) "
            "WHERE e.title CONTAINS $title AND e.status = 'active' "
            "RETURN e ORDER BY e.created_at DESC LIMIT 1",
            {"title": title},
        )

    def active_events(self) -> list[dict]:
        """所有 active 事件（合并原 ``EventRepo.list_active`` + ``_q_active_events``）。"""
        return self._fetch_all_nodes(
            "MATCH (e:Event {status: 'active'}) RETURN e ORDER BY e.created_at ASC"
        )

    def user_active_events(self, user_name: str) -> list[dict]:
        """用户参与的 active 事件。

        实现：先查用户 dp 的 event_id 集合，再匹配 active 事件
        （DataPoint 不再通过 BELONGS_TO 边连接 Event，改用 event_id 字段）。
        """
        if not user_name:
            return []
        # 子查询取用户涉及的 event_id，再过滤 active
        result = self.conn.execute(
            "MATCH (dp:DataPoint {user_name: $user}) "
            "WITH DISTINCT dp.event_id AS eid "
            "MATCH (e:Event {id: eid, status: 'active'}) "
            "RETURN e ORDER BY e.created_at ASC",
            {"user": user_name},
        )
        items = []
        while result.has_next():
            node = dict(result.get_next()[0])
            items.append(node)
        return items

    def events_for_person(self, user_name: str) -> list[dict]:
        """``user_active_events`` 的语义别名（仅返回 id/title 轻量字段）。"""
        if not user_name:
            return []
        result = self.conn.execute(
            "MATCH (dp:DataPoint {user_name: $user}) "
            "WITH DISTINCT dp.event_id AS eid "
            "MATCH (e:Event {id: eid, status: 'active'}) "
            "RETURN DISTINCT e.id AS eid, e.title AS etitle, e.created_at AS ts "
            "ORDER BY ts ASC",
            {"user": user_name},
        )
        items = []
        while result.has_next():
            eid, etitle, _ts = result.get_next()
            items.append({"id": eid, "title": str(etitle)})
        return items

    def event_due_for_settle(self) -> list[dict]:
        """所有到期需要自动结算的 active 事件。

        统一用 naive datetime 比较（与 EventRepo 列存数据一致），
        修复原 ``_q_event_due_for_settle``（用 UTC ISO）vs
        ``EventRepo.get_due_events``（用 naive）的时区分裂。
        """
        now = _now_naive()
        return self._fetch_all_nodes(
            "MATCH (e:Event {status: 'active'}) "
            "WHERE e.auto_settle_at IS NOT NULL AND e.auto_settle_at <= $now "
            "RETURN e ORDER BY e.auto_settle_at ASC",
            {"now": now},
        )

    # ── 以下为兼容 ``_q_*`` 反射调用的薄包装 ──────────────

    def _q_get_event(self, params: dict) -> dict | None:
        return self.get_event(params.get("event_id", ""))

    def _q_find_event_by_title(self, params: dict) -> dict | None:
        return self.find_event_by_title(params.get("title", ""))

    def _q_find_event_like(self, params: dict) -> dict | None:
        return self.find_event_like(params.get("title", ""))

    def _q_active_events(self, params: dict) -> list[dict]:
        return self.active_events()

    def _q_user_active_events(self, params: dict) -> list[dict]:
        return self.user_active_events(params.get("user_name", ""))

    def _q_events_for_person(self, params: dict) -> list[dict]:
        return self.events_for_person(params.get("user_name", ""))

    def _q_event_due_for_settle(self, params: dict) -> list[dict]:
        return self.event_due_for_settle()

    def _q_event_due_settle(self, params: dict) -> list[dict]:
        """规则引擎 settlement_rules 使用的 query_name 别名。"""
        return self.event_due_for_settle()

    # ═══════════════════════════════════════════════════
    # DataPoint 类查询
    # ═══════════════════════════════════════════════════

    def get_datapoint(self, dp_id: str) -> dict | None:
        """按 id 获取数据点（合并原 ``DataPointRepo.get`` + ``_q_get_datapoint``）。"""
        if not dp_id:
            return None
        return self._fetch_one_node(
            "MATCH (dp:DataPoint {id: $id}) RETURN dp",
            {"id": dp_id},
        )

    def event_datapoints(self, event_id: str) -> list[dict]:
        """事件下所有数据点（通过 dp.event_id 字段匹配，不再走 BELONGS_TO）。"""
        if not event_id:
            return []
        return self._fetch_all_nodes(
            "MATCH (dp:DataPoint {event_id: $eid}) "
            "RETURN dp ORDER BY dp.created_at ASC",
            {"eid": event_id},
        )

    def event_expenses(self, event_id: str) -> list[dict]:
        """事件下所有 expense 数据点。"""
        if not event_id:
            return []
        return self._fetch_all_nodes(
            "MATCH (dp:DataPoint {dp_type: 'expense', event_id: $eid}) "
            "RETURN dp ORDER BY dp.created_at ASC",
            {"eid": event_id},
        )

    def event_participants(self, event_id: str) -> list[str]:
        """事件所有参与者（去重，只统计人类数据点）。"""
        if not event_id:
            return []
        result = self.conn.execute(
            "MATCH (dp:DataPoint {event_id: $eid}) "
            "WHERE dp.dp_type IN ['expense', 'income', 'participant_entry'] "
            "RETURN DISTINCT dp.user_name",
            {"eid": event_id},
        )
        users = []
        while result.has_next():
            users.append(str(result.get_next()[0]))
        return users

    def user_datapoints(self, user_name: str, limit: int = 20) -> list[dict]:
        """用户最近 N 条数据点（按时间正序返回）。"""
        if not user_name:
            return []
        limit = int(limit)
        items = self._fetch_all_nodes(
            "MATCH (dp:DataPoint {user_name: $user}) "
            "RETURN dp ORDER BY dp.created_at DESC LIMIT $limit",
            {"user": user_name, "limit": limit},
        )
        return list(reversed(items))

    def user_latest_dp(self, user_name: str) -> dict | None:
        """用户最新数据点。"""
        items = self.user_datapoints(user_name, limit=1)
        return items[0] if items else None

    def user_data_line_chain(self, user_name: str, limit: int = 30) -> list[dict]:
        """用户的数据线因果链。"""
        if not user_name:
            return []
        result = self.conn.execute(
            "MATCH (a:DataPoint {user_name: $user})-[dl:DATA_LINE]->(b:DataPoint) "
            "RETURN a.id, a.dp_type, b.id, b.dp_type, dl.created_at, dl.action_log_id "
            "ORDER BY dl.created_at DESC LIMIT $limit",
            {"user": user_name, "limit": int(limit)},
        )
        lines = []
        while result.has_next():
            row = result.get_next()
            lines.append({
                "from_id": row[0], "from_type": row[1],
                "to_id": row[2], "to_type": row[3],
                "created_at": row[4], "action_log_id": row[5],
            })
        return lines

    def event_data_lines(self, event_id: str) -> list[dict]:
        """事件下所有数据线（合并原 ``DataPointRepo.get_data_lines_for_event``）。"""
        if not event_id:
            return []
        result = self.conn.execute(
            "MATCH (a:DataPoint)-[dl:DATA_LINE]->(b:DataPoint) "
            "WHERE dl.event_id = $eid "
            "RETURN a.id, a.dp_type, a.user_name, b.id, b.dp_type, b.user_name, "
            "       dl.action_log_id, dl.created_at "
            "ORDER BY dl.created_at ASC",
            {"eid": event_id},
        )
        lines = []
        while result.has_next():
            r = result.get_next()
            lines.append({
                "from_id": r[0], "from_type": r[1], "from_user": r[2],
                "to_id": r[3], "to_type": r[4], "to_user": r[5],
                "action_log_id": r[6], "created_at": r[7],
            })
        return lines

    def user_in_event(self, user_name: str, event_id: str) -> dict | None:
        """检查用户是否在某事件中有数据点（通过字段匹配）。"""
        if not user_name or not event_id:
            return None
        result = self.conn.execute(
            "MATCH (dp:DataPoint {user_name: $user, event_id: $eid}) "
            "RETURN dp LIMIT 1",
            {"user": user_name, "eid": event_id},
        )
        if result.has_next():
            return {"user_name": user_name, "event_id": event_id}
        return None

    # ── ``_q_*`` 反射包装 ───────────────────────────────

    def _q_get_datapoint(self, params: dict) -> dict | None:
        return self.get_datapoint(params.get("dp_id", ""))

    def _q_event_datapoints(self, params: dict) -> list[dict]:
        return self.event_datapoints(params.get("event_id", ""))

    def _q_event_expenses(self, params: dict) -> list[dict]:
        return self.event_expenses(params.get("event_id", ""))

    def _q_event_participants(self, params: dict) -> list[str]:
        return self.event_participants(params.get("event_id", ""))

    def _q_user_datapoints(self, params: dict) -> list[dict]:
        return self.user_datapoints(
            params.get("user_name", ""),
            int(params.get("limit", 20)),
        )

    def _q_user_latest_dp(self, params: dict) -> dict | None:
        return self.user_latest_dp(params.get("user_name", ""))

    def _q_user_data_line_chain(self, params: dict) -> list[dict]:
        return self.user_data_line_chain(
            params.get("user_name", ""),
            int(params.get("limit", 30)),
        )

    def _q_event_data_lines(self, params: dict) -> list[dict]:
        return self.event_data_lines(params.get("event_id", ""))

    def _q_user_in_event(self, params: dict) -> dict | None:
        return self.user_in_event(
            params.get("user_name", ""),
            params.get("event_id", ""),
        )

    # ═══════════════════════════════════════════════════
    # 预定类查询
    # ═══════════════════════════════════════════════════

    def pending_reservations(self) -> list[dict]:
        """所有待处理且到期的预定数据点。

        注意：``time`` 字段存在 JSON payload 中，kuzu 无法服务端过滤，
        因此取全部后 Python 过滤。schema 升级后可改为 ``res_time`` 列下推。
        """
        now = _now_iso()
        items = self._fetch_all_nodes(
            "MATCH (dp:DataPoint {dp_type: 'reservation'}) "
            "RETURN dp ORDER BY dp.created_at ASC"
        )
        return [
            dp for dp in items
            if dp["payload"].get("time", "") and dp["payload"]["time"] <= now
        ]

    def _q_pending_reservations(self, params: dict) -> list[dict]:
        return self.pending_reservations()

    def _q_reservation_due(self, params: dict) -> list[dict]:
        """``pending_reservations`` 的别名（规则引擎使用）。"""
        return self.pending_reservations()

    # ═══════════════════════════════════════════════════
    # 余额/债务类查询
    # ═══════════════════════════════════════════════════

    def latest_balance_in_event(self, event_id: str) -> dict | None:
        """事件下最新的 balance 数据点。"""
        if not event_id:
            return None
        return self._fetch_one_node(
            "MATCH (dp:DataPoint {dp_type: 'balance', event_id: $eid}) "
            "RETURN dp ORDER BY dp.created_at DESC LIMIT 1",
            {"eid": event_id},
        )

    def debt_dps_for_event(self, event_id: str) -> list[dict]:
        """事件下所有债务 dp。"""
        if not event_id:
            return []
        return self._fetch_all_nodes(
            "MATCH (dp:DataPoint {dp_type: 'debt', event_id: $eid}) "
            "RETURN dp ORDER BY dp.created_at ASC",
            {"eid": event_id},
        )

    def _q_latest_balance_in_event(self, params: dict) -> dict | None:
        return self.latest_balance_in_event(params.get("event_id", ""))

    def _q_debt_dps_for_event(self, params: dict) -> list[dict]:
        return self.debt_dps_for_event(params.get("event_id", ""))

    def _q_debt_in_event(self, params: dict) -> list[dict]:
        """``debt_dps_for_event`` 的别名（规则引擎 aa_rules 使用）。"""
        return self.debt_dps_for_event(params.get("event_id", ""))

    # ═══════════════════════════════════════════════════
    # 跨事件穿透查询
    # ═══════════════════════════════════════════════════

    def global_debts_between(self, debtor: str, creditor: str) -> list[dict]:
        """两人之间跨所有 active 事件的债务。

        返回升序排列的债务列表（不在此处做"小债先还"业务判断；
        穿透还款的排序由 ``action_handler._h_repay_with_overflow`` 负责）。

        过滤掉 ``status='settled'`` 的 debt dp（已被穿透还款取代），
        避免幽灵债务。
        """
        if not debtor or not creditor:
            return []
        result = self.conn.execute(
            "MATCH (dp:DataPoint {dp_type: 'debt'}), (e:Event {status: 'active'}) "
            "WHERE dp.event_id = e.id "
            "RETURN dp, e.id, e.title ORDER BY dp.created_at ASC"
        )
        items = []
        while result.has_next():
            node, eid, etitle = result.get_next()
            pl = node.get("payload", "{}")
            if isinstance(pl, str):
                try:
                    pl = json.loads(pl)
                except (json.JSONDecodeError, TypeError):
                    pl = {}
            d_debtor = pl.get("debtor", "")
            d_creditor = pl.get("creditor", "")
            status = pl.get("status", "")
            if d_debtor == debtor and d_creditor == creditor and status != "settled":
                items.append({
                    "event_id": eid,
                    "event_title": str(etitle),
                    "amount": float(pl.get("amount", 0)),
                    "dp_id": node.get("id", ""),
                })
        return items

    def global_owes_summary(self, user_name: str) -> dict | None:
        """某人跨所有 active 事件的债务汇总。

        返回 ``{total_owe, total_owed, net, details}`` 或 None（无债务）。
        """
        if not user_name:
            return None
        result = self.conn.execute(
            "MATCH (dp:DataPoint {dp_type: 'debt'}), (e:Event {status: 'active'}) "
            "WHERE dp.event_id = e.id "
            "RETURN dp, e.title"
        )
        total_owe = 0.0
        total_owed = 0.0
        details = []
        while result.has_next():
            node, etitle = result.get_next()
            pl = node.get("payload", "{}")
            if isinstance(pl, str):
                try:
                    pl = json.loads(pl)
                except (json.JSONDecodeError, TypeError):
                    pl = {}
            debtor = pl.get("debtor", "")
            creditor = pl.get("creditor", "")
            amount = float(pl.get("amount", 0))
            status = pl.get("status", "")
            if status == "settled":
                continue
            if debtor == user_name:
                total_owe += amount
                details.append({
                    "event": str(etitle), "direction": "owe",
                    "counterparty": creditor, "amount": amount,
                })
            elif creditor == user_name:
                total_owed += amount
                details.append({
                    "event": str(etitle), "direction": "owed",
                    "counterparty": debtor, "amount": amount,
                })
        if total_owe == 0 and total_owed == 0:
            return None
        return {
            "total_owe": round(total_owe, 2),
            "total_owed": round(total_owed, 2),
            "net": round(total_owed - total_owe, 2),
            "details": details,
        }

    def _q_global_debts_between(self, params: dict) -> list[dict]:
        return self.global_debts_between(
            params.get("debtor", ""),
            params.get("creditor", ""),
        )

    def _q_global_owes_summary(self, params: dict) -> dict | None:
        return self.global_owes_summary(params.get("user_name", ""))

    # ═══════════════════════════════════════════════════
    # 触发器查询（前向链定时使用）
    # ═══════════════════════════════════════════════════

    def active_events_with_new_expenses(self) -> list[dict]:
        """有新增支出但尚未更新 balance 的活跃事件。"""
        result = self.conn.execute(
            "MATCH (e:Event {status: 'active'}) "
            "MATCH (exp:DataPoint {dp_type: 'expense', event_id: e.id}) "
            "OPTIONAL MATCH (bal:DataPoint {dp_type: 'balance', event_id: e.id}) "
            "WITH e, COUNT(DISTINCT exp) AS exp_count, COUNT(DISTINCT bal) AS bal_count "
            "WHERE exp_count > bal_count "
            "RETURN e"
        )
        items = []
        while result.has_next():
            node = dict(result.get_next()[0])
            items.append(node)
        return items

    def _q_active_events_with_new_expenses(self, params: dict) -> list[dict]:
        return self.active_events_with_new_expenses()

    # ═══════════════════════════════════════════════════
    # ActionLog 查询（按字段，不走关系边）
    # ═══════════════════════════════════════════════════
    # 方案 B 精简：原 PRODUCED/CONSUMED/GENERATED/TRIGGERED 四条关系边
    # 已删除（只写不读）。如需追溯"某个 FL 是哪个 action 产出的"，
    # 用 FormalLanguage.parent_log_id 列字段查；如需"某个 dp 属于哪次
    # action"，用 DATA_LINE.action_log_id 属性溯源。

    def logs_for_event(self, event_id: str) -> list[dict]:
        """事件下所有行动日志（按 event_id 列字段查，不走关系边）。"""
        if not event_id:
            return []
        result = self.conn.execute(
            "MATCH (log:ActionLog {event_id: $event_id}) "
            "RETURN log ORDER BY log.created_at ASC",
            {"event_id": event_id},
        )
        logs = []
        while result.has_next():
            logs.append(dict(result.get_next()[0]))
        return logs

    # ═══════════════════════════════════════════════════
    # LLM 上下文专用查询（合并原 ContextAssembler 内联 Cypher）
    # ═══════════════════════════════════════════════════

    def active_events_with_participants(self, limit: int = 10) -> list[dict]:
        """活跃事件 + 参与者列表（轻量版，供 LLM 上下文）。

        合并原 ``ContextAssembler._active_events_light``。
        """
        result = self.conn.execute(
            "MATCH (e:Event {status: 'active'}) "
            "MATCH (dp:DataPoint {event_id: e.id}) "
            "WHERE dp.dp_type IN ['expense', 'income', 'participant_entry'] "
            "WITH e, COLLECT(DISTINCT dp.user_name) AS users "
            "RETURN e.id, e.title, users "
            "ORDER BY e.created_at DESC LIMIT $limit",
            {"limit": int(limit)},
        )
        items = []
        while result.has_next():
            eid, title, users = result.get_next()
            items.append({
                "id": eid,
                "title": str(title),
                "participants": list(users) if users else [],
            })
        return items

    def user_active_events_detailed(self, user_name: str, limit: int = 5) -> list[dict]:
        """用户参与的活跃事件（含数据点数量等详细信息）。

        合并原 ``ContextAssembler._active_events``。
        """
        if not user_name:
            return []
        result = self.conn.execute(
            "MATCH (dp:DataPoint {user_name: $user}) "
            "WITH DISTINCT dp.event_id AS eid "
            "MATCH (e:Event {id: eid, status: 'active'}) "
            "OPTIONAL MATCH (sub:DataPoint {event_id: e.id}) "
            "WITH e, COUNT(DISTINCT sub) AS dp_count "
            "RETURN e.title, e.trigger_type, e.auto_settle_at, "
            "       dp_count, e.created_at, e.created_by, e.id "
            "ORDER BY e.created_at DESC LIMIT $limit",
            {"user": user_name, "limit": int(limit)},
        )
        items = []
        while result.has_next():
            row = result.get_next()
            items.append({
                "title": row[0],
                "trigger_type": row[1],
                "auto_settle_at": row[2],
                "dp_count": row[3],
                "created_at": row[4],
                "created_by": row[5],
                "id": row[6],
            })
        return items

    def pending_bills(self, user_name: str, limit: int = 10) -> list[dict]:
        """用户的待付账单。

        注意：``status`` 字段在 payload 中，无法服务端过滤。
        """
        if not user_name:
            return []
        items = self._fetch_all_nodes(
            "MATCH (dp:DataPoint {dp_type: 'bill_item', user_name: $user}) "
            "RETURN dp ORDER BY dp.created_at DESC LIMIT $limit",
            {"user": user_name, "limit": int(limit)},
        )
        return [dp for dp in items if dp["payload"].get("status") == "pending"]

    def recent_events(self, limit: int = 5) -> list[dict]:
        """群内最近事件（不限用户、不限状态）。"""
        result = self.conn.execute(
            "MATCH (e:Event) "
            "RETURN e.title, e.status, e.created_by, e.created_at, e.auto_settle_at "
            "ORDER BY e.created_at DESC LIMIT $limit",
            {"limit": int(limit)},
        )
        items = []
        while result.has_next():
            title, status, creator, created, auto = result.get_next()
            items.append({
                "title": title,
                "status": status,
                "created_by": creator,
                "created_at": created,
                "auto_settle_at": auto,
            })
        return items

    def pending_instructions(self) -> list[dict]:
        """所有待执行的指令 FL（合并原 ``FormalLanguageRepo.list_pending_instructions``）。"""
        from src.graph.formal_language_repo import FLCategory, FLStatus
        return self._fetch_all_nodes(
            "MATCH (fl:FormalLanguage {status: $status}) "
            "WHERE fl.category IN [$cat_event, $cat_instr] "
            "RETURN fl ORDER BY fl.created_at ASC",
            {
                "status": FLStatus.PENDING,
                "cat_event": FLCategory.EVENT_MANAGEMENT,
                "cat_instr": FLCategory.GENERAL_INSTRUCTION,
            },
        )

    def due_scheduled_fls(self) -> list[dict]:
        """所有到期的定时回复 FL。

        schedule_at 存在 payload 中，无法服务端过滤，取全部后 Python 过滤。
        """
        from src.graph.formal_language_repo import FLStatus
        items = self._fetch_all_nodes(
            "MATCH (fl:FormalLanguage {status: $status}) "
            "RETURN fl ORDER BY fl.created_at ASC",
            {"status": FLStatus.SCHEDULED},
        )
        now = _now_iso()
        return [
            fl for fl in items
            if fl["payload"].get("schedule_at", "")
            and fl["payload"]["schedule_at"] <= now
        ]
