"""求值器机制测试：规则匹配、Guard 回退、Ref 解析、for_each、Produce。"""

import pytest

from src.core.node import Kind, Node
from src.engine import Evaluator, InferenceError
from src.engine.rule import Derive, Emit, Guard, Need, Produce, Ref, Rule, SetStatus


def _instr(store, op, **params):
    return store.add(Node(kind=Kind.INSTRUCTION, payload={"op": op, "params": params}))


def test_no_rule_for_op(store):
    ev = Evaluator(store, {}, [])
    with pytest.raises(InferenceError, match="没有规则"):
        ev.run(_instr(store, "nonexistent"))


def test_unbound_ref_raises(store):
    rule = Rule(name="r", op="x", steps=(Emit(Kind.REPLY, {"text": Ref("missing.key")}),))
    ev = Evaluator(store, {}, [rule])
    with pytest.raises(InferenceError, match="未定义键"):
        ev.run(_instr(store, "x"))


def test_guard_fallback_to_next_rule(store):
    rejected = Rule(
        name="r1",
        op="x",
        steps=(
            Guard("found", {"x": None}),  # 必然失败
            Emit(Kind.REPLY, {"text": "不应到达"}),
        ),
    )
    accepted = Rule(name="r2", op="x", steps=(Emit(Kind.REPLY, {"text": "ok"}),))
    ev = Evaluator(store, {"found": lambda x: x is not None}, [rejected, accepted])
    result = ev.run(_instr(store, "x"))
    assert result.rule_name == "r2"
    assert result.nodes[0].payload["text"] == "ok"


def test_emit_caused_by_and_materialize(store):
    cause = store.add(Node(kind=Kind.EXPENSE, payload={}))
    rule = Rule(
        name="r",
        op="x",
        steps=(
            Need("get", {"node_id": cause.id}, out="cause"),
            Emit(Kind.BALANCE, {"v": 1}, caused_by=("cause",)),
        ),
    )
    ev = Evaluator(store, {}, [rule])
    instr = _instr(store, "x")
    result = ev.run(instr)
    created = ev.materialize(result, instr)
    causes = store.causes(created[0].id)
    cause_ids = {n.id for n in causes}
    assert cause.id in cause_ids  # 声明的前因
    assert instr.id in cause_ids  # 指令节点自动成为前因


def test_set_status_step(store):
    event = store.add(Node(kind=Kind.EVENT, payload={"status": "active"}))
    rule = Rule(
        name="r",
        op="x",
        steps=(
            Need("get", {"node_id": event.id}, out="event"),
            SetStatus(Ref("event"), "settled"),
        ),
    )
    ev = Evaluator(store, {}, [rule])
    result = ev.run(_instr(store, "x"))
    ev.materialize(result, _instr(store, "x2"))
    # materialize 用的是 result 中的 updates
    assert store.get(event.id).payload["status"] == "settled"


def test_produce_plan(store):
    rule = Rule(
        name="r",
        op="x",
        steps=(
            Derive("make_plan", {}, out="plan"),
            Produce(Ref("plan")),
        ),
    )
    funcs = {
        "make_plan": lambda: {
            "nodes": [{"kind": Kind.DEBT, "payload": {"amount": 1}, "causes": []}],
            "updates": [],
        }
    }
    ev = Evaluator(store, funcs, [rule])
    result = ev.run(_instr(store, "x"))
    assert len(result.nodes) == 1
    assert result.nodes[0].kind == Kind.DEBT


def test_need_for_each(store):
    events = [store.create_event(t, 24) for t in ("a", "b")]
    rule = Rule(
        name="r",
        op="x",
        steps=(
            Need("active_events", {}, out="events"),
            Need(
                "event_participants",
                {"event_id": Ref("item.id")},
                out="people_lists",
                for_each="events",
            ),
            Derive("identity", {"x": Ref("people_lists")}, out="result"),
        ),
    )
    ev = Evaluator(store, {"identity": lambda x: x}, [rule])
    result = ev.run(_instr(store, "x"))
    assert result.data == [[], []]
    assert len(events) == 2


def test_dot_path_resolution(store):
    rule = Rule(
        name="r", op="x", steps=(Derive("identity", {"x": Ref("params.user.name")}, out="result"),)
    )
    ev = Evaluator(store, {"identity": lambda x: x}, [rule])
    result = ev.run(_instr(store, "x", user={"name": "张三"}))
    assert result.data == "张三"


def test_unknown_function_raises(store):
    rule = Rule(name="r", op="x", steps=(Derive("nope", {}, out="y"),))
    ev = Evaluator(store, {}, [rule])
    with pytest.raises(InferenceError, match="未注册的函数"):
        ev.run(_instr(store, "x"))


def test_unknown_query_raises(store):
    rule = Rule(name="r", op="x", steps=(Need("nope", {}, out="y"),))
    ev = Evaluator(store, {}, [rule])
    with pytest.raises(InferenceError, match="无查询"):
        ev.run(_instr(store, "x"))
