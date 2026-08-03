"""群聊回复文案模板。

阶段 3 引入：原版的中文 UX 文案（emoji + 结算/取消/失败提示）散落在
orchestrator 的多个 op 分支里，难以维护和 i18n。本模块集中它们。

使用方式：
    from src.pipeline.replies import ReplyTemplates as R
    reply = R.event_settled("火锅局", 3)
"""

from dataclasses import dataclass


class ReplyTemplates:
    """集中所有用户可见的群聊文案。

    设计：每个方法返回纯字符串，无副作用。translator.fl_to_nl 仍负责把
    结构化 payload 润色为自然语言；本类只覆盖"系统状态变更"的固定文案。
    """

    # ── 通用 ────────────────────────────────────────

    @staticmethod
    def fallback_query_failure() -> str:
        return "收到，但我不知道该怎么回复哦 😅"

    @staticmethod
    def instruction_unparseable() -> str:
        return "指令已收到，但无法解析具体操作"

    @staticmethod
    def instruction_executed() -> str:
        return "指令已执行"

    @staticmethod
    def processing_failed() -> str:
        """群聊中暴露错误时的安全文案（不泄漏异常细节）。"""
        return "❌ 处理失败，请稍后重试或检查日志"

    # ── 事件 ────────────────────────────────────────

    @staticmethod
    def event_settled(title: str, participant_count: int) -> str:
        return f"📋 事件「{title}」已结算！{participant_count} 人参与"

    @staticmethod
    def event_auto_settled(title: str, datapoint_count: int) -> str:
        return f"📋 事件「{title}」已自动结算！共 {datapoint_count} 个数据点"

    @staticmethod
    def event_cancelled(title_or_id: str) -> str:
        return f"事件「{title_or_id}」已取消"

    @staticmethod
    def event_opened(title: str) -> str:
        return f"🎉 事件「{title}」已开启"
