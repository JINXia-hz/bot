"""声明式规则定义。

一条规则 = 匹配的指令 op + 有序步骤序列。规则只声明
"需要哪些输入、产出什么节点"，不描述执行方式。

步骤类型（封闭集合）：
  - Need        从 Store 取输入数据（命名查询，支持 for_each 逐条展开）
  - Derive      调用注册的纯函数做推导
  - Emit        声明产出一个节点（kind + payload + 因果来源）
  - SetStatus   推进管理类节点的状态
  - Produce     应用一个动态产出计划（推导函数返回的 nodes + updates）
  - Guard       条件门（不满足则放弃本条规则，尝试下一条）

步骤参数中的 Ref("key") 表示从上下文中取值（支持点号路径，如 "event.id"）；
上下文未定义的键在取值时立即抛 InferenceError，绝不静默降级。
"""

from dataclasses import dataclass, field
from typing import Any


class InferenceError(Exception):
    """推理过程中的显式错误（未绑定引用、未知查询/函数等）。"""


@dataclass(frozen=True)
class Ref:
    """对上下文键的引用。支持点号路径（如 "event.id"）。"""

    key: str


@dataclass(frozen=True)
class Need:
    """从 Store 查询输入。query 是 Store 的方法名。

    for_each 非空时：对 ctx[for_each] 的每个元素，把元素绑定到
    ctx[item] 后解析 params 并执行查询，out 收集全部结果（与元素一一对应）。
    """

    query: str
    params: dict[str, Any] = field(default_factory=dict)
    out: str = ""
    for_each: str = ""
    item: str = "item"


@dataclass(frozen=True)
class Derive:
    """调用注册的纯函数。fn 是 functions 注册表中的名字。"""

    fn: str
    inputs: dict[str, Any] = field(default_factory=dict)
    out: str = ""


@dataclass(frozen=True)
class Emit:
    """声明产出一个节点。

    caused_by 列出上下文键（其值须为 Node / NodeSpec / node id），
    这些节点与指令节点一起成为新节点的因果前因。
    """

    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: Any = ""
    subject: Any = ""
    caused_by: tuple[str, ...] = ()
    out: str = ""  # 非空时把产出节点规格绑定到上下文（供后续步骤引用其 id）


@dataclass(frozen=True)
class SetStatus:
    """推进管理类节点状态。node 为 Ref，解析为 Node 或 node id。"""

    node: Any = None
    status: str = ""


@dataclass(frozen=True)
class Produce:
    """应用动态产出计划：plan 解析为 {"nodes": [...], "updates": [...]}。

    nodes 元素: {"kind", "payload", "event_id"?, "subject"?, "causes"?}
    updates 元素: {"node_id", "status"}
    由推导函数返回，用于产出数量在运行期才确定的场景（还款、批量结算）。
    """

    plan: Ref = field(default_factory=lambda: Ref("plan"))


@dataclass(frozen=True)
class Guard:
    """条件门：调用注册谓词，结果为假（negate 时为真）则放弃本条规则。"""

    fn: str
    inputs: dict[str, Any] = field(default_factory=dict)
    negate: bool = False


Step = Need | Derive | Emit | SetStatus | Produce | Guard


@dataclass(frozen=True)
class Rule:
    """一条声明式规则。op 匹配 instruction.payload["op"]。"""

    name: str
    op: str
    steps: tuple[Step, ...]
