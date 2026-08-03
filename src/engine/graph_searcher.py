"""图搜索引擎 - 兼容入口。

历史定位：本模块曾是查询的实现位置。阶段 1 重构后，所有读取查询
已统一迁移到 ``src.graph.query_service.QueryService`` 作为单一真相源。

本文件保留是为了兼容现有 import：

    from src.engine.graph_searcher import GraphSearcher

新代码请改用：

    from src.graph.query_service import QueryService
"""

from src.graph.query_service import QueryService

# 向后兼容别名：旧代码 ``GraphSearcher(...)`` 等价于 ``QueryService(...)``
GraphSearcher = QueryService

__all__ = ["GraphSearcher", "QueryService"]
