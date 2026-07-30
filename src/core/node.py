"""数据点模型。

有向图里只有这一种节点：kind 区分语义，payload 承载数据。
- event_id / subject 是查询索引列（可空），payload 只存不查；
- 节点不可变；唯一的例外是管理类节点（event / reservation / reply）
  的 payload.status，允许原地推进；
- 节点之间的因果边表示"B 由 A 推导/引发"，边即审计链。
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypedDict

from src.core.time import now


class Kind:
    """节点类型词汇表（开放集合，新增能力时在此登记）。"""

    MESSAGE = "message"  # 群聊原始消息
    INSTRUCTION = "instruction"  # LLM 产出的结构化指令（FL 输入）
    REPLY = "reply"  # 待发送/已发送的回复（FL 输出）
    EVENT = "event"  # 事件（管理容器，status 可变）
    EXPENSE = "expense"  # 一笔支出
    BALANCE = "balance"  # 一次余额重算结果
    DEBT = "debt"  # 一条债务
    DEBT_SETTLED = "debt_settled"  # 一笔清偿（因果边连向被清偿的 debt）
    PARTICIPANT = "participant"  # 事件参与者入项
    RESERVATION = "reservation"  # 预定（管理容器，status 可变）
    SETTLEMENT = "settlement"  # 结算摘要


# ── payload 结构约定（代码层约束，DB 不感知） ─────────────


class MessagePayload(TypedDict, total=False):
    content: str
    group_id: str
    is_directed: bool
    mentions: list[str]


class InstructionPayload(TypedDict, total=False):
    op: str  # record_expense / repay / reserve / settle / tick / ...
    params: dict[str, Any]


class ReplyPayload(TypedDict, total=False):
    text: str
    status: str  # pending / sent
    schedule_at: str  # ISO，定时回复的触发时间


class EventPayload(TypedDict, total=False):
    title: str
    status: str  # active / settled / cancelled
    auto_settle_at: str  # ISO


class ExpensePayload(TypedDict, total=False):
    amount: float
    category: str
    note: str


class BalancePayload(TypedDict, total=False):
    # {人名: {"paid": float, "owe": float, "net": float}}
    balances: dict[str, dict[str, float]]


class DebtPayload(TypedDict, total=False):
    debtor: str
    creditor: str
    amount: float


class DebtSettledPayload(TypedDict, total=False):
    debtor: str
    creditor: str
    amount: float
    status: str  # fully_paid / partial / overflow_credit


class ReservationPayload(TypedDict, total=False):
    title: str
    content: str
    time: str  # ISO，到期时间
    people: list[str]
    status: str  # pending / activated


class SettlementPayload(TypedDict, total=False):
    event_title: str
    participants: list[str]
    financial_summary: dict[str, Any]


@dataclass
class Node:
    """图中唯一的数据点。"""

    kind: str
    payload: dict[str, Any]
    id: str = ""
    event_id: str = ""
    subject: str = ""
    created_at: datetime = field(default_factory=now)

    def to_dict(self) -> dict[str, Any]:
        from src.core.time import to_iso

        return {
            "id": self.id,
            "kind": self.kind,
            "event_id": self.event_id,
            "subject": self.subject,
            "payload": self.payload,
            "created_at": to_iso(self.created_at),
        }
