"""FormalLanguage Repository - 格式语言的存取。"""

import json
from src.graph.base_repo import BaseRepo


# ── 枚举常量 ──────────────────────────────────────

class FLSource:
    LLM_TRANSLATED = "llm_translated"
    MANUAL = "manual"
    ACTION_GENERATED = "action_generated"


class FLCategory:
    EVENT_MANAGEMENT = "event_management"
    GENERAL_INSTRUCTION = "general_instruction"
    OUTPUT_IMMEDIATE = "output_immediate"    # 即刻回复
    OUTPUT_SCHEDULED = "output_scheduled"    # 定时回复


class FLStatus:
    PENDING = "pending"
    EXECUTED = "executed"
    SCHEDULED = "scheduled"        # 等待定时触发
    REPLIED = "replied"            # 已回复


class FormalLanguageRepo(BaseRepo):
    """FormalLanguage 节点表 CRUD + 关系操作。"""

    # ── CRUD ────────────────────────────────────

    def create(self, payload: dict, source: str, category: str,
               status: str = FLStatus.PENDING,
               parent_message_id: str | None = None,
               parent_log_id: str | None = None,
               fl_id: str | None = None) -> str:
        """创建一条格式语言记录。

        Args:
            payload: 结构化指令体（dict）
            source: 来源（llm_translated / manual / action_generated）
            category: 类别（event_management / general_instruction / output_pending）
            status: 状态
            parent_message_id: 如果是翻译来源，关联的 RawMessage ID
            parent_log_id: 如果是行动产出，关联的 ActionLog ID
            fl_id: 可选 ID

        Returns:
            格式语言 ID
        """
        fid = fl_id or self.new_id()
        self.execute("""
            CREATE (fl:FormalLanguage {
                id: $id,
                source: $source,
                category: $category,
                payload: $payload,
                status: $status,
                parent_message_id: $parent_message_id,
                parent_log_id: $parent_log_id,
                created_at: $now
            })
        """, {
            "id": fid,
            "source": source,
            "category": category,
            "payload": json.dumps(payload, ensure_ascii=False),
            "status": status,
            "parent_message_id": parent_message_id or "",
            "parent_log_id": parent_log_id or "",
            "now": self.now(),
        })
        return fid

    def get(self, fl_id: str) -> dict | None:
        """获取单条格式语言（payload 自动解析为 dict）。"""
        result = self.execute(
            "MATCH (fl:FormalLanguage {id: $id}) RETURN fl",
            {"id": fl_id},
        )
        if result.has_next():
            row = result.get_next()
            node = dict(row[0])
            node["payload"] = json.loads(node["payload"])
            return node
        return None

    def update_status(self, fl_id: str, status: str) -> None:
        """更新格式语言的状态。"""
        self.execute(
            "MATCH (fl:FormalLanguage {id: $id}) SET fl.status = $status",
            {"id": fl_id, "status": status},
        )

    def list_by_status(self, status: str) -> list[dict]:
        """按状态查询格式语言列表。"""
        result = self.execute("""
            MATCH (fl:FormalLanguage {status: $status})
            RETURN fl
            ORDER BY fl.created_at ASC
        """, {"status": status})
        items = []
        while result.has_next():
            row = result.get_next()
            node = dict(row[0])
            node["payload"] = json.loads(node["payload"])
            items.append(node)
        return items

    def list_pending_instructions(self) -> list[dict]:
        """获取所有待执行的指令（非输出类）。

        .. deprecated:: 请用 ``QueryService.pending_instructions``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).pending_instructions()

    def list_due_scheduled(self) -> list[dict]:
        """查询所有到期的定时回复 FL。

        .. deprecated:: 请用 ``QueryService.due_scheduled_fls``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).due_scheduled_fls()

    # 关系操作已在方案 B 精简中删除（TRANSLATES_TO / MANAGES / TRIGGERED /
    # GENERATED 这 4 条关系均为"只写不读"，关联信息改由列字段承载：
    #   - parent_message_id 列：FL ← RawMessage 的关联
    #   - parent_log_id 列：FL ← ActionLog 的关联
    # 需要时直接按字段查询，不再走图遍历）。