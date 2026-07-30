"""Web 管理后台：基于 FastAPI 的观测与事件管理面板。

挂载到 NoneBot2 内置的 FastAPI 应用上，提供：
  - 仪表盘统计
  - 事件列表与详情（含因果链）
  - 节点浏览器
  - 消息流
  - 事件手动结算 / 取消
"""

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse

from src.core.node import Kind, Node
from src.core.store import Store
from src.core.time import to_iso
from src.engine import FUNCTIONS, Evaluator, InferenceError, all_rules

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

_ADMIN_HTML_PATH = Path(__file__).parent / "static" / "index.html"

# 数据类节点（排除消息/指令/回复/事件）的 kind 集合
_DATA_KINDS = {
    Kind.EXPENSE,
    Kind.BALANCE,
    Kind.DEBT,
    Kind.DEBT_SETTLED,
    Kind.PARTICIPANT,
    Kind.RESERVATION,
    Kind.SETTLEMENT,
}


def get_store() -> Store:
    """FastAPI 依赖：Store 实例。"""
    return Store()


def _node_to_dp(node: Node) -> dict:
    """Node → 前端数据点视图（保持原字段名以兼容页面）。"""
    return {
        "id": node.id,
        "dp_type": node.kind,
        "user_name": node.subject,
        "event_id": node.event_id,
        "payload": node.payload,
        "created_at": to_iso(node.created_at),
    }


def _node_to_event(node: Node) -> dict:
    return {
        "id": node.id,
        "title": node.payload.get("title", ""),
        "status": node.payload.get("status", ""),
        "auto_settle_at": node.payload.get("auto_settle_at", ""),
        "created_by": node.subject,
        "created_at": to_iso(node.created_at),
    }


@router.get("/", response_class=HTMLResponse)
def admin_page() -> str:
    """返回管理后台单页应用。"""
    if not _ADMIN_HTML_PATH.exists():
        raise HTTPException(status_code=500, detail="Admin page not found")
    return _ADMIN_HTML_PATH.read_text(encoding="utf-8")


@router.get("/api/health")
def health() -> dict:
    """健康检查。"""
    return {"status": "ok", "service": "bot-admin"}


@router.get("/api/stats")
def stats(store: Store = Depends(get_store)) -> dict:
    """数据库统计信息。"""
    counts = store.stats()
    data_points = sum(counts.get(k, 0) for k in _DATA_KINDS)
    return {
        "counts": {
            "events": counts.get(Kind.EVENT, 0),
            "datapoints": data_points,
            "messages": counts.get(Kind.MESSAGE, 0),
            "instructions": counts.get(Kind.INSTRUCTION, 0),
            "replies": counts.get(Kind.REPLY, 0),
            "edges": counts.get("_edges", 0),
        },
        "active_events": len(store.active_events()),
    }


@router.get("/api/events")
def list_events(status: str | None = None, store: Store = Depends(get_store)) -> list[dict]:
    """列出所有事件，可按状态筛选。"""
    events = store.nodes_of(Kind.EVENT, limit=1000)
    if status:
        events = [e for e in events if e.payload.get("status") == status]
    return [_node_to_event(e) for e in reversed(events)]


@router.get("/api/events/{event_id}")
def get_event(event_id: str, store: Store = Depends(get_store)) -> dict:
    """单个事件详情：数据点 + 因果链。"""
    event = store.get(event_id)
    if event is None or event.kind != Kind.EVENT:
        raise HTTPException(status_code=404, detail="Event not found")

    nodes = store.list_nodes(event_id=event_id, limit=500)
    in_event = {n.id for n in nodes} | {event.id}
    data_lines = []
    for n in nodes:
        for cause in store.causes(n.id):
            if cause.id in in_event and cause.id != n.id:
                data_lines.append(
                    {
                        "from_id": cause.id,
                        "from_type": cause.kind,
                        "to_id": n.id,
                        "to_type": n.kind,
                        "created_at": to_iso(n.created_at),
                    }
                )
    return {
        "event": _node_to_event(event),
        "datapoints": [_node_to_dp(n) for n in nodes],
        "data_lines": data_lines,
    }


def _run_admin_instruction(op: str, title: str, store: Store) -> None:
    """经引擎执行事件管理指令（结算/取消），与聊天路径同一套语义。"""
    evaluator = Evaluator(store, FUNCTIONS, all_rules())
    instruction = store.add(
        Node(kind=Kind.INSTRUCTION, payload={"op": op, "params": {"title": title}})
    )
    try:
        result = evaluator.run(instruction)
    except InferenceError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    evaluator.materialize(result, instruction)


@router.post("/api/events/{event_id}/settle")
def settle_event(event_id: str, store: Store = Depends(get_store)) -> dict:
    """手动结算事件。"""
    event = store.get(event_id)
    if event is None or event.kind != Kind.EVENT:
        raise HTTPException(status_code=404, detail="Event not found")
    if event.payload.get("status") != "active":
        raise HTTPException(status_code=400, detail="Event is not active")

    _run_admin_instruction("settle_event", event.payload.get("title", ""), store)
    logger.info(f"[admin] 手动结算事件 {event_id}: {event.payload.get('title')}")
    return {"success": True}


@router.post("/api/events/{event_id}/cancel")
def cancel_event(event_id: str, store: Store = Depends(get_store)) -> dict:
    """手动取消事件。"""
    event = store.get(event_id)
    if event is None or event.kind != Kind.EVENT:
        raise HTTPException(status_code=404, detail="Event not found")
    if event.payload.get("status") != "active":
        raise HTTPException(status_code=400, detail="Event is not active")

    _run_admin_instruction("cancel_event", event.payload.get("title", ""), store)
    logger.info(f"[admin] 手动取消事件 {event_id}: {event.payload.get('title')}")
    return {"success": True}


@router.get("/api/datapoints")
def list_datapoints(
    event_id: str | None = None,
    dp_type: str | None = None,
    limit: int = Query(100, ge=1, le=1000),
    store: Store = Depends(get_store),
) -> list[dict]:
    """浏览数据点，支持按事件和类型（kind）筛选。"""
    nodes = store.list_nodes(kind=dp_type, event_id=event_id, limit=limit)
    return [_node_to_dp(n) for n in nodes]


@router.get("/api/datapoints/{dp_id}")
def get_datapoint(dp_id: str, store: Store = Depends(get_store)) -> dict:
    """单个节点详情（含因果前后件）。"""
    node = store.get(dp_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Node not found")
    return {
        **_node_to_dp(node),
        "causes": [_node_to_dp(n) for n in store.causes(dp_id)],
        "effects": [_node_to_dp(n) for n in store.effects(dp_id)],
    }


@router.get("/api/messages")
def list_messages(
    group_id: str | None = None,
    is_directed: bool | None = None,
    limit: int = Query(100, ge=1, le=1000),
    store: Store = Depends(get_store),
) -> list[dict]:
    """查看消息流。"""
    msgs = store.list_messages(group_id=group_id, is_directed=is_directed, limit=limit)
    return [
        {
            "id": m.id,
            "content": m.payload.get("content", ""),
            "sender": m.subject,
            "group_id": m.payload.get("group_id", ""),
            "is_directed": m.payload.get("is_directed", False),
            "timestamp": to_iso(m.created_at),
        }
        for m in msgs
    ]
