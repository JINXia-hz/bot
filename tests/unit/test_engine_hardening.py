"""阶段 2 引入的推理引擎加固验证测试。

覆盖：
  - ``_ops`` 通过 ContextVar 隔离，并发 forward_chain 不串扰
  - 递归深度保护（max_depth 防互递归爆栈）
  - _prove_action 异常被吞噬而非炸穿整个推理
  - _prove_link 缺端点时记 warning 而非静默丢
"""

import threading
import pytest

from src.engine.inference import InferenceEngine, _MAX_PROVE_DEPTH
from src.engine.rule_engine import (
    RuleBase, Rule, Fact, Var, Binding, Clause,
)
from src.engine.graph_searcher import GraphSearcher
from src.engine.action_handler import ActionHandler


class EmitMemoryEngine:
    def __init__(self):
        self._ops = []
        self.searcher = None

    def emit_op(self, op):
        self._ops.append(op)


# ── _ops 并发隔离 ─────────────────────────────────

def test_forward_chain_ops_isolated_across_concurrent_calls(temp_db_conn):
    """两个并发 forward_chain 调用不应互相污染 _ops buffer。"""
    from src.graph.data_point_repo import DataPointRepo
    from src.graph.event_repo import EventRepo

    # 准备数据：两个事件
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="eA")
    EventRepo(temp_db_conn).create("事件B", "u2", event_id="eB")

    searcher = GraphSearcher(temp_db_conn)
    from src.engine.rules import get_rule_base
    rb = get_rule_base()
    engine = InferenceEngine(rb, searcher)

    # 用两个不同的 expense 触发，分别在不同事件下
    barrier = threading.Barrier(2)
    results = {}

    def run(name, event_id, user, amount):
        barrier.wait()
        ops = engine.forward_chain(Fact("record_expense", {
            "user_name": user, "amount": amount,
            "category": "餐饮", "note": event_id.replace("e", "事件"),
        }))
        results[name] = ops

    t1 = threading.Thread(target=run, args=("a", "eA", "alice", 100))
    t2 = threading.Thread(target=run, args=("b", "eB", "bob", 200))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # 两个调用的 ops 都应非空
    assert len(results["a"]) > 0
    assert len(results["b"]) > 0
    # 关键：a 的 ops 不应包含 b 的 amount，反之亦然
    a_amounts = [
        op.get("payload", {}).get("amount") for op in results["a"]
        if op.get("type") == "create_dp" and op.get("dp_type") == "expense"
    ]
    b_amounts = [
        op.get("payload", {}).get("amount") for op in results["b"]
        if op.get("type") == "create_dp" and op.get("dp_type") == "expense"
    ]
    assert 100 in a_amounts
    assert 200 in b_amounts
    assert 200 not in a_amounts
    assert 100 not in b_amounts


def test_forward_chain_clears_ops_between_calls(temp_db_conn):
    """连续两次 forward_chain，第二次的 ops 不应包含第一次的残留。"""
    from src.graph.event_repo import EventRepo
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="eA")

    searcher = GraphSearcher(temp_db_conn)
    from src.engine.rules import get_rule_base
    engine = InferenceEngine(get_rule_base(), searcher)

    ops1 = engine.forward_chain(Fact("record_expense", {
        "user_name": "alice", "amount": 50,
        "category": "餐", "note": "事件A",
    }))
    ops2 = engine.forward_chain(Fact("record_expense", {
        "user_name": "bob", "amount": 70,
        "category": "餐", "note": "事件A",
    }))

    # ops2 不应包含 alice 的 expense
    bob_expenses = [
        op for op in ops2
        if op.get("dp_type") == "expense" and op["payload"].get("amount") == 50
    ]
    assert bob_expenses == [], "第二次 forward_chain 残留了第一次的 ops"


# ── 递归保护 ───────────────────────────────────────

def test_recursion_depth_guard_prevents_infinite_loop(temp_db_conn):
    """互递归规则应被 depth guard 截断，不导致栈溢出。"""
    searcher = GraphSearcher(temp_db_conn)
    rb = RuleBase()

    # 构造互递归：a :- b, b :- a
    rb.register(Rule(
        name="rule_a",
        conclusion=Fact("pred_a", {"x": Var("X")}),
        conditions=[Clause.rule("rule_b", {"x": Var("X")})],
    ))
    rb.register(Rule(
        name="rule_b",
        conclusion=Fact("pred_b", {"x": Var("X")}),
        conditions=[Clause.rule("rule_a", {"x": Var("X")})],
    ))

    engine = InferenceEngine(rb, searcher)
    # 不应抛 RecursionError，而是返回空绑定列表
    bindings = engine.query(Fact("pred_a", {"x": Var("X")}))
    assert isinstance(bindings, list)


def test_max_prove_depth_is_reasonable():
    """深度上限应足够覆盖正常规则链（通常 < 5）但又能阻止爆栈。"""
    assert 8 <= _MAX_PROVE_DEPTH <= 128


# ── _prove_action 异常吞噬 ─────────────────────────

def test_action_exception_does_not_propagate(temp_db_conn):
    """ActionHandler.handle 抛异常时，_prove_action 应返回 [] 而非炸穿。"""
    searcher = GraphSearcher(temp_db_conn)
    rb = RuleBase()

    class ExplodingHandler:
        def handle(self, op, params, binding):
            raise RuntimeError("boom")

    rb.register(Rule(
        name="boom_rule",
        triggers=[Clause.action("explode", {})],
        conclusion=Fact("exploded", {}),
        conditions=[Clause.action("explode", {})],
    ))
    engine = InferenceEngine(rb, searcher)
    engine._action_handler = ExplodingHandler()

    # 不应抛 RuntimeError
    ops = engine.forward_chain(Fact("explode", {}))
    assert isinstance(ops, list)


# ── _prove_link 缺端点记 warning ────────────────────

def test_link_clause_missing_endpoints_logs_warning(temp_db_conn, caplog):
    """link 子句缺端点时应记 warning，而不是静默丢弃。"""
    import logging
    searcher = GraphSearcher(temp_db_conn)
    rb = RuleBase()

    rb.register(Rule(
        name="bad_link_rule",
        triggers=[Clause.action("do_bad_link", {})],
        conclusion=Fact("bad_link_done", {}),
        conditions=[
            # from_var / to_var 从未绑定 → None
            Clause.link("DATA_LINE", Var("MISSING_FROM"), Var("MISSING_TO")),
        ],
    ))
    engine = InferenceEngine(rb, searcher)

    with caplog.at_level(logging.WARNING):
        ops = engine.forward_chain(Fact("do_bad_link", {}))

    # link 应被跳过，不产生 op
    assert all(op.get("type") != "link" for op in ops)
    # 应记 warning
    assert any("link 缺少端点" in rec.message or "MISSING" in rec.message
               for rec in caplog.records)
