"""Web 管理后台 API 测试。"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.core.node import Kind, Node
from src.web.admin import get_store, router
from tests.conftest import run_instruction


@pytest.fixture
def client(store, evaluator):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_store] = lambda: store
    # 预置数据
    run_instruction(
        store,
        evaluator,
        "open_event",
        title="火锅局",
        auto_settle_at="",
        auto_settle_hours=24,
        user_name="张三",
    )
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
    store.add(
        Node(
            kind=Kind.MESSAGE,
            subject="张三",
            payload={"content": "hi", "group_id": "g1", "is_directed": True},
        )
    )
    return TestClient(app)


def test_health(client):
    assert client.get("/admin/api/health").json()["status"] == "ok"


def test_stats(client):
    data = client.get("/admin/api/stats").json()
    assert data["active_events"] == 1
    assert data["counts"]["events"] == 1
    assert data["counts"]["datapoints"] > 0
    assert data["counts"]["messages"] == 1
    assert data["counts"]["edges"] > 0


def test_list_events(client):
    events = client.get("/admin/api/events").json()
    assert len(events) == 1
    assert events[0]["title"] == "火锅局"
    assert events[0]["status"] == "active"


def test_event_detail_with_causal_lines(client):
    event_id = client.get("/admin/api/events").json()[0]["id"]
    data = client.get(f"/admin/api/events/{event_id}").json()
    kinds = {dp["dp_type"] for dp in data["datapoints"]}
    assert "expense" in kinds and "balance" in kinds
    assert data["data_lines"]  # 因果链非空


def test_settle_and_cancel(client, store):
    event_id = client.get("/admin/api/events").json()[0]["id"]
    res = client.post(f"/admin/api/events/{event_id}/settle")
    assert res.json()["success"] is True
    assert store.get(event_id).payload["status"] == "settled"
    # 已结算事件不能再结算
    assert client.post(f"/admin/api/events/{event_id}/settle").status_code == 400


def test_cancel_event(client, store):
    event_id = client.get("/admin/api/events").json()[0]["id"]
    assert client.post(f"/admin/api/events/{event_id}/cancel").json()["success"] is True
    assert store.get(event_id).payload["status"] == "cancelled"


def test_datapoints_filter(client):
    event_id = client.get("/admin/api/events").json()[0]["id"]
    dps = client.get(f"/admin/api/datapoints?event_id={event_id}&dp_type=expense").json()
    assert len(dps) == 1
    assert dps[0]["dp_type"] == "expense"
    detail = client.get(f"/admin/api/datapoints/{dps[0]['id']}").json()
    assert "causes" in detail and "effects" in detail


def test_messages(client):
    msgs = client.get("/admin/api/messages?is_directed=true").json()
    assert len(msgs) == 1
    assert msgs[0]["content"] == "hi"
    assert "timestamp" in msgs[0]
