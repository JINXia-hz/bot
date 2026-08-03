"""阶段 0 修复验证测试。

覆盖：
  - unpack_payload / fetch_one / fetch_all 工具
  - EventRepo.create 不再给新事件写 settled_at
  - mark_debt_settled 修复幽灵债务
  - decompose_debts 排序后减少 transaction 数
  - connection 单例线程安全（不会重复创建）
  - _h_ensure_user_in_event 真正幂等
"""

import threading
import pytest

from src.graph.base_repo import unpack_payload, _new_id
from src.graph.connection import get_connection, close_connection, init_database
from src.graph.data_point_repo import DataPointRepo
from src.graph.event_repo import EventRepo
from src.engine.action_handler import ActionHandler
from src.engine.rule_engine import Binding


class EmitMemoryEngine:
    """内存版 engine：仅记录 emit_op 的副作用。"""
    def __init__(self):
        self._ops = []
        # 让 ensure_user_in_event 的幂等查询能跑通
        self.searcher = None

    def emit_op(self, op):
        self._ops.append(op)


# ── unpack_payload ────────────────────────────────

def test_unpack_payload_dict_passthrough():
    assert unpack_payload({"payload": {"a": 1}}) == {"a": 1}


def test_unpack_payload_json_string():
    assert unpack_payload({"payload": '{"a": 2}'}) == {"a": 2}


def test_unpack_payload_invalid_json_returns_empty():
    assert unpack_payload({"payload": "not json"}) == {}


def test_unpack_payload_missing_returns_empty():
    assert unpack_payload({}) == {}
    assert unpack_payload(None) == {}


def test_unpack_payload_non_dict_json():
    assert unpack_payload({"payload": '[1,2,3]'}) == {}
    assert unpack_payload({"payload": '"str"'}) == {}


# ── fetch_one / fetch_all ─────────────────────────

def test_fetch_one_returns_none_when_empty(temp_db_conn):
    repo = DataPointRepo(temp_db_conn)
    assert repo.fetch_one("MATCH (dp:DataPoint {id: $id}) RETURN dp",
                          {"id": "nonexistent"}) is None


def test_fetch_all_returns_list(temp_db_conn):
    repo = DataPointRepo(temp_db_conn)
    repo.create("expense", "u1", {"amount": 10}, event_id="e1", dp_id="dp1")
    repo.create("expense", "u2", {"amount": 20}, event_id="e1", dp_id="dp2")
    items = repo.fetch_all("MATCH (dp:DataPoint {dp_type: $t}) RETURN dp",
                           {"t": "expense"})
    assert len(items) == 2
    # payload 应该已经被自动解码
    for item in items:
        assert isinstance(item["payload"], dict)


def test_fetch_one_auto_decodes_payload(temp_db_conn):
    repo = DataPointRepo(temp_db_conn)
    repo.create("expense", "u1", {"amount": 99}, dp_id="dp_x")
    node = repo.fetch_one("MATCH (dp:DataPoint {id: $id}) RETURN dp",
                          {"id": "dp_x"})
    assert node is not None
    assert node["payload"] == {"amount": 99}


# ── EventRepo.create settled_at bug ───────────────

def test_new_active_event_has_null_settled_at(temp_db_conn):
    """阶段 0 修复：新创建的 active 事件不应写 settled_at = now。"""
    repo = EventRepo(temp_db_conn)
    eid = repo.create("测试事件", "tester", event_id="ev1")
    event = repo.get(eid)
    assert event is not None
    assert event["status"] == "active"
    # settled_at 应为 None（未结算）
    assert event["settled_at"] is None or event["settled_at"] == ""
    # 但 auto_settle_at 应有值（默认 24h 后）
    assert event["auto_settle_at"] is not None


# ── connection 线程安全 ───────────────────────────

