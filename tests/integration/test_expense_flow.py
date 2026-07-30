"""集成测试：支出 → 余额 → 债务 完整链路（含因果边）。

覆盖旧系统的关键 bug：记支出后债务拆解静默失效。
"""

from src.core.node import Kind
from tests.conftest import open_event, run_instruction


def test_expense_full_chain(store, evaluator):
    event = open_event(store, evaluator)

    _, created = run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=150,
        category="餐饮",
        note="火锅局",
        people=["张三", "李四", "王五"],
    )
    kinds = [n.kind for n in created]
    # 张三在开事件时已自动加入，本批只需补入李四、王五
    assert kinds.count(Kind.PARTICIPANT) == 2
    assert set(store.event_participants(event.id)) == {"张三", "李四", "王五"}
    assert Kind.EXPENSE in kinds
    assert Kind.BALANCE in kinds
    assert kinds.count(Kind.DEBT) == 2  # 李四、王五各欠张三 50
    assert Kind.REPLY in kinds

    debts = store.event_debts(event.id)
    assert {(d["debtor"], d["creditor"], d["remaining"]) for d in debts} == {
        ("李四", "张三", 50.0),
        ("王五", "张三", 50.0),
    }


def test_expense_balance_recalculated(store, evaluator):
    event = open_event(store, evaluator)
    people = ["张三", "李四"]
    run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=100,
        category="餐饮",
        note="火锅局",
        people=people,
    )
    run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="李四",
        amount=40,
        category="餐饮",
        note="火锅局",
        people=people,
    )

    balance = store.latest_balance(event.id)
    assert balance.payload["balances"]["张三"] == {"paid": 100.0, "owe": 70.0, "net": 30.0}
    assert balance.payload["balances"]["李四"] == {"paid": 40.0, "owe": 70.0, "net": -30.0}


def test_expense_without_event(store, evaluator):
    _, created = run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=50,
        category="其他",
        note="不存在的局",
        people=["张三"],
    )
    kinds = [n.kind for n in created]
    assert Kind.EXPENSE in kinds
    assert Kind.BALANCE not in kinds
    assert Kind.DEBT not in kinds


def test_causal_lineage(store, evaluator):
    """支出 → 余额 → 债务 的因果边可追溯。"""
    open_event(store, evaluator)
    _, created = run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=90,
        category="餐饮",
        note="火锅局",
        people=["张三", "李四", "王五"],
    )
    by_kind = {}
    for n in created:
        by_kind.setdefault(n.kind, []).append(n)

    expense = by_kind[Kind.EXPENSE][0]
    balance = by_kind[Kind.BALANCE][0]
    debts = by_kind[Kind.DEBT]

    # balance 的前因含 expense；debt 的前因含 balance
    assert expense.id in {n.id for n in store.causes(balance.id)}
    for d in debts:
        assert balance.id in {n.id for n in store.causes(d.id)}


def test_new_participant_auto_added(store, evaluator):
    """记账人不在事件中时自动补入。"""
    event = open_event(store, evaluator)
    assert store.event_participants(event.id) == ["张三"]  # 创建者

    run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="赵六",
        amount=60,
        category="餐饮",
        note="火锅局",
        people=["赵六", "张三"],
    )
    participants = store.event_participants(event.id)
    assert "赵六" in participants
