"""集成测试：编排器全链路（Mock LLM，零 API 调用）。"""

import pytest

from src.core.node import Kind
from src.pipeline.orchestrator import Orchestrator
from tests.conftest import MockTranslator


@pytest.fixture
def make_orchestrator(store, evaluator):
    def _make(responses):
        return Orchestrator(store=store, translator=MockTranslator(responses), evaluator=evaluator)

    return _make


def test_action_flow(store, make_orchestrator):
    """@bot 记账 → 指令执行 → draft 回复润色返回。"""
    orch = make_orchestrator(
        [
            {
                "intent": "action",
                "response": None,
                "instructions": [
                    {"op": "open_event", "params": {"title": "火锅局"}},
                    {
                        "op": "record_expense",
                        "params": {
                            "user_name": "张三",
                            "amount": 100,
                            "category": "餐饮",
                            "note": "火锅局",
                        },
                    },
                ],
            },
        ]
    )
    reply = orch.on_directed_message("开火锅局，我先付了100", "张三", "g1")
    assert "已开启事件" in reply or "已记账" in reply

    event = store.find_event_like("火锅局")
    assert event is not None
    assert store.event_expenses(event.id)
    # 消息与指令节点有因果链
    msgs = store.list_messages(is_directed=True)
    assert len(msgs) == 1


def test_query_flow_with_structured_instruction(store, make_orchestrator):
    """查询意图带结构化指令 → 引擎确定计算 → LLM 润色。"""
    orch_setup = make_orchestrator(
        [
            {
                "intent": "action",
                "response": None,
                "instructions": [
                    {"op": "open_event", "params": {"title": "火锅局"}},
                    {
                        "op": "record_expense",
                        "params": {
                            "user_name": "张三",
                            "amount": 100,
                            "category": "餐饮",
                            "note": "火锅局",
                        },
                    },
                ],
            },
        ]
    )
    orch_setup.on_directed_message("开局记账", "张三", "g1")

    orch = make_orchestrator(
        [
            {
                "intent": "query",
                "response": "让我查查",
                "instructions": [
                    {"op": "query_owes", "params": {"person": "李四"}},
                ],
            },
        ]
    )
    reply = orch.on_directed_message("李四欠多少", "张三", "g1")
    assert reply  # 润色后的答案
    assert orch.translator.polished  # 确实走了润色
    assert orch.translator.polished[0]["op"] == "computed_answer"


def test_query_flow_plain_response(store, make_orchestrator):
    """纯对话查询直接返回 LLM response。"""
    orch = make_orchestrator(
        [
            {"intent": "query", "response": "我是记账小助手", "instructions": None},
        ]
    )
    reply = orch.on_directed_message("你能干啥", "张三", "g1")
    assert reply == "我是记账小助手"


def test_undirected_message_only_stored(store, make_orchestrator):
    orch = make_orchestrator([])
    orch.record_message("随便聊聊", "张三", "g1")
    msgs = store.list_messages(is_directed=False)
    assert len(msgs) == 1
    assert msgs[0].payload["content"] == "随便聊聊"


def test_instruction_nodes_linked(store, make_orchestrator):
    """指令节点与消息节点之间有因果边。"""
    orch = make_orchestrator(
        [
            {
                "intent": "action",
                "response": None,
                "instructions": [
                    {"op": "open_event", "params": {"title": "火锅局"}},
                ],
            },
        ]
    )
    orch.on_directed_message("开火锅局", "张三", "g1")
    msg = store.list_messages(is_directed=True)[0]
    effects = store.effects(msg.id)
    assert any(n.kind == Kind.INSTRUCTION for n in effects)
