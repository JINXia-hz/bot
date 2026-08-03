"""阶段 7 引入的新 op 验证测试。

覆盖：
  - set_reminder：创建 reminder dp + 调度定时 FL
  - record_income：创建 income dp
  - repay：跨事件穿透还款（含 Bug #1 双重计算修复）
  - prompt 中已删除 split_bill / pay_bill
"""

import pytest

from src.engine.action_handler import ActionHandler
from src.engine.rule_engine import Binding, Fact
from src.engine.inference import InferenceEngine
from src.engine.graph_searcher import GraphSearcher
from src.engine.rules import get_rule_base


class EmitMemoryEngine:
    def __init__(self):
        self._ops = []
        self.searcher = None

    def emit_op(self, op):
        self._ops.append(op)


# ── set_reminder ──────────────────────────────────

def test_set_reminder_creates_dp_and_scheduled_fl():
    """set_reminder 应产出 reminder dp + 一个 scheduled FL。"""
    engine = EmitMemoryEngine()
    handler = ActionHandler(engine)

    handler._h_create_reminder({
        "user_name": "alice",
        "content": "下午开会",
        "remind_at": "2026-12-31T14:00:00",
    }, Binding())

    ops = engine._ops
    create_dps = [o for o in ops if o["type"] == "create_dp"]
    create_fls = [o for o in ops if o["type"] == "create_fl"]

    assert len(create_dps) == 1
    assert create_dps[0]["dp_type"] == "reminder"
    assert create_dps[0]["payload"]["content"] == "下午开会"
    assert create_dps[0]["payload"]["remind_at"] == "2026-12-31T14:00:00"

    assert len(create_fls) == 1
    assert create_fls[0]["reply_type"] == "scheduled"
    assert create_fls[0]["schedule_at"] == "2026-12-31T14:00:00"


def test_set_reminder_rule_registered():
    """规则库应已注册 reminder_triggers_setup 规则。"""
    rb = get_rule_base()
    rule_names = [r.name for r in rb.get_all_rules()]
    assert "reminder_triggers_setup" in rule_names


def test_set_reminder_via_forward_chain(temp_db_conn):
    """端到端：Fact("set_reminder") 应触发 reminder dp + scheduled FL。"""
    searcher = GraphSearcher(temp_db_conn)
    engine = InferenceEngine(get_rule_base(), searcher)

    ops = engine.forward_chain(Fact("set_reminder", {
        "user_name": "alice",
        "content": "开会",
        "remind_at": "2026-12-31T14:00:00",
    }))

    reminder_ops = [o for o in ops if o.get("dp_type") == "reminder"]
    scheduled_fls = [
        o for o in ops
        if o.get("type") == "create_fl" and o.get("reply_type") == "scheduled"
    ]
    assert len(reminder_ops) == 1
    assert len(scheduled_fls) == 1


# ── record_income ─────────────────────────────────

def test_record_income_creates_income_dp():
    engine = EmitMemoryEngine()
    handler = ActionHandler(engine)

    handler._h_record_income({
        "user_name": "alice",
        "amount": 200,
        "note": "报销",
        "category": "报销",
    }, Binding())

    ops = engine._ops
    create_dps = [o for o in ops if o["type"] == "create_dp"]
    assert len(create_dps) == 1
    assert create_dps[0]["dp_type"] == "income"
    assert create_dps[0]["payload"]["amount"] == 200
    assert create_dps[0]["payload"]["note"] == "报销"


def test_record_income_via_forward_chain(temp_db_conn):
    searcher = GraphSearcher(temp_db_conn)
    engine = InferenceEngine(get_rule_base(), searcher)

    ops = engine.forward_chain(Fact("record_income", {
        "user_name": "alice",
        "amount": 100,
        "note": "退款",
    }))

    income_ops = [o for o in ops if o.get("dp_type") == "income"]
    assert len(income_ops) == 1
    assert income_ops[0]["payload"]["amount"] == 100


# ── repay 双重计算修复（Bug #7）────────────────────

