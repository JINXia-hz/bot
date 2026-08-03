"""事件管理器 - 事件生命周期的管理逻辑。

职责：
  - 统合数据点生成：结算时汇总事件内的所有数据点

历史说明：
  v1 的 ``should_auto_settle`` 关键词匹配决策已删除（决策移交给 LLM +
  规则引擎的 timed 规则，见 settlement_rules.auto_settle_due_events）。
  ``EventAction`` dataclass 也随之废弃。

  pipeline 层调用本管理器生成结算摘要，然后通过 repo 落地。
"""

import json
from typing import Any


class EventManager:
    """事件结算摘要生成器。

    纯逻辑层，不直接操作数据库。
    """

    def generate_summary(
        self,
        event: dict,
        datapoints: list[dict],
        data_lines: list[dict],
    ) -> dict:
        """生成事件的统合数据点。

        汇总事件内所有数据点，产出结算摘要。

        Args:
            event: 事件字典
            datapoints: 事件内所有数据点
            data_lines: 事件内所有数据线

        Returns:
            统合数据点的 payload dict
        """
        # 按类型分组统计
        type_counts: dict[str, int] = {}
        users: set[str] = set()
        total_expense = 0.0
        total_income = 0.0

        for dp in datapoints:
            pl = dp.get("payload", {})
            if isinstance(pl, str):
                try:
                    pl = json.loads(pl)
                except (json.JSONDecodeError, TypeError):
                    pl = {}

            dp_type = dp.get("dp_type", "unknown")
            type_counts[dp_type] = type_counts.get(dp_type, 0) + 1
            user = dp.get("user_name", "")
            if user:
                users.add(user)

            if dp_type == "expense":
                total_expense += float(pl.get("amount", 0) or 0)
            elif dp_type == "income":
                total_income += float(pl.get("amount", 0) or 0)

        return {
            "type": "event_summary",
            "event_title": event.get("title", ""),
            "duration": f"{event.get('created_at', '')} → {event.get('settled_at', '')}",
            "participants": sorted(users),
            "total_datapoints": len(datapoints),
            "total_data_lines": len(data_lines),
            "type_breakdown": type_counts,
            "financial_summary": {
                "total_expense": round(total_expense, 2),
                "total_income": round(total_income, 2),
                "net": round(total_income - total_expense, 2),
            },
        }
