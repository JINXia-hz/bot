"""阶段 1 引入的 QueryService 验证测试。

确保各查询方法与原 GraphSearcher 行为等价（payload 已解码、
字段命名、排序、过滤逻辑），并验证从 repos 委托过来的方法仍能正常工作。
"""

import pytest

from src.graph.query_service import QueryService
from src.graph.data_point_repo import DataPointRepo
from src.graph.event_repo import EventRepo, EventStatus
from src.graph.action_log_repo import ActionLogRepo


# ── 基本查询 ───────────────────────────────────────

def test_get_event_returns_none_for_missing(temp_db_conn):
    qs = QueryService(temp_db_conn)
    assert qs.get_event("nonexistent") is None


def test_get_event_returns_dict_with_id(temp_db_conn):
    EventRepo(temp_db_conn).create("测试", "u1", event_id="e1")
    qs = QueryService(temp_db_conn)
    ev = qs.get_event("e1")
    assert ev is not None
    assert ev["title"] == "测试"
    assert ev["id"] == "e1"


def test_find_event_by_title_is_exact_match(temp_db_conn):
    """find_event_by_title 是精确匹配，不是模糊。"""
    EventRepo(temp_db_conn).create("火锅局", "u1", event_id="e1")
    qs = QueryService(temp_db_conn)
    assert qs.find_event_by_title("火锅局") is not None
    assert qs.find_event_by_title("火锅") is None  # 子串不算


def test_find_event_like_is_substring_match(temp_db_conn):
    """find_event_like 是 CONTAINS 模糊匹配。"""
    EventRepo(temp_db_conn).create("火锅局", "u1", event_id="e1")
    qs = QueryService(temp_db_conn)
    assert qs.find_event_like("火锅") is not None
    assert qs.find_event_like("不存在的事") is None


# ── payload 自动解码 ───────────────────────────────

def test_event_datapoints_decodes_payload(temp_db_conn):
    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="e1")
    dp_repo.create("expense", "u1", {"amount": 100, "note": "test"},
                   event_id="e1", dp_id="dp1")
    dp_repo.link_to_event("dp1", "e1")

    qs = QueryService(temp_db_conn)
    dps = qs.event_datapoints("e1")
    assert len(dps) == 1
    # payload 应已被解码为 dict
    assert isinstance(dps[0]["payload"], dict)
    assert dps[0]["payload"]["amount"] == 100


def test_get_datapoint_decodes_payload(temp_db_conn):
    DataPointRepo(temp_db_conn).create("expense", "u1",
                                        {"amount": 50}, dp_id="dp1")
    qs = QueryService(temp_db_conn)
    dp = qs.get_datapoint("dp1")
    assert dp["payload"] == {"amount": 50}


# ── active_events / user_active_events ─────────────

def test_active_events_excludes_settled(temp_db_conn):
    repo = EventRepo(temp_db_conn)
    repo.create("活跃的", "u1", event_id="e1")
    repo.create("已结算", "u2", event_id="e2")
    repo.settle("e2", "summary_x")

    qs = QueryService(temp_db_conn)
    actives = qs.active_events()
    titles = [e["title"] for e in actives]
    assert "活跃的" in titles
    assert "已结算" not in titles


def test_user_active_events_filters_by_user(temp_db_conn):
    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="e1")
    EventRepo(temp_db_conn).create("事件B", "u2", event_id="e2")

    dp_repo.create("expense", "alice", {"amount": 10}, event_id="e1", dp_id="dp1")
    dp_repo.link_to_event("dp1", "e1")

    qs = QueryService(temp_db_conn)
    alices = qs.user_active_events("alice")
    assert len(alices) == 1
    assert alices[0]["title"] == "事件A"


# ── event_participants ────────────────────────────

def test_event_participants_dedup(temp_db_conn):
    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="e1")
    for i, amt in enumerate([10, 20, 30]):
        dp_repo.create("expense", "alice",
                       {"amount": amt}, event_id="e1", dp_id=f"dp{i}")
        dp_repo.link_to_event(f"dp{i}", "e1")
    dp_repo.create("expense", "bob",
                   {"amount": 40}, event_id="e1", dp_id="dp_bob")
    dp_repo.link_to_event("dp_bob", "e1")

    qs = QueryService(temp_db_conn)
    participants = qs.event_participants("e1")
    assert set(participants) == {"alice", "bob"}


# ── event_due_for_settle ──────────────────────────

def test_event_due_for_settle_finds_past_due(temp_db_conn):
    """到期事件应被检索到。"""
    from datetime import datetime, timedelta
    repo = EventRepo(temp_db_conn)
    # 创建一个 auto_settle_at 已过的事件
    past_iso = (datetime.now() - timedelta(hours=1)).isoformat()
    repo.create("过期的", "u1", auto_settle_at=past_iso, event_id="e_past")

    qs = QueryService(temp_db_conn)
    due = qs.event_due_for_settle()
    titles = [e["title"] for e in due]
    assert "过期的" in titles