def test_repay_marks_original_debt_settled(temp_db_conn):
    """穿透还款后，原 debt dp 应被标记为 settled，下次查询不再返回。

    这是阶段 0/1 修复的 Bug #7（幽灵债务）的端到端验证。
    """
    from src.graph.data_point_repo import DataPointRepo
    from src.graph.event_repo import EventRepo
    from src.graph.query_service import QueryService

    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="e1")

    # 原始债务：李四欠张三 30
    dp_repo.create("debt", "李四",
                   {"debtor": "李四", "creditor": "张三", "amount": 30, "status": "active"},
                   event_id="e1", dp_id="d1")
    dp_repo.link_to_event("d1", "e1")

    searcher = GraphSearcher(temp_db_conn)
    engine = InferenceEngine(get_rule_base(), searcher)

    # 李四还款 30 给张三
    ops = engine.forward_chain(Fact("repay", {
        "debtor": "李四", "creditor": "张三", "amount": 30,
    }))

    # 应该有 mark_debt_settled op 指向原 debt d1
    mark_ops = [o for o in ops if o.get("type") == "mark_debt_settled"]
    assert any(o["dp_id"] == "d1" for o in mark_ops)

    # 落地 mark_debt_settled
    for op in ops:
        if op.get("type") == "mark_debt_settled":
            dp_repo.mark_debt_settled(op["dp_id"])

    # 再次查询 global_debts_between：原 d1 应已被过滤
    qs = QueryService(temp_db_conn)
    remaining = qs.global_debts_between("李四", "张三")
    assert all(d["dp_id"] != "d1" for d in remaining), \
        "原 debt dp 应已被过滤，不再产生幽灵债务"


def test_repay_overflow_creates_credit(temp_db_conn):
    """还款超过债务总额时，溢出部分应创建反向 credit dp。"""
    from src.graph.data_point_repo import DataPointRepo
    from src.graph.event_repo import EventRepo

    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="e1")
    dp_repo.create("debt", "李四",
                   {"debtor": "李四", "creditor": "张三", "amount": 30, "status": "active"},
                   event_id="e1", dp_id="d1")
    dp_repo.link_to_event("d1", "e1")

    searcher = GraphSearcher(temp_db_conn)
    engine = InferenceEngine(get_rule_base(), searcher)

    # 李四还 50（超过 30 的债务）
    ops = engine.forward_chain(Fact("repay", {
        "debtor": "李四", "creditor": "张三", "amount": 50,
    }))

    credit_ops = [
        o for o in ops
        if o.get("dp_type") == "debt" and o["payload"].get("status") == "overpaid"
    ]
    assert len(credit_ops) == 1
    # 反向：张三反而欠李四 20
    assert credit_ops[0]["payload"]["debtor"] == "张三"
    assert credit_ops[0]["payload"]["creditor"] == "李四"
    assert credit_ops[0]["payload"]["amount"] == 20
    # 阶段 0 修复：溢出 debt 必须挂事件下（不再孤儿）
    assert credit_ops[0]["event_id"] == "e1"


# ── prompt 清理验证 ────────────────────────────────

def test_prompt_no_longer_advertises_split_bill_or_pay_bill():
    """prompt 应已移除 split_bill 和 pay_bill 的广告。"""
    from src.engine.translator import _SYSTEM_PROMPT_NL_TO_FL
    # split_bill / pay_bill 不应再出现在指令列表里
    # 但允许出现在"已移除"说明中
    assert "split_bill: 发起 AA" not in _SYSTEM_PROMPT_NL_TO_FL
    assert "pay_bill: 付款" not in _SYSTEM_PROMPT_NL_TO_FL


def test_prompt_advertises_repay_set_reminder_record_income():
    """prompt 应已广告 repay、set_reminder、record_income。"""
    from src.engine.translator import _SYSTEM_PROMPT_NL_TO_FL
    assert "- repay:" in _SYSTEM_PROMPT_NL_TO_FL
    assert "- set_reminder:" in _SYSTEM_PROMPT_NL_TO_FL
    assert "- record_income:" in _SYSTEM_PROMPT_NL_TO_FL
