"""kuzu 图数据库 Schema 定义。

精简后的核心模型：5 节点 + 1 关系。

节点表（5）：
  - DataPoint     不可变状态单元（核心业务数据，自带 event_id 上下文标签）
  - Event         被"开启"的事件实体（存元信息：title/status/auto_settle_at 等）
  - ActionLog     行动的轻量审计记录（纯字段，不参与图遍历）
  - FormalLanguage 结构化指令/待输出内容
  - RawMessage    群聊原始消息

关系表（1）：
  - DATA_LINE     DataPoint → DataPoint（因果追溯链）

设计理念：
  - DataPoint 不"归属"于 Event。事件由命令/dp 开启，事件中的 dp 是独立的
    节点，只是携带 ``event_id`` 字段作为上下文标签。查询"事件下的 dp"
    用 ``dp.event_id = e.id`` 字段匹配，不需要 BELONGS_TO 边。
  - DATA_LINE 是唯一的边类型——因为因果链（expense→balance→debt）无法
    从节点字段推断，必须显式记录。既然只剩这一种边，"边的类型"概念
    自然消失。
"""

from kuzu import Connection


DDL_STATEMENTS = [
    # ── 节点表 ──────────────────────────────────────
    """
    CREATE NODE TABLE IF NOT EXISTS DataPoint (
        id STRING PRIMARY KEY,
        dp_type STRING,
        user_name STRING,
        payload STRING,
        event_id STRING,
        created_at TIMESTAMP
    )
    """,
    """
    CREATE NODE TABLE IF NOT EXISTS Event (
        id STRING PRIMARY KEY,
        title STRING,
        status STRING DEFAULT 'active',
        trigger_type STRING,
        auto_settle_at TIMESTAMP,
        settled_at TIMESTAMP,
        summary_dp_id STRING,
        created_by STRING,
        created_at TIMESTAMP
    )
    """,
    """
    CREATE NODE TABLE IF NOT EXISTS ActionLog (
        id STRING PRIMARY KEY,
        event_id STRING,
        action_summary STRING,
        created_at TIMESTAMP
    )
    """,
    """
    CREATE NODE TABLE IF NOT EXISTS FormalLanguage (
        id STRING PRIMARY KEY,
        source STRING,
        category STRING,
        payload STRING,
        status STRING DEFAULT 'pending',
        parent_message_id STRING,
        parent_log_id STRING,
        created_at TIMESTAMP
    )
    """,
    """
    CREATE NODE TABLE IF NOT EXISTS RawMessage (
        id STRING PRIMARY KEY,
        content STRING,
        is_directed BOOLEAN,
        sender STRING,
        group_id STRING,
        timestamp TIMESTAMP
    )
    """,
    # ── 关系表（仅保留 DATA_LINE：因果追溯链） ─────
    """
    CREATE REL TABLE IF NOT EXISTS DATA_LINE (
        FROM DataPoint TO DataPoint,
        action_log_id STRING,
        event_id STRING,
        created_at TIMESTAMP
    )
    """,
]


def init_schema(conn: Connection) -> None:
    """初始化图数据库 schema。

    所有 DDL 使用 IF NOT EXISTS，可安全重复调用。

    Args:
        conn: kuzu 数据库连接
    """
    for stmt in DDL_STATEMENTS:
        conn.execute(stmt)