"""引擎纯函数的单测（无数据库依赖）。"""

from datetime import UTC, datetime

from src.core.node import Kind, Node
from src.engine import functions as f


def test_compute_balances_even_split():
    expenses = [
        {"subject": "张三", "amount": 150.0},
        {"subject": "李四", "amount": 30.0},
    ]
    balances = f.compute_balances(["张三", "李四", "王五"], expenses)
    assert balances["张三"] == {"paid": 150.0, "owe": 60.0, "net": 90.0}
    assert balances["李四"] == {"paid": 30.0, "owe": 60.0, "net": -30.0}
    assert balances["王五"] == {"paid": 0.0, "owe": 60.0, "net": -60.0}


def test_compute_balances_empty_people():
    assert f.compute_balances([], [{"subject": "a", "amount": 10}]) == {}


def test_plan_debts_greedy():
    balances = {
        "张三": {"paid": 150, "owe": 50, "net": 100.0},
        "李四": {"paid": 0, "owe": 50, "net": -60.0},
        "王五": {"paid": 0, "owe": 50, "net": -40.0},
    }
    plan = f.plan_debts(balances, event_id="e1", cause_id="b1")
    debts = plan["nodes"]
    assert len(debts) == 2
    assert debts[0]["payload"] == {"debtor": "李四", "creditor": "张三", "amount": 60.0}
    assert debts[1]["payload"] == {"debtor": "王五", "creditor": "张三", "amount": 40.0}
    assert all(d["event_id"] == "e1" and d["causes"] == ["b1"] for d in debts)


def test_plan_debts_balanced_no_debt():
    balances = {"a": {"net": 50.0}, "b": {"net": -50.0}}
    plan = f.plan_debts(balances, event_id="e1")
    assert len(plan["nodes"]) == 1


def test_plan_repayment_full_then_partial():
    debts = [
        {
            "debt_id": "d1",
            "debtor": "李四",
            "creditor": "张三",
            "event_id": "e1",
            "remaining": 30.0,
        },
        {
            "debt_id": "d2",
            "debtor": "李四",
            "creditor": "张三",
            "event_id": "e2",
            "remaining": 50.0,
        },
    ]
    plan = f.plan_repayment(debts, amount=60.0, debtor="李四", creditor="张三")
    settled = plan["nodes"]
    assert settled[0]["payload"]["amount"] == 30.0
    assert settled[0]["payload"]["status"] == "fully_paid"
    assert settled[0]["causes"] == ["d1"]
    assert settled[1]["payload"]["amount"] == 30.0
    assert settled[1]["payload"]["status"] == "partial"
    assert plan["overflow"] == 0.0
    assert plan["settled_total"] == 60.0


def test_plan_repayment_overflow_creates_reverse_debt():
    debts = [
        {
            "debt_id": "d1",
            "debtor": "李四",
            "creditor": "张三",
            "event_id": "e1",
            "remaining": 30.0,
        },
    ]
    plan = f.plan_repayment(debts, amount=50.0, debtor="李四", creditor="张三")
    assert plan["overflow"] == 20.0
    reverse = plan["nodes"][-1]
    assert reverse["kind"] == Kind.DEBT
    assert reverse["payload"]["debtor"] == "张三"
    assert reverse["payload"]["creditor"] == "李四"
    assert reverse["payload"]["amount"] == 20.0


def test_plan_repayment_no_debts_all_overflow():
    plan = f.plan_repayment([], amount=50.0, debtor="a", creditor="b")
    assert plan["overflow"] == 50.0
    assert plan["nodes"][0]["payload"]["status"] == "overpaid"


def test_merge_trigger_expense():
    existing = [Node(kind=Kind.EXPENSE, subject="张三", payload={"amount": 100})]
    merged = f.merge_trigger_expense(existing, "李四", 50)
    assert merged == [
        {"subject": "张三", "amount": 100.0},
        {"subject": "李四", "amount": 50.0},
    ]


def test_ensure_people_dedup():
    assert f.ensure_people(["a", "b"], ["b", "c"]) == ["a", "b", "c"]


def test_remind_at_one_hour_before():
    assert f.remind_at("2026-01-01T20:00:00+08:00") == "2026-01-01T19:00:00+08:00"
    assert f.remind_at("not-a-time") == "not-a-time"


def test_event_payload_default_settle_time():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    payload = f.event_payload("火锅", None, 24, now)
    assert payload["status"] == "active"
    assert payload["auto_settle_at"] == "2026-01-02T12:00:00+00:00"


def test_build_settlements():
    event = Node(kind=Kind.EVENT, payload={"title": "火锅"}, id="e1")
    expenses = [Node(kind=Kind.EXPENSE, subject="a", payload={"amount": 100}, id="x1")]
    plan = f.build_settlements([event], [expenses], [["a", "b"]], [[]])
    kinds = [n["kind"] for n in plan["nodes"]]
    assert kinds == [Kind.SETTLEMENT, Kind.REPLY]
    assert plan["nodes"][0]["payload"]["financial_summary"]["total_expense"] == 100.0
    assert plan["updates"] == [{"node_id": "e1", "status": "settled"}]


def test_found_and_empty():
    assert f.found([1]) and f.found({"a": 1}) and f.found("x")
    assert not f.found(None) and not f.found([]) and not f.found({})
    assert f.empty(None) and f.empty([])
