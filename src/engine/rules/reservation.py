"""预定规则：预定 → 关联/创建事件 → 定时提醒。"""

from src.core.node import Kind
from src.engine.rule import Derive, Emit, Guard, Need, Ref, Rule

_reservation_payload = {
    "title": Ref("params.title"),
    "content": Ref("params.content"),
    "time": Ref("params.time"),
    "people": Ref("params.people"),
    "status": "pending",
}


# 预定 + 提醒 + 确认回复的公共步骤（事件 id 来源不同）
def _setup_steps(event_ref: str) -> tuple:
    return (
        # 预定节点
        Emit(
            Kind.RESERVATION,
            _reservation_payload,
            event_id=Ref(event_ref),
            subject=Ref("params.user_name"),
            caused_by=(event_ref,),
            out="reservation",
        ),
        # 定时提醒（提前 1 小时）
        Derive("remind_at", {"time_str": Ref("params.time")}, out="remind"),
        Emit(
            Kind.REPLY,
            {
                "text": "⏰ 预定即将开始的提醒",
                "data": {
                    "op": "reservation_reminder",
                    "title": Ref("params.title"),
                    "time": Ref("params.time"),
                    "people": Ref("params.people"),
                },
                "status": "pending",
                "schedule_at": Ref("remind"),
            },
            event_id=Ref(event_ref),
            caused_by=("reservation",),
        ),
        # 确认回复
        Derive(
            "reservation_reply",
            {
                "title": Ref("params.title"),
                "time": Ref("params.time"),
                "people": Ref("params.people"),
            },
            out="reply",
        ),
        Emit(
            Kind.REPLY,
            {"text": Ref("reply.text"), "data": Ref("reply.data"), "status": "draft"},
            event_id=Ref(event_ref),
            subject=Ref("params.user_name"),
            caused_by=("reservation",),
        ),
    )


RULES = [
    # ── 预定（匹配到已有事件） ───────────────────────
    Rule(
        name="add_reservation_with_event",
        op="add_reservation",
        steps=(
            Need("find_event_like", {"title": Ref("params.title")}, out="event"),
            Guard("found", {"x": Ref("event")}),
            *_setup_steps("event.id"),
        ),
    ),
    # ── 预定（无匹配事件，创建新事件） ───────────────────
    Rule(
        name="add_reservation_creates_event",
        op="add_reservation",
        steps=(
            Need("find_event_like", {"title": Ref("params.title")}, out="event"),
            Guard("empty", {"x": Ref("event")}),
            # 新事件：自动结算时间 = 预定时间
            Derive(
                "event_payload",
                {
                    "title": Ref("params.title"),
                    "auto_settle_at": Ref("params.time"),
                    "auto_settle_hours": Ref("params.auto_settle_hours"),
                    "now": Ref("now"),
                },
                out="ev_payload",
            ),
            Emit(
                Kind.EVENT,
                Ref("ev_payload"),
                subject=Ref("params.user_name"),
                out="new_event",
            ),
            *_setup_steps("new_event.id"),
        ),
    ),
]
