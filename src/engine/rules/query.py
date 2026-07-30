"""查询规则：余额 / 债务 / 个人欠款 / 全局欠款。

查询规则不产出节点，把答案放入 ctx["result"]，
由编排器取走后交给 LLM 润色为自然语言。
"""

from src.engine.rule import Derive, Guard, Need, Ref, Rule

RULES = [
    # ── 事件余额 ────────────────────────────────
    Rule(
        name="query_balance",
        op="query_balance",
        steps=(
            Need("find_event_like", {"title": Ref("params.event")}, out="event"),
            Guard("found", {"x": Ref("event")}),
            Need("latest_balance", {"event_id": Ref("event.id")}, out="balance"),
            Derive(
                "balance_answer",
                {"event": Ref("event"), "balance": Ref("balance")},
                out="result",
            ),
        ),
    ),
    # ── 债务（限定事件） ───────────────────────────
    Rule(
        name="query_debt_in_event",
        op="query_debt",
        steps=(
            Guard("found", {"x": Ref("params.event")}),
            Need("find_event_like", {"title": Ref("params.event")}, out="event"),
            Guard("found", {"x": Ref("event")}),
            Need("event_debts", {"event_id": Ref("event.id")}, out="debts"),
            Derive(
                "debt_answer",
                {
                    "debts": Ref("debts"),
                    "debtor": Ref("params.debtor"),
                    "creditor": Ref("params.creditor"),
                },
                out="result",
            ),
        ),
    ),
    # ── 债务（跨事件） ────────────────────────────
    Rule(
        name="query_debt_global",
        op="query_debt",
        steps=(
            Guard("empty", {"x": Ref("params.event")}),
            Need(
                "global_debts_between",
                {"debtor": Ref("params.debtor"), "creditor": Ref("params.creditor")},
                out="debts",
            ),
            Derive("debt_answer", {"debts": Ref("debts")}, out="result"),
        ),
    ),
    # ── 某人欠别人（限定事件 / 全局） ─────────────────
    Rule(
        name="query_owes_in_event",
        op="query_owes",
        steps=(
            Guard("found", {"x": Ref("params.event")}),
            Need("find_event_like", {"title": Ref("params.event")}, out="event"),
            Guard("found", {"x": Ref("event")}),
            Need("event_debts", {"event_id": Ref("event.id")}, out="debts"),
            Derive(
                "person_debt_answer",
                {"debts": Ref("debts"), "person": Ref("params.person"), "mode": "owes"},
                out="result",
            ),
        ),
    ),
    Rule(
        name="query_owes_global",
        op="query_owes",
        steps=(
            Guard("empty", {"x": Ref("params.event")}),
            Need("global_debt_summary", {"subject": Ref("params.person")}, out="summary"),
            Derive(
                "person_debt_answer",
                {"debts": Ref("summary.details"), "person": Ref("params.person"), "mode": "owes"},
                out="result",
            ),
        ),
    ),
    # ── 某人被别人欠（限定事件 / 全局） ────────────────
    Rule(
        name="query_owed_by_in_event",
        op="query_owed_by",
        steps=(
            Guard("found", {"x": Ref("params.event")}),
            Need("find_event_like", {"title": Ref("params.event")}, out="event"),
            Guard("found", {"x": Ref("event")}),
            Need("event_debts", {"event_id": Ref("event.id")}, out="debts"),
            Derive(
                "person_debt_answer",
                {"debts": Ref("debts"), "person": Ref("params.person"), "mode": "owed_by"},
                out="result",
            ),
        ),
    ),
    Rule(
        name="query_owed_by_global",
        op="query_owed_by",
        steps=(
            Guard("empty", {"x": Ref("params.event")}),
            Need("global_debt_summary", {"subject": Ref("params.person")}, out="summary"),
            Derive(
                "person_debt_answer",
                {
                    "debts": Ref("summary.details"),
                    "person": Ref("params.person"),
                    "mode": "owed_by",
                },
                out="result",
            ),
        ),
    ),
    # ── 全局欠款汇总 ─────────────────────────────
    Rule(
        name="query_global_debt",
        op="query_global_debt",
        steps=(
            Need("global_debt_summary", {"subject": Ref("params.person")}, out="summary"),
            Derive("identity", {"x": Ref("summary")}, out="result"),
        ),
    ),
]
