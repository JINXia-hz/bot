"""事件领域服务 - 统一的事件生命周期操作。

阶段 3 引入：原版的 settle 逻辑在 orchestrator（手动结算）、orchestrator
（自动结算）、web/admin.py（API 结算）三处复制，且文案、状态、摘要生成
细节漂移。本服务统一它们为单一入口。
"""

import logging

from src.graph.data_point_repo import DataPointRepo
from src.graph.event_repo import EventRepo, EventStatus
from src.graph.query_service import QueryService
from src.engine.event_manager import EventManager

logger = logging.getLogger(__name__)


class EventService:
    """事件领域服务。

    封装"生成结算摘要 + 创建 settlement_summary dp + 翻转事件状态"
    这一原子操作，避免在 orchestrator 和 web admin 中复制粘贴。
    """

    def __init__(
        self,
        event_repo: EventRepo | None = None,
        dp_repo: DataPointRepo | None = None,
        query_service: QueryService | None = None,
        event_manager: EventManager | None = None,
    ):
        self.event_repo = event_repo or EventRepo()
        self.dp_repo = dp_repo or DataPointRepo()
        self.queries = query_service or QueryService()
        self.event_mgr = event_manager or EventManager()

    def settle(self, event_id: str) -> dict:
        """结算事件：生成摘要、关联 summary dp、翻转状态。

        Args:
            event_id: 事件 ID

        Returns:
            ``{"event_id", "title", "summary"}`` 字典

        Raises:
            ValueError: 事件不存在或不在 active 状态
        """
        event = self.event_repo.get(event_id)
        if not event:
            raise ValueError(f"事件不存在: {event_id}")
        if event.get("status") != EventStatus.ACTIVE:
            raise ValueError(
                f"事件 {event_id} 状态为 {event.get('status')}，无法结算"
            )

        dps = self.queries.event_datapoints(event_id)
        dls = self.queries.event_data_lines(event_id)
        summary = self.event_mgr.generate_summary(event, dps, dls)

        summary_dp_id = self.dp_repo.create(
            dp_type="settlement_summary",
            user_name="system",
            payload=summary,
            event_id=event_id,
        )
        self.dp_repo.link_to_event(summary_dp_id, event_id)
        self.event_repo.settle(event_id, summary_dp_id)

        logger.info(
            f"[event_service] 结算事件 {event_id}（{event.get('title')}）："
            f"{summary['total_datapoints']} 个数据点"
        )
        return {
            "event_id": event_id,
            "title": event.get("title", ""),
            "summary": summary,
            "summary_dp_id": summary_dp_id,
        }

    def cancel(self, event_id: str) -> dict:
        """取消事件：翻转状态为 cancelled。

        Raises:
            ValueError: 事件不存在或不在 active 状态
        """
        event = self.event_repo.get(event_id)
        if not event:
            raise ValueError(f"事件不存在: {event_id}")
        if event.get("status") != EventStatus.ACTIVE:
            raise ValueError(
                f"事件 {event_id} 状态为 {event.get('status')}，无法取消"
            )

        self.event_repo.cancel(event_id)
        logger.info(f"[event_service] 取消事件 {event_id}（{event.get('title')}）")
        return {"event_id": event_id, "title": event.get("title", "")}
