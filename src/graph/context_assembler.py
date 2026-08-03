"""图上下文组装器 - 把图数据库结构化为 LLM prompt 文本。

阶段 1 重构：所有图查询已委托给 ``QueryService``，本类只负责把查询结果
格式化为自然语言段落。这消除了原版散落在 ``_active_events_light`` /
``_active_events`` / ``_pending_bills`` 等方法中的内联 Cypher（与
QueryService / repos 三处重复）。
"""

from src.graph.query_service import QueryService


class ContextAssembler:
    """从图数据库组装 LLM 上下文。

    纯格式化层：输入是 QueryService 返回的 dict 列表，输出是文本段落。
    """

    def __init__(self, query_service: QueryService | None = None):
        self.queries = query_service or QueryService()

    def assemble_for_event_matching(
        self, sender: str, senders: set[str],
        sender_traces: dict[str, list[dict]],
    ) -> str:
        """组装轻量上下文，仅用于 LLM 匹配活跃事件。

        与 assemble() 不同：不发全量数据，只发"谁最近说了什么 + 活跃事件列表"。

        Args:
            sender: 当前 @bot 的人
            senders: 区间内所有发言者
            sender_traces: {发言人: [最近消息], ...}
        """
        parts = []

        # 参与者最近发言
        trace_lines = []
        for person in sorted(senders):
            msgs = sender_traces.get(person, [])
            if not msgs:
                continue
            short = [m.get("content", "")[:60] for m in msgs[-3:]]  # 每人最多 3 条
            trace_lines.append(f"- {person}: {' | '.join(short)}")
        if trace_lines:
            parts.append("[参与者最近发言]\n" + "\n".join(trace_lines))

        # 活跃事件列表（轻量）—— 通过 QueryService 取
        events = self.queries.active_events_with_participants(limit=10)
        if events:
            lines = []
            for ev in events:
                participants_str = "/".join(ev["participants"]) if ev["participants"] else "无"
                lines.append(f"- id:{ev['id']} {ev['title']}(参与者:{participants_str})")
            parts.append("[活跃事件]\n" + "\n".join(lines))

        return "\n\n".join(parts) if parts else "（无上下文）"

    def assemble(self, user_name: str, group_id: str | None = None) -> str:
        """为主叫用户组装完整图上下文，返回格式化文本。

        Args:
            user_name: 调用者用户名
            group_id: 群号（当前未使用，保留以备将来按群过滤）

        Returns:
            格式化的多段落文本，可直接嵌入 LLM prompt
        """
        parts = []

        ev = self._format_active_events(user_name)
        if ev:
            parts.append(f"[活跃事件]\n{ev}")

        bills = self._format_pending_bills(user_name)
        if bills:
            parts.append(f"[待付账单]\n{bills}")

        dps = self._format_recent_datapoints(user_name, limit=10)
        if dps:
            parts.append(f"[近期数据点]\n{dps}")

        events = self._format_recent_events(limit=5)
        if events:
            parts.append(f"[群内事件]\n{events}")

        return "\n\n".join(parts) if parts else "（无历史上下文）"

    # ── 格式化方法（全部通过 QueryService 取数） ─────────

    def _format_active_events(self, user_name: str) -> str:
        events = self.queries.user_active_events_detailed(user_name, limit=5)
        lines = []
        for ev in events:
            trigger = ev.get("trigger_type", "")
            auto = ev.get("auto_settle_at")
            count = ev.get("dp_count", 0)
            creator = ev.get("created_by", "")
            created = ev.get("created_at")
            title = ev.get("title", "")
            trigger_label = "系统" if trigger == "system" else "手动"
            auto_label = auto if auto else "手动结算"
            created_date = str(created)[:10] if created else "?"
            lines.append(
                f"-「{title}」({trigger_label}开启, {count}个数据点, "
                f"创建者: {creator}, 结算: {auto_label}, 创建于: {created_date})"
            )
        return "\n".join(lines) if lines else ""

    def _format_pending_bills(self, user_name: str) -> str:
        bills = self.queries.pending_bills(user_name, limit=10)
        lines = []
        for dp in bills:
            pl = dp.get("payload", {})
            title = pl.get("bill_title", "?")
            amount = pl.get("per_person", "?")
            lines.append(f"- {title}: {amount} 元 (待付)")
        return "\n".join(lines) if lines else ""

    def _format_recent_datapoints(self, user_name: str, limit: int = 10) -> str:
        items = self.queries.user_datapoints(user_name, limit=limit)
        lines = []
        for dp in items:
            dp_type = dp.get("dp_type", "")
            pl = dp.get("payload", {})
            ts = str(dp.get("created_at", ""))[:10] or "?"
            summary = self._summarize_dp(dp_type, pl)
            lines.append(f"- {ts} [{dp_type}] {summary}")
        return "\n".join(lines) if lines else ""

    def _format_recent_events(self, limit: int = 5) -> str:
        events = self.queries.recent_events(limit=limit)
        lines = []
        for ev in events:
            title = ev.get("title", "")
            status = ev.get("status", "")
            creator = ev.get("created_by", "")
            created = ev.get("created_at")
            auto = ev.get("auto_settle_at")
            created_date = str(created)[:10] if created else "?"
            status_cn = {
                "active": "进行中", "settled": "已结算", "cancelled": "已取消",
            }.get(status, status)
            auto_info = f", 计划自动结算: {str(auto)[:10]}" if auto else ""
            lines.append(f"-「{title}」({status_cn}, 由 {creator} 开启{auto_info})")
        return "\n".join(lines) if lines else ""

    @staticmethod
    def _summarize_dp(dp_type: str, payload: dict) -> str:
        """把数据点 payload 压缩为一行摘要文本。"""
        if dp_type == "expense":
            return f"支出 {payload.get('amount', '?')} {payload.get('category', '')} {payload.get('note', '')}".strip()
        elif dp_type == "income":
            return f"收入 {payload.get('amount', '?')} {payload.get('note', '')}".strip()
        elif dp_type == "bill_item":
            return f"{payload.get('bill_title', '?')} {payload.get('per_person', '?')}元 ({payload.get('status', '?')})"
        elif dp_type == "reservation":
            return f"预定「{payload.get('title', '?')}」{payload.get('time', '')}".strip()
        elif dp_type == "reminder":
            return f"提醒: {payload.get('content', '?')}"
        elif dp_type == "settlement_summary":
            return f"事件结算: {payload.get('event_title', '?')}"
        # fallback: 截取前80字符
        return str(payload)[:80]
