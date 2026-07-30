"""集成测试：定时链路（tick、定时回复、调度器投递）。

覆盖旧系统的关键 bug：
  - 定时回复/结算通知永远发不到群里
  - 到期预定重复通知
"""

from datetime import timedelta

import pytest

from src.core.node import Kind, Node
from src.core.time import now
from src.pipeline.orchestrator import Orchestrator
from src.pipeline.scheduler import Scheduler
from tests.conftest import run_instruction


@pytest.fixture
def orchestrator(store, evaluator, mock_translator):
    return Orchestrator(store=store, translator=mock_translator, evaluator=evaluator)


def test_tick_settles_due_event(store, evaluator, orchestrator):
    # 直接创建一个自动结算时间已过的事件
    event = store.add(
        Node(
            kind=Kind.EVENT,
            subject="张三",
            payload={
                "title": "火锅局",
                "status": "active",
                "auto_settle_at": (now() - timedelta(hours=1)).isoformat(),
            },
        )
    )
    run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=100,
        category="餐饮",
        note="火锅局",
        people=["张三", "李四"],
    )

    messages = orchestrator.tick()
    assert len(messages) == 1
    assert "已结算" in messages[0]
    assert store.get(event.id).payload["status"] == "settled"
    # settlement 节点已生成
    assert store.event_settlements(event.id)


def test_tick_no_duplicate_reservation_notice(store, evaluator, orchestrator):
    """到期预定只通知一次（处理后状态推进）。"""
    run_instruction(
        store,
        evaluator,
        "add_reservation",
        user_name="张三",
        title="火锅",
        content="聚餐",
        time=(now() - timedelta(minutes=1)).isoformat(),
        people=["张三", "李四"],
        auto_settle_hours=24,
    )

    first = orchestrator.tick()
    assert any("要开始啦" in m for m in first)

    second = orchestrator.tick()
    assert not any("要开始啦" in m for m in second)  # 不再重复通知


def test_scheduled_replies_delivered(store, orchestrator):
    """到期定时回复被取出、润色并标记 sent。"""
    store.add(
        Node(
            kind=Kind.REPLY,
            payload={
                "text": "⏰ 提醒：火锅局",
                "data": {"text": "⏰ 提醒：火锅局"},
                "status": "pending",
                "schedule_at": (now() - timedelta(minutes=1)).isoformat(),
            },
        )
    )
    messages = orchestrator.process_scheduled_replies()
    assert messages == ["⏰ 提醒：火锅局"]
    assert store.due_replies(now()) == []  # 已标记 sent，不再取出


async def test_scheduler_delivers_to_group(store, orchestrator):
    """调度器把编排器产出的消息通过 send 回调发进群（旧系统只进日志）。"""
    sent: list[tuple[str, str]] = []

    async def fake_send(group_id: str, text: str):
        sent.append((group_id, text))

    store.add(
        Node(
            kind=Kind.REPLY,
            payload={
                "text": "⏰ 提醒",
                "status": "pending",
                "schedule_at": (now() - timedelta(minutes=1)).isoformat(),
            },
        )
    )
    scheduler = Scheduler(orchestrator, send=fake_send)
    await scheduler._job_scheduled_replies("g123")
    assert sent == [("g123", "⏰ 提醒")]


async def test_scheduler_warns_without_sender(store, orchestrator, caplog):
    """未注入发送回调时告警而非静默。"""
    import logging

    store.add(
        Node(
            kind=Kind.REPLY,
            payload={
                "text": "⏰ 提醒",
                "status": "pending",
                "schedule_at": (now() - timedelta(minutes=1)).isoformat(),
            },
        )
    )
    scheduler = Scheduler(orchestrator)  # 无 send
    with caplog.at_level(logging.WARNING):
        await scheduler._job_scheduled_replies("g123")
    assert any("未注入发送回调" in r.message for r in caplog.records)


def test_reservation_creates_event_and_reminder(store, evaluator):
    """预定无匹配事件时创建事件 + 定时提醒。"""
    _, created = run_instruction(
        store,
        evaluator,
        "add_reservation",
        user_name="张三",
        title="羽毛球",
        content="",
        time=(now() + timedelta(hours=3)).isoformat(),
        people=["张三", "李四"],
        auto_settle_hours=24,
    )
    kinds = [n.kind for n in created]
    assert Kind.EVENT in kinds
    assert Kind.RESERVATION in kinds
    scheduled = [n for n in created if n.kind == Kind.REPLY and n.payload.get("schedule_at")]
    assert len(scheduled) == 1
    event = store.find_event_like("羽毛球")
    assert event is not None