def test_event_due_for_settle_skips_future(temp_db_conn):
    """未来才到期的事件不应被检索。"""
    from datetime import datetime, timedelta
    repo = EventRepo(temp_db_conn)
    future_iso = (datetime.now() + timedelta(days=10)).isoformat()
    repo.create("未来的", "u1", auto_settle_at=future_iso, event_id="e_future")

    qs = QueryService(temp_db_conn)
    due = qs.event_due_for_settle()
    titles = [e["title"] for e in due]
    assert "未来的" not in titles


# ── global_debts_between 过滤 settled ──────────────

def test_global_debts_between_excludes_settled(temp_db_conn):
    """阶段 0/1：status='settled' 的 debt 应被排除（修复幽灵债务）。"""
    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="e1")
    # 一笔已结算的 debt
    dp_repo.create("debt", "李四",
                   {"debtor": "李四", "creditor": "张三", "amount": 30, "status": "settled"},
                   event_id="e1", dp_id="dp_settled")
    dp_repo.link_to_event("dp_settled", "e1")
    # 一笔有效的 debt
    dp_repo.create("debt", "李四",
                   {"debtor": "李四", "creditor": "张三", "amount": 50, "status": "active"},
                   event_id="e1", dp_id="dp_active")
    dp_repo.link_to_event("dp_active", "e1")

    qs = QueryService(temp_db_conn)
    debts = qs.global_debts_between("李四", "张三")
    amounts = [d["amount"] for d in debts]
    assert 50 in amounts
    assert 30 not in amounts  # settled 的被过滤


def test_global_owes_summary_returns_none_when_no_debt(temp_db_conn):
    qs = QueryService(temp_db_conn)
    assert qs.global_owes_summary("nobody") is None


def test_global_owes_summary_classifies_direction(temp_db_conn):
    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="e1")
    dp_repo.create("debt", "alice",
                   {"debtor": "alice", "creditor": "bob", "amount": 30},
                   event_id="e1", dp_id="dp1")
    dp_repo.link_to_event("dp1", "e1")
    dp_repo.create("debt", "carol",
                   {"debtor": "carol", "creditor": "alice", "amount": 20},
                   event_id="e1", dp_id="dp2")
    dp_repo.link_to_event("dp2", "e1")

    qs = QueryService(temp_db_conn)
    summary = qs.global_owes_summary("alice")
    assert summary is not None
    assert summary["total_owe"] == 30  # alice 欠 bob
    assert summary["total_owed"] == 20  # carol 欠 alice
    assert summary["net"] == -10  # owed - owe


# ── active_events_with_participants（context 轻量） ─

def test_active_events_with_participants(temp_db_conn):
    dp_repo = DataPointRepo(temp_db_conn)
    EventRepo(temp_db_conn).create("事件A", "u1", event_id="e1")
    dp_repo.create("expense", "alice", {"amount": 10}, event_id="e1", dp_id="dp1")
    dp_repo.link_to_event("dp1", "e1")
    dp_repo.create("expense", "bob", {"amount": 20}, event_id="e1", dp_id="dp2")
    dp_repo.link_to_event("dp2", "e1")

    qs = QueryService(temp_db_conn)
    events = qs.active_events_with_participants()
    assert len(events) >= 1
    e1 = next(e for e in events if e["id"] == "e1")
    assert set(e1["participants"]) == {"alice", "bob"}


# ── ActionLog 字段查询（方案 B 后：不再有关系边） ──

def test_action_log_still_writable_via_field(temp_db_conn):
    """ActionLog 节点仍可创建，且能按 event_id 字段查回。"""
    from src.graph.action_log_repo import ActionLogRepo
    log_repo = ActionLogRepo(temp_db_conn)
    log_id = log_repo.create(event_id="e_field", action_summary="字段关联测试")

    qs = QueryService(temp_db_conn)
    logs = qs.logs_for_event("e_field")
    assert len(logs) == 1
    assert logs[0]["action_summary"] == "字段关联测试"


# ── GraphSearcher 兼容别名 ─────────────────────────

def test_graph_searcher_alias_works(temp_db_conn):
    """``GraphSearcher`` 是 ``QueryService`` 的别名，应可互换使用。"""
    from src.engine.graph_searcher import GraphSearcher
    inst = GraphSearcher(temp_db_conn)
    assert isinstance(inst, QueryService)
    # 反射调用应正常
    result = inst.execute("active_events", {})
    assert isinstance(result, list)
