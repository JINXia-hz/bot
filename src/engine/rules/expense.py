"""支出规则：记账 → 补入参与者 → 余额重算 → 债务拆解。"""

from src.core.node import Kind
from src.engine.rule import Derive, Emit, Guard, Need, Produce, Ref, Rule

_event_args = {
    "participants": Ref("participants"),
    "users": Ref("params.people"),
    "event_id": Ref("event.id"),
    "event_title": Ref("event.title"),
}

RULES = [
    # ── 记一笔支出（匹配到事件） ─────────────────────
    Rule(
        name="record_expense_with_event",
        op="record_expense",
        steps=(
            # 从 note 匹配事件
            Need("find_event_like", {"title": Ref("params.note")}, out="event"),
            Guard("found", {"x": Ref("event")}),
            # 自动补入新参与者
            Need("event_participants", {"event_id": Ref("event.id")}, out="participants"),
            Derive("plan_add_participants", _event_args, out="participant_plan"),
            Produce(Ref("participant_plan")),
            # 支出节点（原始凭证）
            Emit(
                Kind.EXPENSE,
                {
                    "amount": Ref("params.amount"),
                    "category": Ref("params.category"),
                    "note": Ref("params.note"),
                },
                event_id=Ref("event.id"),
                subject=Ref("params.user_name"),
                caused_by=("event",),
                out="expense",
            ),
            # 余额重算（合并本次支出）
            Need("event_expenses", {"event_id": Ref("event.id")}, out="existing_expenses"),
            Derive(
                "merge_trigger_expense",
                {
                    "expenses": Ref("existing_expenses"),
                    "user_name": Ref("params.user_name"),
                    "amount": Ref("params.amount"),
                },
                out="all_expenses",
            ),
            Derive(
                "ensure_people",
                {"people": Ref("participants"), "users": Ref("params.people")},
                out="people",
            ),
            Derive(
                "compute_balances",
                {"people": Ref("people"), "expenses": Ref("all_expenses")},
                out="balances",
            ),
            Emit(
                Kind.BALANCE,
                {"balances": Ref("balances")},
                event_id=Ref("event.id"),
                caused_by=("expense",),
                out="balance",
            ),
            # 债务拆解
            Derive(
                "plan_debts",
                {
                    "balances": Ref("balances"),
                    "event_id": Ref("event.id"),
                    "cause_id": Ref("balance.id"),
                },
                out="debt_plan",
            ),
            Produce(Ref("debt_plan")),
            # 回复
            Derive(
                "expense_reply",
                {
                    "user_name": Ref("params.user_name"),
                    "amount": Ref("params.amount"),
                    "note": Ref("params.note"),
                    "event": Ref("event"),
                },
                out="reply",
            ),
            Emit(
                Kind.REPLY,
                {"text": Ref("reply.text"), "data": Ref("reply.data"), "status": "draft"},
                event_id=Ref("event.id"),
                subject=Ref("params.user_name"),
                caused_by=("expense",),
            ),
        ),
    ),
    # ── 记一笔支出（无匹配事件，仅存证） ───────────────
    Rule(
        name="record_expense_without_event",
        op="record_expense",
        steps=(
            Need("find_event_like", {"title": Ref("params.note")}, out="event"),
            Guard("empty", {"x": Ref("event")}),
            Emit(
                Kind.EXPENSE,
                {
                    "amount": Ref("params.amount"),
                    "category": Ref("params.category"),
                    "note": Ref("params.note"),
                },
                subject=Ref("params.user_name"),
            ),
            Derive(
                "expense_reply",
                {
                    "user_name": Ref("params.user_name"),
                    "amount": Ref("params.amount"),
                    "note": Ref("params.note"),
                    "event": None,
                },
                out="reply",
            ),
            Emit(
                Kind.REPLY,
                {"text": Ref("reply.text"), "data": Ref("reply.data"), "status": "draft"},
                subject=Ref("params.user_name"),
            ),
        ),
    ),
]
