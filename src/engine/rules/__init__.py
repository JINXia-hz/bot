"""业务规则库：全部声明式规则的注册入口。"""

from src.engine.rule import Rule
from src.engine.rules import expense, query, repay, reservation, settlement


def all_rules() -> list[Rule]:
    """返回全部业务规则。"""
    return [
        *expense.RULES,
        *query.RULES,
        *repay.RULES,
        *reservation.RULES,
        *settlement.RULES,
    ]
