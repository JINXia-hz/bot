"""定时任务调度器。

三个周期任务（间隔全部来自 Settings）：
  - 定时回复检查：到期 reply → 发送到群
  - tick：激活到期预定 + 结算到期事件 → 通知发送到群
  - 无向消息清理

消息通过注入的 send 回调真正发进群（不再只进日志）。
编排器是同步的（kuzu + LLM HTTP），一律经 anyio.to_thread 移出事件循环。
"""

import logging
from collections.abc import Awaitable, Callable

import anyio
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from src.config import get_settings
from src.pipeline.orchestrator import Orchestrator

logger = logging.getLogger(__name__)

SendFunc = Callable[[str, str], Awaitable[None]]  # (group_id, text)


class Scheduler:
    """定时任务管理器。"""

    def __init__(self, orchestrator: Orchestrator, send: SendFunc | None = None):
        self.orchestrator = orchestrator
        self.send = send
        self._scheduler: AsyncIOScheduler | None = None

    def set_sender(self, send: SendFunc) -> None:
        """注入群消息发送回调（plugin 层提供）。"""
        self.send = send

    def setup(self, group_id: str) -> None:
        """注册所有定时任务（在事件循环启动后调用 start() 生效）。"""
        s = get_settings()
        self._scheduler = AsyncIOScheduler()
        jobs = [
            (
                self._job_scheduled_replies,
                IntervalTrigger(seconds=s.scheduled_check_interval),
                "scheduled_replies",
                f"每{s.scheduled_check_interval}s检查定时回复",
            ),
            (
                self._job_tick,
                IntervalTrigger(seconds=s.auto_settle_check_interval),
                "tick",
                f"每{s.auto_settle_check_interval}s检查预定激活与自动结算",
            ),
            (
                self._job_cleanup,
                IntervalTrigger(minutes=s.cleanup_interval_minutes),
                "cleanup",
                f"每{s.cleanup_interval_minutes}min清理过期消息",
            ),
        ]
        for func, trigger, job_id, name in jobs:
            self._scheduler.add_job(
                func, trigger, args=[group_id], id=job_id, name=name, replace_existing=True
            )
        logger.info(
            f"[scheduler] 已注册: {' + '.join(name for _, _, _, name in jobs)} → 群 {group_id}"
        )

    async def _deliver(self, group_id: str, messages: list[str]) -> None:
        """把消息发到群；无发送回调时告警（不再静默吞掉）。"""
        for msg in messages:
            if not msg:
                continue
            if self.send is None:
                logger.warning(f"[scheduler] 未注入发送回调，消息未投递: {msg[:80]}")
                continue
            try:
                await self.send(group_id, msg)
            except Exception as e:
                logger.error(f"[scheduler] 发送群消息失败: {e}", exc_info=True)

    async def _job_scheduled_replies(self, group_id: str) -> None:
        try:
            messages = await anyio.to_thread.run_sync(self.orchestrator.process_scheduled_replies)
            await self._deliver(group_id, messages)
        except Exception as e:
            logger.error(f"[scheduler] 定时回复检查出错: {e}", exc_info=True)

    async def _job_tick(self, group_id: str) -> None:
        try:
            messages = await anyio.to_thread.run_sync(self.orchestrator.tick)
            await self._deliver(group_id, messages)
        except Exception as e:
            logger.error(f"[scheduler] tick 出错: {e}", exc_info=True)

    async def _job_cleanup(self, group_id: str) -> None:
        try:
            count = await anyio.to_thread.run_sync(self.orchestrator.cleanup_messages)
            if count > 0:
                logger.info(f"[scheduler] 清理了 {count} 条过期无向消息")
        except Exception as e:
            logger.error(f"[scheduler] 清理消息出错: {e}", exc_info=True)

    def start(self) -> None:
        if self._scheduler:
            self._scheduler.start()
            logger.info("[scheduler] 调度器已启动")

    def shutdown(self) -> None:
        if self._scheduler:
            self._scheduler.shutdown(wait=False)
            logger.info("[scheduler] 调度器已关闭")
