"""Web 管理后台 - 基于 FastAPI 的观测与事件管理面板。

挂载到 NoneBot2 内置的 FastAPI 应用上，提供：
  - 仪表盘统计
  - 事件列表与详情
  - 数据点浏览器
  - 原始消息流
  - 事件手动结算 / 取消（阶段 3 起统一走 EventService）
"""

import json
import logging
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from src.graph.connection import get_connection
from src.graph.data_point_repo import DataPointRepo
from src.graph.event_repo import EventRepo, EventStatus
from src.graph.query_service import QueryService
from src.pipeline.event_service import EventService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

_STATIC_DIR = Path(__file__).parent / "static"
_ADMIN_HTML_PATH = _STATIC_DIR / "index.html"


def _admin_token() -> str | None:
    """读取 admin 鉴权 token（来自 .env 的 ADMIN_TOKEN）。

    若未配置则返回 None（兼容无鉴权的本地开发场景，但阶段 6 起建议必配）。
    """
    return os.getenv("ADMIN_TOKEN") or None


def _is_loopback(request: Request) -> bool:
    """判断请求是否来自本地回环。"""
    client = request.client
    if client is None:
        return False
    return client.host in ("127.0.0.1", "::1", "localhost")


async def _require_admin(request: Request) -> None:
    """鉴权：若配置了 ADMIN_TOKEN，则请求需在 ``X-Admin-Token`` 头携带它；
    否则只允许本地回环访问写操作。

    读操作（GET）不做强制鉴权以兼容现有前端，仅对写操作（POST）生效。
    """
    token = _admin_token()
    if token is not None:
        provided = request.headers.get("X-Admin-Token", "")
        if provided != token:
            raise HTTPException(status_code=401, detail="Unauthorized: invalid admin token")
        return
    # 未配置 token：只允许本地回环
    if not _is_loopback(request):
        raise HTTPException(
            status_code=403,
            detail="Admin writes are restricted to loopback unless ADMIN_TOKEN is set",
        )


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
def stats() -> dict:
    """返回数据库统计信息。"""
    conn = get_connection()
    qs = QueryService(conn)
    counts: dict[str, int] = {}
    for label in ("Event", "DataPoint", "RawMessage", "FormalLanguage", "ActionLog"):
        result = conn.execute(f"MATCH (n:{label}) RETURN COUNT(n) AS cnt")
        counts[f"{label.lower()}s"] = result.get_next()[0] if result.has_next() else 0

    active_count = len(qs.active_events())

    return {"counts": counts, "active_events": active_count}


@router.get("/api/events")
def list_events(status: str | None = None) -> list[dict]:
    """列出所有事件，可按状态筛选。"""
    conn = get_connection()
    if status:
        result = conn.execute(
            "MATCH (e:Event {status: $status}) RETURN e ORDER BY e.created_at DESC",
            {"status": status},
        )
    else:
        result = conn.execute("MATCH (e:Event) RETURN e ORDER BY e.created_at DESC")

    events = []
    while result.has_next():
        events.append(dict(result.get_next()[0]))
    return events


@router.get("/api/events/{event_id}")
def get_event(event_id: str) -> dict:
    """获取单个事件详情，包括其数据点和数据线。"""
    conn = get_connection()
    qs = QueryService(conn)

    event = qs.get_event(event_id)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")

    datapoints = qs.event_datapoints(event_id)
    data_lines = qs.event_data_lines(event_id)
    return {"event": event, "datapoints": datapoints, "data_lines": data_lines}


@router.post("/api/events/{event_id}/settle")
async def settle_event(event_id: str, request: Request) -> dict:
    """手动结算事件：统一走 EventService（与 bot 的 settle 同一逻辑）。"""
    await _require_admin(request)

    conn = get_connection()
    try:
        service = EventService(
            event_repo=EventRepo(conn),
            dp_repo=DataPointRepo(conn),
            query_service=QueryService(conn),
        )
        result = service.settle(event_id)
    except ValueError as e:
        msg = str(e)
        if "不存在" in msg:
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=400, detail=msg)

    logger.info(f"[admin] 手动结算事件 {event_id}")
    return {
        "success": True,
        "summary_dp_id": result["summary_dp_id"],
        "summary": result["summary"],
    }


@router.post("/api/events/{event_id}/cancel")
async def cancel_event(event_id: str, request: Request) -> dict:
    """手动取消事件：统一走 EventService。"""
    await _require_admin(request)

    conn = get_connection()
    try:
        service = EventService(event_repo=EventRepo(conn))
        result = service.cancel(event_id)
    except ValueError as e:
        msg = str(e)
        if "不存在" in msg:
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=400, detail=msg)

    logger.info(f"[admin] 手动取消事件 {event_id}")
    return {"success": True}


@router.get("/api/datapoints")
def list_datapoints(
    event_id: str | None = None,
    dp_type: str | None = None,
    limit: int = Query(100, ge=1, le=1000),
) -> list[dict]:
    """浏览数据点，支持按事件和类型筛选。"""
    conn = get_connection()

    conditions: list[str] = []
    params: dict = {"limit": limit}
    if event_id:
        conditions.append("dp.event_id = $event_id")
        params["event_id"] = event_id
    if dp_type:
        conditions.append("dp.dp_type = $dp_type")
        params["dp_type"] = dp_type

    where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
    query = f"""
        MATCH (dp:DataPoint)
        {where_clause}
        RETURN dp
        ORDER BY dp.created_at DESC
        LIMIT $limit
    """

    result = conn.execute(query, params)
    items = []
    while result.has_next():
        row = result.get_next()
        node = dict(row[0])
        node["payload"] = json.loads(node["payload"])
        items.append(node)
    return items


@router.get("/api/datapoints/{dp_id}")
def get_datapoint(dp_id: str) -> dict:
    """获取单个数据点详情。"""
    conn = get_connection()
    dp_repo = DataPointRepo(conn)
    dp = dp_repo.get(dp_id)
    if not dp:
        raise HTTPException(status_code=404, detail="DataPoint not found")
    return dp


@router.get("/api/messages")
def list_messages(
    group_id: str | None = None,
    is_directed: bool | None = None,
    limit: int = Query(100, ge=1, le=1000),
) -> list[dict]:
    """查看原始消息流。"""
    conn = get_connection()

    conditions: list[str] = []
    params: dict = {"limit": limit}
    if group_id:
        conditions.append("m.group_id = $group_id")
        params["group_id"] = group_id
    if is_directed is not None:
        conditions.append("m.is_directed = $is_directed")
        params["is_directed"] = is_directed

    where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
    query = f"""
        MATCH (m:RawMessage)
        {where_clause}
        RETURN m
        ORDER BY m.timestamp DESC
        LIMIT $limit
    """

    result = conn.execute(query, params)
    items = []
    while result.has_next():
        items.append(dict(result.get_next()[0]))
    return items
