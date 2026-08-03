"""定时任务调度器。

使用 APScheduler 管理后台任务：
  - 每 30 秒检查到期的定时回复
  - 每 60 秒检查事件自动结算
  - 每 10 分钟清理过期的无向消息

阶段 4 修复 Bug #1：原版 scheduler 仅 log 定时消息，
从未真正发送到群。本版引入 ``set_sender`` 注入异步发送回调，
定时消息和自动结算通知会真正投递。
"""

import os
import logging
from typing import Awaitable, Callable, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

# 发送回调类型：(group_id, message) -> coroutine
SenderFn = Callable[[str, str], Awaitable[None]]


class Scheduler:
    """定时任务管理器。

    通过 ``set_sender`` 注入异步发送函数后，定时回复 / 自动结算通知会
    真正发送到群；未注入时退化为仅记日志（向后兼容）。
    """

    def __init__(self, orchestrator):
        self.orchestrator = orchestrator
        self._scheduler: AsyncIOScheduler | None = None
        self._sender: Optional[SenderFn] = None

    def set_sender(self, sender: SenderFn) -> None:
        """注入异步发送回调。

        Args:
            sender: ``async def send(group_id: str, message: str) -> None``
        """
        self._sender = sender

    async def _deliver(self, group_id: str, messages: list[str], kind: str) -> None:
        """把消息真正投递到群（若有 sender），否则只记日志。"""
        if not messages:
            return
        logger.info(f"[scheduler] {kind}: {len(messages)} 条待发送")
        for msg in messages:
            preview = msg[:100]
            if self._sender is None:
                logger.warning(
                    f"[scheduler] sender 未注入，{kind} 被丢弃: {preview}..."
                )
                continue
            try:
                await self._sender(group_id, msg)
            except Exception as e:
                logger.error(
                    f"[scheduler] 发送 {kind} 失败: {e}",
                    exc_info=True,
                )

    def setup(self, group_id: str) -> None:
        """注册所有定时任务。

        Args:
            group_id: 目标群号（绑定到所有 job）
        """
        self._scheduler = AsyncIOScheduler()

        # 定时回复检查间隔（秒）
        check_interval = int(os.getenv("SCHEDULED_CHECK_INTERVAL", "30"))

        # 定时回复检查
        self._scheduler.add_job(
            self._job_process_scheduled_replies,
            IntervalTrigger(seconds=check_interval),
            args=[group_id],
            id="scheduled_replies",
            name="检查定时回复",
            replace_existing=True,
        )

        # 自动结算检查
        self._scheduler.add_job(
            self._job_check_auto_settle,
            IntervalTrigger(seconds=60),
            args=[group_id],
            id="auto_settle",
            name="检查自动结算",
            replace_existing=True,
        )

        # 无向消息清理（每 10 分钟）
        retention = int(os.getenv("UNDIRECTED_RETENTION_MINUTES", "60"))
        self._scheduler.add_job(
            self._job_cleanup_undirected,
            IntervalTrigger(minutes=10),
            id="cleanup_undirected",
            name="清理过期无向消息",
            replace_existing=True,
        )

        logger.info(
            f"[scheduler] 已注册定时任务: "
            f"每{check_interval}s检查定时回复 + 每60s检查自动结算 + "
            f"每10min清理(保留{retention}min)"
        )

    async def _job_process_scheduled_replies(self, group_id: str) -> None:
        """定时任务：检查到期的定时回复并发送。"""
        try:
            messages = self.orchestrator.process_scheduled_replies()
            await self._deliver(group_id, messages, "定时回复")
        except Exception as e:
            logger.error(f"[scheduler] 定时回复检查出错: {e}", exc_info=True)

    async def _job_cleanup_undirected(self) -> None:
        """定时任务：清理过期的无向消息。"""
        try:
            retention = int(os.getenv("UNDIRECTED_RETENTION_MINUTES", "60"))
            # 复用 orchestrator 持有的 raw_msg repo，避免自建实例
            repo = getattr(self.orchestrator, "raw_msg", None)
            if repo is None:
                from src.graph.raw_message_repo import RawMessageRepo
                repo = RawMessageRepo()
            count = repo.cleanup_old_undirected(retention)
            if count > 0:
                logger.info(f"[scheduler] 清理了 {count} 条过期无向消息")
        except Exception as e:
            logger.error(f"[scheduler] 清理无向消息出错: {e}", exc_info=True)

    async def _job_check_auto_settle(self, group_id: str) -> None:
        """定时任务：检查事件自动结算（由推理引擎前向链驱动）。"""
        try:
            settle_msgs = self.orchestrator.check_auto_settle()
            await self._deliver(group_id, settle_msgs, "自动结算")
        except Exception as e:
            logger.error(f"[scheduler] 自动结算检查出错: {e}", exc_info=True)

    def start(self) -> None:
        """启动调度器。"""
        if self._scheduler:
            self._scheduler.start()
            logger.info("[scheduler] 调度器已启动")

    def shutdown(self) -> None:
        """关闭调度器。"""
        if self._scheduler:
            self._scheduler.shutdown(wait=False)
            logger.info("[scheduler] 调度器已关闭")
