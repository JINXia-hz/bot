"""测试 Scheduler 是否真正投递定时消息。

这是重构阶段 0 引入的安全网：暴露原版 scheduler 仅 log 不 send 的 Bug #1，
后续阶段 4 修复时通过此测试验证。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.pipeline.scheduler import Scheduler


class FakeOrchestrator:
    """最小化的 orchestrator mock，只暴露 scheduler 用到的方法。"""

    def __init__(self, scheduled_replies=None, auto_settle_msgs=None):
        self._scheduled = scheduled_replies or []
        self._auto = auto_settle_msgs or []

    def process_scheduled_replies(self):
        return list(self._scheduled)

    def check_auto_settle(self):
        return list(self._auto)


@pytest.mark.asyncio
async def test_process_scheduled_replies_invokes_sender():
    """定时回复到达时，scheduler 应真正调用 sender 把消息发出去。

    当前实现（阶段 0）仅 log，不存在 sender 注入机制 —— 此测试用来暴露该 Bug。
    阶段 4 修复（引入 set_sender）后此测试应自动转绿。
    """
    orch = FakeOrchestrator(scheduled_replies=["定时提醒：火锅局要开始啦"])
    sched = Scheduler(orch)

    has_sender = hasattr(sched, "set_sender")
    if not has_sender:
        # 阶段 0：scheduler 还没 sender 机制，定时消息会被静默吞掉
        pytest.fail(
            "scheduler 缺少 sender 注入机制：定时回复只 log 不发送（Bug #1）。"
            "阶段 4 会引入 set_sender(async_sender) 来修复。"
        )

    sent: list[tuple[str, str]] = []

    async def fake_send(group_id: str, msg: str) -> None:
        sent.append((group_id, msg))

    sched.set_sender(fake_send)
    await sched._job_process_scheduled_replies("g1")
    assert sent == [("g1", "定时提醒：火锅局要开始啦")]


@pytest.mark.asyncio
async def test_auto_settle_messages_invokes_sender():
    """自动结算消息也应真正通过 sender 发送。"""
    orch = FakeOrchestrator(auto_settle_msgs=["火锅局已自动结算"])
    sched = Scheduler(orch)

    has_sender = hasattr(sched, "set_sender")
    if not has_sender:
        pytest.fail(
            "scheduler 缺少 sender 注入机制：自动结算消息只 log 不发送（Bug #1）。"
        )

    sent: list[tuple[str, str]] = []

    async def fake_send(group_id: str, msg: str) -> None:
        sent.append((group_id, msg))

    sched.set_sender(fake_send)
    await sched._job_check_auto_settle("g1")
    assert sent == [("g1", "火锅局已自动结算")]


def test_setup_registers_three_jobs():
    """setup 应注册三个定时任务（回复/结算/清理）。"""
    orch = FakeOrchestrator()
    sched = Scheduler(orch)
    sched.setup("g1")

    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    assert isinstance(sched._scheduler, AsyncIOScheduler)
    jobs = sched._scheduler.get_jobs()
    job_ids = {j.id for j in jobs}
    assert "scheduled_replies" in job_ids
    assert "auto_settle" in job_ids
    assert "cleanup_undirected" in job_ids


def test_start_shutdown_idempotent_when_not_setup():
    """未 setup 时 start/shutdown 应安全无操作。"""
    orch = FakeOrchestrator()
    sched = Scheduler(orch)
    # 未 setup：scheduler 为 None
    sched.start()
    sched.shutdown()
    assert sched._scheduler is None
