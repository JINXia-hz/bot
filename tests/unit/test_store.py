"""Store 数据层测试（内存级临时 kuzu 库）。"""

from datetime import timedelta

from src.core.node import Kind, Node
from src.core.time import now


def _msg(store, content, sender="张三", group="g1", directed=False, at=None):
    node = Node(
        kind=Kind.MESSAGE,
        subject=sender,
        payload={"content": content, "group_id": group, "is_directed": directed},
    )
    if at is not None:
        node.created_at = at
    return store.add(node)


def test_add_get_roundtrip(store):
    node = store.add(Node(kind=Kind.EXPENSE, subject="张三", payload={"amount": 100}))
    got = store.get(node.id)
    assert got is not None
    assert got.id == node.id
    assert got.kind == Kind.EXPENSE
    assert got.payload["amount"] == 100
    assert got.created_at.tzinfo is not None  # 读出即 UTC aware


def test_causal_edges(store):
    a = store.add(Node(kind=Kind.EXPENSE, payload={}))
    b = store.add(Node(kind=Kind.BALANCE, payload={}))
    store.link(a.id, b.id)
    assert [n.id for n in store.causes(b.id)] == [a.id]
    assert [n.id for n in store.effects(a.id)] == [b.id]


def test_set_status(store):
    e = store.create_event("火锅", auto_settle_hours=24)
    store.set_status(e.id, "settled")
    assert store.get(e.id).payload["status"] == "settled"
    assert store.active_events() == []


def test_event_lifecycle_fields(store):
    e = store.create_event("火锅", auto_settle_hours=24)
    assert e.payload["status"] == "active"
    assert "settled_at" not in e.payload  # 不再预设脏的结算时间
    assert e.payload["auto_settle_at"]


def test_find_event_like(store):
    store.create_event("火锅局", auto_settle_hours=24)
    assert store.find_event_like("火锅") is not None
    assert store.find_event_like("烧烤") is None
    assert store.find_event_like("") is None


def test_interval_messages_after_last_directed(store):
    _msg(store, "早", directed=False, at=now() - timedelta(minutes=10))
    _msg(store, "@bot 你好", directed=True, at=now() - timedelta(minutes=5))
    _msg(store, "之后的闲聊", directed=False, at=now() - timedelta(minutes=1))
    msgs = store.interval_messages("g1", window_minutes=30, limit=30)
    assert [m.payload["content"] for m in msgs] == ["之后的闲聊"]


def test_interval_messages_window_fallback(store):
    _msg(store, "很久以前", at=now() - timedelta(hours=2))
    _msg(store, "最近的", at=now() - timedelta(minutes=1))
    msgs = store.interval_messages("g1", window_minutes=30, limit=30)
    assert [m.payload["content"] for m in msgs] == ["最近的"]


def test_cleanup_old_undirected(store):
    _msg(store, "过期无向", directed=False, at=now() - timedelta(hours=2))
    _msg(store, "过期有向", directed=True, at=now() - timedelta(hours=2))
    _msg(store, "新鲜无向", directed=False, at=now())
    assert store.cleanup_old_undirected(retention_minutes=60) == 1
    remaining = store.list_messages(limit=10)
    assert len(remaining) == 2


def test_event_participants_union(store):
    e = store.create_event("火锅", auto_settle_hours=24)
    store.add(Node(kind=Kind.PARTICIPANT, event_id=e.id, subject="李四", payload={}))
    store.add(Node(kind=Kind.EXPENSE, event_id=e.id, subject="张三", payload={"amount": 100}))
    participants = store.event_participants(e.id)
    assert set(participants) == {"李四", "张三"}


def test_debt_settlement_deduction(store):
    """还款后查询应扣减已清偿部分（旧系统的双重计数 bug）。"""
    e = store.create_event("火锅", auto_settle_hours=24)
    debt = store.add(
        Node(
            kind=Kind.DEBT,
            event_id=e.id,
            subject="李四",
            payload={"debtor": "李四", "creditor": "张三", "amount": 50},
        )
    )
    settled = store.add(
        Node(
            kind=Kind.DEBT_SETTLED,
            event_id=e.id,
            subject="李四",
            payload={"debtor": "李四", "creditor": "张三", "amount": 30, "status": "partial"},
        )
    )
    store.link(debt.id, settled.id)

    outstanding = store.event_debts(e.id)
    assert len(outstanding) == 1
    assert outstanding[0]["remaining"] == 20.0

    # 再还 20 → 完全清偿
    s2 = store.add(
        Node(
            kind=Kind.DEBT_SETTLED,
            event_id=e.id,
            subject="李四",
            payload={"debtor": "李四", "creditor": "张三", "amount": 20, "status": "fully_paid"},
        )
    )
    store.link(debt.id, s2.id)
    assert store.event_debts(e.id) == []


def test_global_debt_summary(store):
    e = store.create_event("火锅", auto_settle_hours=24)
    store.add(
        Node(
            kind=Kind.DEBT,
            event_id=e.id,
            payload={"debtor": "李四", "creditor": "张三", "amount": 50},
        )
    )
    store.add(
        Node(
            kind=Kind.DEBT,
            event_id=e.id,
            payload={"debtor": "张三", "creditor": "王五", "amount": 20},
        )
    )
    summary = store.global_debt_summary("张三")
    assert summary["total_owed"] == 50.0
    assert summary["total_owe"] == 20.0
    assert summary["net"] == 30.0


def test_due_reservations_only_pending(store):
    """到期预定处理后不应重复出现（旧系统的重复通知 bug）。"""
    r = store.add(
        Node(
            kind=Kind.RESERVATION,
            payload={
                "title": "火锅",
                "time": (now() - timedelta(minutes=1)).isoformat(),
                "people": ["张三"],
                "status": "pending",
            },
        )
    )
    assert len(store.due_reservations(now())) == 1
    store.set_status(r.id, "activated")
    assert store.due_reservations(now()) == []


def test_due_replies(store):
    pending = store.add(
        Node(
            kind=Kind.REPLY,
            payload={
                "text": "提醒",
                "status": "pending",
                "schedule_at": (now() - timedelta(minutes=1)).isoformat(),
            },
        )
    )
    store.add(
        Node(
            kind=Kind.REPLY,
            payload={
                "text": "未来",
                "status": "pending",
                "schedule_at": (now() + timedelta(hours=1)).isoformat(),
            },
        )
    )
    due = store.due_replies(now())
    assert [n.id for n in due] == [pending.id]


def test_due_events(store):
    overdue = store.add(
        Node(
            kind=Kind.EVENT,
            payload={
                "title": "旧",
                "status": "active",
                "auto_settle_at": (now() - timedelta(hours=1)).isoformat(),
            },
        )
    )
    store.add(
        Node(
            kind=Kind.EVENT,
            payload={
                "title": "新",
                "status": "active",
                "auto_settle_at": (now() + timedelta(hours=1)).isoformat(),
            },
        )
    )
    due = store.due_events(now())
    assert [e.id for e in due] == [overdue.id]


def test_stats(store):
    store.add(Node(kind=Kind.EXPENSE, payload={}))
    store.add(Node(kind=Kind.MESSAGE, payload={}))
    counts = store.stats()
    assert counts[Kind.EXPENSE] == 1
    assert counts[Kind.MESSAGE] == 1
    assert counts["_edges"] == 0
