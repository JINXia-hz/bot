"""还款规则：穿透还款（跨事件、按金额升序、溢出转反向债权）。"""

from src.core.node import Kind
from src.engine.rule import Derive, Emit, Need, Produce, Ref, Rule

RULES = [
    Rule(
        name="repay",
        op="repay",
        steps=(
            # 全局检索两人之间的未清债务（已升序）
            Need(
                "global_debts_between",
                {"debtor": Ref("params.debtor"), "creditor": Ref("params.creditor")},
                out="debts",
            ),
            # 穿透还款计划：debt_settled 节点 + 溢出反向债权
            Derive(
                "plan_repayment",
                {
                    "debts": Ref("debts"),
                    "amount": Ref("params.amount"),
                    "debtor": Ref("params.debtor"),
                    "creditor": Ref("params.creditor"),
                },
                out="plan",
            ),
            Produce(Ref("plan")),
            # 回复
            Derive(
                "repay_reply",
                {
                    "plan": Ref("plan"),
                    "debtor": Ref("params.debtor"),
                    "creditor": Ref("params.creditor"),
                },
                out="reply",
            ),
            Emit(
                Kind.REPLY,
                {"text": Ref("reply.text"), "data": Ref("reply.data"), "status": "draft"},
                subject=Ref("params.debtor"),
            ),
        ),
    ),
]