def test_connection_singleton_thread_safe():
    """多线程并发首次获取连接，不会创建多个实例。"""
    close_connection()
    conns = []
    barrier = threading.Barrier(4)

    def grab():
        barrier.wait()
        conns.append(get_connection())

    threads = [threading.Thread(target=grab) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(conns) == 4
    # 全部应是同一个实例
    assert all(c is conns[0] for c in conns)
    close_connection()


# ── decompose_debts 排序后减少 transaction 数 ─────

def test_decompose_debts_sorted_minimizes_transactions():
    """大债优先匹配，应生成更少的 debt dp。

    构造：1 个大债权人(净 +60)，3 个小额债务人(-10/-20/-30)。
    排序后单一债权人会被 3 个债务人依次消费 → 3 个 debt dp。
    若按 dict 顺序可能也产生 3 个，但债权人游标不应越界。
    """
    engine = EmitMemoryEngine()
    handler = ActionHandler(engine)
    balance_dp = {
        "payload": {
            "张三": {"paid": 60, "owe": 0, "net": 60},   # 债权人
            "李四": {"paid": 0, "owe": 10, "net": -10},
            "王五": {"paid": 0, "owe": 20, "net": -20},
            "赵六": {"paid": 0, "owe": 30, "net": -30},
        }
    }
    handler._h_decompose_debts(
        {"event_id": "e1", "balance": balance_dp}, Binding()
    )
    create_ops = [o for o in engine._ops if o["type"] == "create_dp"]
    # 总债务 60，应拆成 3 笔
    assert len(create_ops) == 3
    # 所有债务的 creditor 都应是大债权人张三
    assert all(o["payload"]["creditor"] == "张三" for o in create_ops)
    # 金额之和 = 60
    total = sum(o["payload"]["amount"] for o in create_ops)
    assert abs(total - 60) < 0.01


# ── _h_ensure_user_in_event 真正幂等 ───────────────

def test_ensure_user_in_event_idempotent_when_already_present(temp_db_conn):
    """阶段 0 修复：用户已在事件中时，不应重复创建 participant_entry。"""
    from src.engine.graph_searcher import GraphSearcher

    # 准备：用户已经在事件里
    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u_main", event_id="ev1")
    dp_repo.create("participant_entry", "u_already",
                   {"role": "participant"}, event_id="ev1", dp_id="dp_a")
    dp_repo.link_to_event("dp_a", "ev1")

    class FakeSearcher:
        def execute(self, name, params):
            assert name == "user_in_event"
            assert params == {"user_name": "u_already", "event_id": "ev1"}
            return {"user_name": "u_already", "event_id": "ev1"}

    engine = EmitMemoryEngine()
    engine.searcher = FakeSearcher()
    handler = ActionHandler(engine)

    handler._h_ensure_user_in_event({
        "user_name": "u_already",
        "event_id": "ev1",
        "event_title": "事件A",
    }, Binding())

    # 不应产生任何 op
    assert engine._ops == []


def test_ensure_user_in_event_creates_when_absent():
    """用户不在事件中时，应创建 participant_entry。"""

    class FakeSearcher:
        def execute(self, name, params):
            return None  # 不存在

    engine = EmitMemoryEngine()
    engine.searcher = FakeSearcher()
    handler = ActionHandler(engine)

    handler._h_ensure_user_in_event({
        "user_name": "u_new",
        "event_id": "ev1",
        "event_title": "事件A",
    }, Binding())

    assert len(engine._ops) == 1
    op = engine._ops[0]
    assert op["type"] == "create_dp"
    assert op["dp_type"] == "participant_entry"
    assert op["user_name"] == "u_new"


# ── mark_debt_settled 修复幽灵债务 ─────────────────

def test_mark_debt_settled_updates_status(temp_db_conn):
    """mark_debt_settled 应把 payload.status 改为 settled。"""
    repo = DataPointRepo(temp_db_conn)
    repo.create("debt", "u1",
                {"debtor": "u1", "creditor": "u2", "amount": 50, "status": "active"},
                dp_id="debt1")
    repo.mark_debt_settled("debt1")
    dp = repo.get("debt1")
    assert dp["payload"]["status"] == "settled"


def test_mark_debt_settled_idempotent(temp_db_conn):
    repo = DataPointRepo(temp_db_conn)
    repo.create("debt", "u1",
                {"debtor": "u1", "creditor": "u2", "amount": 50, "status": "settled"},
                dp_id="debt1")
    # 再次调用不应报错且不改其它字段
    repo.mark_debt_settled("debt1")
    dp = repo.get("debt1")
    assert dp["payload"]["status"] == "settled"
    assert dp["payload"]["amount"] == 50


def test_mark_debt_settled_missing_dp_is_noop(temp_db_conn):
    repo = DataPointRepo(temp_db_conn)
    # 不存在的 dp 不应抛
    repo.mark_debt_settled("nonexistent")


# ── get_many 批量查询 ─────────────────────────────

def test_get_many_preserves_input_order(temp_db_conn):
    repo = DataPointRepo(temp_db_conn)
    repo.create("expense", "u1", {"amount": 1}, dp_id="dp1")
    repo.create("expense", "u2", {"amount": 2}, dp_id="dp2")
    repo.create("expense", "u3", {"amount": 3}, dp_id="dp3")
    items = repo.get_many(["dp3", "dp1", "dp2"])
    assert [it["id"] for it in items] == ["dp3", "dp1", "dp2"]


def test_get_many_empty_input_returns_empty(temp_db_conn):
    repo = DataPointRepo(temp_db_conn)
    assert repo.get_many([]) == []
