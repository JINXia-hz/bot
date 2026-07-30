"""集成测试：穿透还款（跨事件、溢出填补、查询扣减）。

覆盖旧系统的关键 bug：还款后债务仍在账上（双重计数）。
"""

from tests.conftest import open_event, run_instruction


def _setup_debt(store, evaluator, event_title, amount=50):
    open_event(store, evaluator, title=event_title)
    run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=amount * 2,
        category="餐饮",
        note=event_title,
        people=["张三", "李四"],
    )


def test_repay_full(store, evaluator):
    _setup_debt(store, evaluator, "火锅局", amount=50)
    event = store.find_event_like("火锅局")
    assert store.event_debts(event.id)[0]["remaining"] == 50.0

    run_instruction(store, evaluator, "repay", debtor="李四", creditor="张三", amount=50)
    assert store.event_debts(event.id) == []  # 已还清的债不再出现


def test_repay_partial(store, evaluator):
    _setup_debt(store, evaluator, "火锅局", amount=50)
    run_instruction(store, evaluator, "repay", debtor="李四", creditor="张三", amount=20)
    event = store.find_event_like("火锅局")
    debts = store.event_debts(event.id)
    assert len(debts) == 1
    assert debts[0]["remaining"] == 30.0  # 部分清偿后余额正确


def test_repay_cross_event_overflow(store, evaluator):
    """一笔还款穿透两个事件，溢出部分填补下一笔。"""
    _setup_debt(store, evaluator, "火锅局", amount=30)
    _setup_debt(store, evaluator, "烧烤局", amount=40)

    # 李四共欠 30 + 40 = 70，还 60 → 第一笔清，第二笔剩 10
    run_instruction(store, evaluator, "repay", debtor="李四", creditor="张三", amount=60)

    hotpot = store.find_event_like("火锅局")
    bbq = store.find_event_like("烧烤局")
    assert store.event_debts(hotpot.id) == []
    assert store.event_debts(bbq.id)[0]["remaining"] == 10.0


def test_repay_overflow_creates_reverse_debt(store, evaluator):
    """还多了 → 对方反过来欠。"""
    _setup_debt(store, evaluator, "火锅局", amount=50)
    run_instruction(store, evaluator, "repay", debtor="李四", creditor="张三", amount=80)

    summary = store.global_debt_summary("张三")
    assert summary["total_owe"] == 30.0  # 张三反过来欠李四 30
    assert summary["net"] == -30.0


def test_repay_reply_generated(store, evaluator):
    _setup_debt(store, evaluator, "火锅局", amount=50)
    _, created = run_instruction(
        store, evaluator, "repay", debtor="李四", creditor="张三", amount=50
    )
    replies = [n for n in created if n.kind == "reply"]
    assert replies and "50" in replies[0].payload["text"]
