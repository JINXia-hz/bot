"""ActionLog Repository - 行动日志的存取。

方案 B 精简后：本类只保留纯 CRUD。原 PRODUCED/CONSUMED/GENERATED/TRIGGERED
四条关系遍历查询已随关系表一同删除（只写不读）。

如需追溯"某个 dp 由哪次行动产出"，用 DATA_LINE.action_log_id 属性溯源；
如需"某个 FL 由哪个 action 产出"，用 FormalLanguage.parent_log_id 列字段查。
"""


class ActionLogRepo:
    """ActionLog 节点表 CRUD（已不继承 BaseRepo，仅做字段写入）。"""

    def __init__(self, conn=None):
        # 延迟 import 避免循环
        if conn is None:
            from src.graph.connection import get_connection
            conn = get_connection()
        self.conn = conn

    def execute(self, query, params=None):
        if params is None:
            params = {}
        return self.conn.execute(query, params)

    @staticmethod
    def new_id():
        from src.graph.base_repo import _new_id
        return _new_id()

    @staticmethod
    def now():
        from src.graph.base_repo import _now_dt
        return _now_dt()

    def create(self, event_id=None, action_summary="", log_id=None):
        """创建一条行动日志。

        Args:
            event_id: 所属事件 ID
            action_summary: 行动描述
            log_id: 可选 ID

        Returns:
            日志 ID
        """
        lid = log_id or self.new_id()
        self.execute("""
            CREATE (log:ActionLog {
                id: $id,
                event_id: $event_id,
                action_summary: $action_summary,
                created_at: $now
            })
        """, {
            "id": lid,
            "event_id": event_id or "",
            "action_summary": action_summary,
            "now": self.now(),
        })
        return lid

    def get(self, log_id):
        """获取单条行动日志。"""
        result = self.execute(
            "MATCH (log:ActionLog {id: $id}) RETURN log",
            {"id": log_id},
        )
        if result.has_next():
            return dict(result.get_next()[0])
        return None

    def get_logs_for_event(self, event_id):
        """查询某事件的所有行动日志（按 event_id 字段查）。

        .. deprecated:: 请用 ``QueryService.logs_for_event``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).logs_for_event(event_id)
