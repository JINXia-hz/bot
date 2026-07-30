"""pytest 共享 fixture。

DB 隔离：每个测试用独立 tmp_path 下的 kuzu 库（环境变量 + 配置缓存重置），
同一套机制服务所有测试，无顺序敏感。
"""

import json

import pytest

from src.config import get_settings
from src.core.store import Store, close_connection, reset_database
from src.engine import FUNCTIONS, Evaluator, all_rules


@pytest.fixture
def store(tmp_path, monkeypatch):
    """独立临时数据库的 Store。"""
    monkeypatch.setenv("KUZU_DB_PATH", str(tmp_path / "test.kuzu"))
    get_settings.cache_clear()
    close_connection()
    s = Store()
    yield s
    reset_database()
    get_settings.cache_clear()


@pytest.fixture
def evaluator(store):
    """装载全部业务规则的求值器。"""
    return Evaluator(store, FUNCTIONS, all_rules())


class MockTranslator:
    """LLM 翻译器替身：零 API 调用。

    responses: nl_to_fl 的应答队列（按消费顺序弹出）；
    fl_to_nl: 优先返回 data["text"]，否则 JSON 原样。
    """

    def __init__(self, responses: list[dict] | None = None):
        self.responses = list(responses or [])
        self.polished: list[dict] = []

    def nl_to_fl(self, directed_message, undirected_context=None, graph_context=""):
        if self.responses:
            return self.responses.pop(0)
        return {"intent": "query", "response": "mock 回复", "instructions": None}

    def fl_to_nl(self, data):
        self.polished.append(data)
        return data.get("text") or json.dumps(data, ensure_ascii=False)


@pytest.fixture
def mock_translator():
    return MockTranslator()


def run_instruction(store, evaluator, op, **params):
    """测试辅助：持久化一条指令并完整执行（求值 + 落地）。"""
    from src.core.node import Kind, Node

    instr = store.add(Node(kind=Kind.INSTRUCTION, payload={"op": op, "params": params}))
    result = evaluator.run(instr)
    created = evaluator.materialize(result, instr)
    return result, created


def open_event(store, evaluator, title="火锅局", user="张三"):
    """测试辅助：开启一个事件并返回事件节点。"""
    _, created = run_instruction(
        store,
        evaluator,
        "open_event",
        title=title,
        auto_settle_at="",
        auto_settle_hours=24,
        user_name=user,
    )
    return next(n for n in created if n.kind == "event")
