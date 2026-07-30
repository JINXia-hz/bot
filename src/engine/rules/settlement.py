"""结算与定时规则。

- tick：系统定时指令，激活到期预定 + 结算到期事件
- open_event / settle_event / cancel_event：LLM 或管理后台指令
"""

from src.core.node import Kind
from src.engine.rule import Derive, Emit, Guard, Need, Produce, Ref, Rule, SetStatus

RULES = [
    # ── 定时 tick：到期预定激活 + 到期事件结算 ───────────
    Rule(
        name="tick",
        op="tick",
        steps=(
            # 1. 到期预定 → 激活通知
            Need("due_reservations", {"at": Ref("now")}, out="due_res"),
            Derive("plan_activations", {"reservations": Ref("due_res")}, out="act_plan"),
            Produce(Ref("act_plan")),
            # 2. 到期事件 → 批量结算
            Need("due_events", {"at": Ref("now")}, out="due_events"),
            Need(
                "event_expenses",
                {"event_id": Ref("item.id")},
                out="expenses_lists",
                for_each="due_events",
            ),
            Need(
                "event_participants",
                {"event_id": Ref("item.id")},
                out="participants_lists",
                for_each="due_events",
            ),
            Need(
                "event_debts",
                {"event_id": Ref("item.id")},
                out="debts_lists",
                for_each="due_events",
            ),
            Derive(
                "build_settlements",
                {
                    "events": Ref("due_events"),
                    "expenses_lists": Ref("expenses_lists"),
                    "participants_lists": Ref("participants_lists"),
                    "debts_lists": Ref("debts_lists"),
                },
                out="settle_plan",
            ),
            Produce(Ref("settle_plan")),
        ),
    ),
    # ── 开启事件 ────────────────────────────────
    Rule(
        name="open_event",
        op="open_event",
        steps=(
            Derive(
                "event_payload",
                {
                    "title": Ref("params.title"),
                    "auto_settle_at": Ref("params.auto_settle_at"),
                    "auto_settle_hours": Ref("params.auto_settle_hours"),
                    "now": Ref("now"),
                },
                out="ev_payload",
            ),
            Emit(Kind.EVENT, Ref("ev_payload"), subject=Ref("params.user_name"), out="new_event"),
            # 创建者自动成为参与者
            Emit(
                Kind.PARTICIPANT,
                {"event_title": Ref("params.title"), "role": "participant"},
                event_id=Ref("new_event.id"),
                subject=Ref("params.user_name"),
                caused_by=("new_event",),
            ),
            Derive(
                "open_reply",
                {"event": Ref("new_event"), "title": Ref("params.title")},
                out="reply",
            ),
            Emit(
                Kind.REPLY,
                {"text": Ref("reply.text"), "data": Ref("reply.data"), "status": "draft"},
                event_id=Ref("new_event.id"),
                subject=Ref("params.user_name"),
                caused_by=("new_event",),
            ),
        ),
    ),
    # ── 手动结算 ────────────────────────────────
    Rule(
        name="settle_event",
        op="settle_event",
        steps=(
            Need("find_event_by_title", {"title": Ref("params.title")}, out="event"),
            Guard("found", {"x": Ref("event")}),
            Need("event_expenses", {"event_id": Ref("event.id")}, out="expenses"),
            Need("event_participants", {"event_id": Ref("event.id")}, out="participants"),
            Need("event_debts", {"event_id": Ref("event.id")}, out="debts"),
            Derive(
                "build_settlements",
                {
                    "events": [Ref("event")],
                    "expenses_lists": [Ref("expenses")],
                    "participants_lists": [Ref("participants")],
                    "debts_lists": [Ref("debts")],
                },
                out="settle_plan",
            ),
            Produce(Ref("settle_plan")),
        ),
    ),
    # ── 取消事件 ────────────────────────────────
    Rule(
        name="cancel_event",
        op="cancel_event",
        steps=(
            Need("find_event_by_title", {"title": Ref("params.title")}, out="event"),
            Guard("found", {"x": Ref("event")}),
            SetStatus(Ref("event"), "cancelled"),
            Derive("cancel_reply", {"title": Ref("params.title")}, out="reply"),
            Emit(
                Kind.REPLY,
                {"text": Ref("reply.text"), "data": Ref("reply.data"), "status": "draft"},
                event_id=Ref("event.id"),
                caused_by=("event",),
            ),
        ),
    ),
]
