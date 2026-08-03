"""Event Repository - 事件（管理容器）的存取与生命周期管理。"""

from datetime import datetime
from typing import Any

from src.graph.base_repo import BaseRepo


class EventStatus:
    ACTIVE = "active"
    SETTLED = "settled"
    CANCELLED = "cancelled"


class EventTriggerType:
    SYSTEM = "system"
    MANUAL = "manual"


class EventRepo(BaseRepo):
    """Event 节点表 CRUD + 生命周期管理。"""

    # ── CRUD ────────────────────────────────────

    def create(self, title: str, created_by: str,
               trigger_type: str = EventTriggerType.MANUAL,
               auto_settle_at: str | None = None,
               event_id: str | None = None) -> str:
        """创建一个事件。

        Args:
            title: 事件标题
            created_by: 创建者
            trigger_type: 触发类型（system/manual）
            auto_settle_at: 自动结算时间（ISO 8601），可选
            event_id: 可选 ID

        Returns:
            事件 ID
        """
        eid = event_id or self.new_id()
        now = self.now()
        if auto_settle_at:
            auto_val = self._parse_time(auto_settle_at)
        else:
            # 未指定自动结算时间时，默认 24 小时后，避免事件刚创建就被结算
            from datetime import timedelta
            auto_val = now + timedelta(hours=24)
        self.execute("""
            CREATE (e:Event {
                id: $id,
                title: $title,
                status: $status,
                trigger_type: $trigger_type,
                auto_settle_at: $auto_settle_at,
                settled_at: $settled_at,
                summary_dp_id: $summary_dp_id,
                created_by: $created_by,
                created_at: $now
            })
        """, {
            "id": eid,
            "title": title,
            "status": EventStatus.ACTIVE,
            "trigger_type": trigger_type,
            "auto_settle_at": auto_val,
            "settled_at": None,
            "summary_dp_id": "",
            "created_by": created_by,
            "now": now,
        })
        return eid

    def get(self, event_id: str) -> dict | None:
        """获取单个事件。

        .. deprecated:: 请用 ``QueryService.get_event``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).get_event(event_id)

    def settle(self, event_id: str, summary_dp_id: str) -> None:
        """结算事件：设置状态为 settled，关联统合数据点。"""
        now = self.now()
        self.execute("""
            MATCH (e:Event {id: $id})
            SET e.status = $status,
                e.settled_at = $now,
                e.summary_dp_id = $summary_dp_id
        """, {
            "id": event_id,
            "status": EventStatus.SETTLED,
            "now": now,
            "summary_dp_id": summary_dp_id,
        })

    def cancel(self, event_id: str) -> None:
        """取消事件。"""
        now = self.now()
        self.execute("""
            MATCH (e:Event {id: $id})
            SET e.status = $status, e.settled_at = $now
        """, {
            "id": event_id,
            "status": EventStatus.CANCELLED,
            "now": now,
        })

    @staticmethod
    def _parse_time(value: Any) -> datetime:
        """将字符串或 datetime 统一解析为 datetime。"""
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            from datetime import datetime as _dt
            # 尝试解析 ISO 格式，并统一为 offset-naive datetime
            parsed = _dt.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.replace(tzinfo=None)
            return parsed
        raise TypeError(f"不支持的时间类型: {type(value)}")

    # ── 查询（阶段 1：委托给 QueryService，避免重复实现） ─────

    def list_active(self) -> list[dict]:
        """查询所有活跃事件。

        .. deprecated::
            查询逻辑已统一到 ``QueryService.active_events``。本方法保留以兼容
            上层调用，新代码请直接用 ``QueryService``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).active_events()

    def list_active_by_user(self, user_name: str) -> list[dict]:
        """查询某用户参与的活跃事件。

        .. deprecated:: 请用 ``QueryService.user_active_events``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).user_active_events(user_name)

    def get_due_events(self) -> list[dict]:
        """查询所有需要自动结算的事件。

        .. deprecated:: 请用 ``QueryService.event_due_for_settle``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).event_due_for_settle()