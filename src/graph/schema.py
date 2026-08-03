"""kuzu 图数据库 Schema 定义。

精简后的核心模型：5 节点 + 2 关系。

节点表（5）：
  - DataPoint     不可变状态单元（核心业务数据）
  - Event         管理容器（块）
  - ActionLog     行动的轻量审计记录（纯字段，不参与图遍历）
  - FormalLanguage 结构化指令/待输出内容
  - RawMessage    群聊原始消息

关系表（2）：
  - DATA_LINE     DataPoint → DataPoint（因果追溯链，核心）
  - BELONGS_TO    DataPoint → Event（归属关系，核心）

历史说明（方案 B 精简）：
  原版的 8 条关系中，PRODUCED / CONSUMED / GENERATED / TRIGGERED /
  TRANSLATES_TO / MANAGES 这 6 条都是"只写不读"的审计边。它们的关联
  信息已经由列字段承载（FormalLanguage.parent_log_id / parent_message_id，
  DATA_LINE.action_log_id 属性）。删除它们让图结构聚焦于真正参与业务
  查询的两条核心关系。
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
    # ── 关系表（仅保留两条核心关系） ────────────────
    """
    CREATE REL TABLE IF NOT EXISTS DATA_LINE (
        FROM DataPoint TO DataPoint,
        action_log_id STRING,
        event_id STRING,
        created_at TIMESTAMP
    )
    """,
    """
    CREATE REL TABLE IF NOT EXISTS BELONGS_TO (
        FROM DataPoint TO Event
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