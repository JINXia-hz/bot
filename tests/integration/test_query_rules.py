"""集成测试：查询规则（确定计算，不经 LLM）。"""

from src.core.node import Kind, Node
from tests.conftest import open_event, run_instruction


def _query(store, evaluator, op, **params):
    instr = store.add(Node(kind=Kind.INSTRUCTION, payload={"op": op, "params": params}))
    return evaluator.run(instr).data


def test_query_balance(store, evaluator):
    open_event(store, evaluator)
    run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=90,
        category="餐饮",
        note="火锅局",
        people=["张三", "李四", "王五"],
    )
    data = _query(store, evaluator, "query_balance", event="火锅局")
    assert data["event_title"] == "火锅局"
    assert data["balances"]["张三"]["net"] == 60.0


def test_query_debt_in_event(store, evaluator):
    open_event(store, evaluator)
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
    data = _query(store, evaluator, "query_debt", debtor="李四", creditor="张三", event="火锅局")
    assert data["total"] == 50.0


def test_query_debt_global(store, evaluator):
    open_event(store, evaluator, title="火锅局")
    run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=60,
        category="餐饮",
        note="火锅局",
        people=["张三", "李四"],
    )
    open_event(store, evaluator, title="烧烤局")
    run_instruction(
        store,
        evaluator,
        "record_expense",
        user_name="张三",
        amount=40,
        category="餐饮",
        note="烧烤局",
        people=["张三", "李四"],
    )
    data = _query(store, evaluator, "query_debt", debtor="李四", creditor="张三", event="")
    assert data["total"] == 50.0  # 30 + 20


def test_query_owes_and_owed_by(store, evaluator):
    open_event(store, evaluator)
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
    owes = _query(store, evaluator, "query_owes", person="李四", event="")
    assert owes["total"] == 50.0
    assert owes["debts"][0]["creditor"] == "张三"

    owed_by = _query(store, evaluator, "query_owed_by", person="张三", event="")
    assert owed_by["total"] == 50.0
    assert owed_by["debts"][0]["debtor"] == "李四"


def test_query_global_debt(store, evaluator):
    open_event(store, evaluator)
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
    data = _query(store, evaluator, "query_global_debt", person="张三")
    assert data["total_owed"] == 50.0
    assert data["net"] == 50.0


def test_query_unknown_event_fails(store, evaluator):
    import pytest

    from src.engine import InferenceError

    with pytest.raises(InferenceError):
        _query(store, evaluator, "query_balance", event="不存在的局")
