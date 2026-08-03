"""DataPoint Repository - 数据点的存取。"""

import json
from src.graph.base_repo import BaseRepo


class DataPointRepo(BaseRepo):
    """DataPoint 节点表 CRUD + 关系操作。"""

    # ── CRUD ────────────────────────────────────

    def create(self, dp_type: str, user_name: str, payload: dict,
               event_id: str | None = None, dp_id: str | None = None) -> str:
        """创建不可变数据点。

        Args:
            dp_type: 数据类型（expense/income/reminder/settlement_summary/reservation...）
            user_name: 所属用户名
            payload: 实际数据
            event_id: 所属事件 ID
            dp_id: 可选 ID

        Returns:
            数据点 ID
        """
        did = dp_id or self.new_id()
        self.execute("""
            CREATE (dp:DataPoint {
                id: $id,
                dp_type: $dp_type,
                user_name: $user_name,
                payload: $payload,
                event_id: $event_id,
                created_at: $now
            })
        """, {
            "id": did,
            "dp_type": dp_type,
            "user_name": user_name,
            "payload": json.dumps(payload, ensure_ascii=False),
            "event_id": event_id or "",
            "now": self.now(),
        })
        return did

    def get(self, dp_id: str) -> dict | None:
        """获取单条数据点（payload 自动解析为 dict）。

        .. deprecated:: 请用 ``QueryService.get_datapoint``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).get_datapoint(dp_id)

    def get_many(self, dp_ids: list[str]) -> list[dict]:
        """批量获取数据点（单条 Cypher，避免 N+1）。

        返回顺序与 ``dp_ids`` 一致；不存在的 id 会被跳过。
        """
        if not dp_ids:
            return []
        # kuzu 对 IN 列表有上限；分批以防 dp_ids 过大
        out: dict[str, dict] = {}
        batch = 500
        for i in range(0, len(dp_ids), batch):
            chunk = dp_ids[i:i + batch]
            result = self.execute(
                "MATCH (dp:DataPoint) WHERE dp.id IN $ids RETURN dp",
                {"ids": chunk},
            )
            while result.has_next():
                node = dict(result.get_next()[0])
                node["payload"] = json.loads(node["payload"])
                out[node["id"]] = node
        # 按入参顺序返回
        return [out[did] for did in dp_ids if did in out]

    def mark_debt_settled(self, dp_id: str) -> None:
        """把 debt dp 的 payload.status 标记为 ``settled``。

        用于穿透还款流程：避免 ``global_debts_between`` 等查询重复返回
        已被 debt_settled / residual debt 取代的原 debt dp。
        注意：payload 仍是不可变审计记录；这里只更新其中的 status 字段，
        而非整条 dp。
        """
        existing = self.get(dp_id)
        if not existing:
            return
        payload = existing.get("payload", {})
        if not isinstance(payload, dict):
            payload = {}
        if payload.get("status") == "settled":
            return
        payload["status"] = "settled"
        self.execute(
            "MATCH (dp:DataPoint {id: $id}) SET dp.payload = $payload",
            {"id": dp_id, "payload": json.dumps(payload, ensure_ascii=False)},
        )

    # ── 关系操作 ────────────────────────────────

    def link_to_event(self, dp_id: str, event_id: str) -> None:
        """建立 BELONGS_TO 关系：DataPoint → Event。"""
        self.execute("""
            MATCH (dp:DataPoint {id: $dp_id})
            MATCH (e:Event {id: $event_id})
            CREATE (dp)-[:BELONGS_TO]->(e)
        """, {"dp_id": dp_id, "event_id": event_id})

    def link_data_line(self, from_dp_id: str, to_dp_id: str,
                       action_log_id: str, event_id: str | None = None) -> None:
        """建立 DATA_LINE 关系：from → to（因果关系）。"""
        self.execute("""
            MATCH (a:DataPoint {id: $from_id})
            MATCH (b:DataPoint {id: $to_id})
            CREATE (a)-[:DATA_LINE {
                action_log_id: $log_id,
                event_id: $event_id,
                created_at: $now
            }]->(b)
        """, {
            "from_id": from_dp_id,
            "to_id": to_dp_id,
            "log_id": action_log_id,
            "event_id": event_id or "",
            "now": self.now(),
        })

    # ── 图查询（阶段 1：委托给 QueryService，避免重复实现） ─────

    def get_data_lines_for_event(self, event_id: str) -> list[dict]:
        """查询某事件下的所有数据线（因果链）。

        .. deprecated:: 请用 ``QueryService.event_data_lines``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).event_data_lines(event_id)

    def get_event_datapoints(self, event_id: str) -> list[dict]:
        """查询某事件下所有数据点。

        .. deprecated:: 请用 ``QueryService.event_datapoints``。
        """
        from src.graph.query_service import QueryService
        return QueryService(self.conn).event_datapoints(event_id)