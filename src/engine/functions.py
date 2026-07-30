"""引擎纯函数注册表。

规则通过 Derive/Guard 按名字调用这里注册的函数。
所有函数都是纯函数：只依赖入参，不访问 Store / 配置 / 时钟，
输入输出均为普通数据结构（Node 只读字段，不做 IO）。
"""

from datetime import datetime, timedelta
from typing import Any

from src.core.node import Kind, Node

# ── 谓词（Guard 用） ─────────────────────────────


def found(x: Any) -> bool:
    """查询结果非空。"""
    if x is None:
        return False
    if isinstance(x, list | dict | str):
        return len(x) > 0
    return True


def empty(x: Any) -> bool:
    """查询结果为空（found 的反面）。"""
    return not found(x)


# ── 支出 / 余额 / 债务 ───────────────────────────


def merge_trigger_expense(
    expenses: list[Node],
    user_name: str,
    amount: float,
    category: str = "",
    note: str = "",
) -> list[dict[str, Any]]:
    """把本次新支出（尚未落库）并入已有支出列表，供余额重算。"""
    merged = [{"subject": e.subject, "amount": float(e.payload.get("amount", 0))} for e in expenses]
    merged.append({"subject": user_name, "amount": float(amount)})
    return merged


def ensure_people(people: list[str], users: list[str]) -> list[str]:
    """把 users 中不在 people 里的人追加进去（保序去重）。"""
    out = list(people)
    for u in users:
        if u and u not in out:
            out.append(u)
    return out


def compute_balances(
    people: list[str], expenses: list[dict[str, Any]]
) -> dict[str, dict[str, float]]:
    """均摊计算：每人 已付 / 应付 / 净额。

    expenses 元素: {"subject": 人名, "amount": 金额}
    返回: {人名: {"paid": ..., "owe": ..., "net": ...}}
    """
    if not people:
        return {}
    total = sum(float(e.get("amount", 0)) for e in expenses)
    per = total / len(people)
    balances: dict[str, dict[str, float]] = {}
    for person in people:
        paid = sum(float(e.get("amount", 0)) for e in expenses if e.get("subject") == person)
        balances[person] = {
            "paid": round(paid, 2),
            "owe": round(per, 2),
            "net": round(paid - per, 2),
        }
    return balances


def plan_debts(
    balances: dict[str, dict[str, float]],
    event_id: str,
    cause_id: str = "",
) -> dict[str, Any]:
    """把余额净额贪心拆解为债务节点计划（Produce 计划）。"""
    creditors = [(p, d["net"]) for p, d in balances.items() if d["net"] > 0.01]
    debtors = [(p, -d["net"]) for p, d in balances.items() if d["net"] < -0.01]

    nodes = []
    ci = 0
    for debtor, debt_amount in debtors:
        remaining = debt_amount
        while remaining > 0.01 and ci < len(creditors):
            creditor, credit = creditors[ci]
            if credit < 0.01:
                ci += 1
                continue
            assign = round(min(remaining, credit), 2)
            nodes.append(
                {
                    "kind": Kind.DEBT,
                    "payload": {"debtor": debtor, "creditor": creditor, "amount": assign},
                    "event_id": event_id,
                    "subject": debtor,
                    "causes": [cause_id] if cause_id else [],
                }
            )
            remaining = round(remaining - assign, 2)
            creditors[ci] = (creditor, round(credit - assign, 2))
            if remaining < 0.01:
                break
    return {"nodes": nodes, "updates": []}


def plan_add_participants(
    participants: list[str],
    users: list[str],
    event_id: str,
    event_title: str,
) -> dict[str, Any]:
    """为尚未入事件的人生成 participant 节点计划。"""
    nodes = [
        {
            "kind": Kind.PARTICIPANT,
            "payload": {"event_title": event_title, "role": "participant"},
            "event_id": event_id,
            "subject": u,
        }
        for u in users
        if u and u not in participants
    ]
    return {"nodes": nodes, "updates": []}


# ── 穿透还款 ─────────────────────────────────────


def plan_repayment(
    debts: list[dict[str, Any]],
    amount: float,
    debtor: str,
    creditor: str,
) -> dict[str, Any]:
    """穿透还款计划：按金额升序逐一清偿，溢出转为反向债权。

    debts 元素（Store.global_debts_between 的输出，已按金额升序）:
      {"debt_id", "debtor", "creditor", "event_id", "remaining"}
    产出 debt_settled 节点（因果边连向被清偿的 debt）；
    全部还清仍有剩余时，产出一条反向 debt 节点。
    """
    remaining = float(amount)
    nodes = []

    for debt in debts:
        if remaining <= 0.01:
            break
        owe = float(debt.get("remaining", 0))
        paid = round(min(remaining, owe), 2)
        status = "fully_paid" if paid >= owe - 0.01 else "partial"
        nodes.append(
            {
                "kind": Kind.DEBT_SETTLED,
                "payload": {
                    "debtor": debtor,
                    "creditor": creditor,
                    "amount": paid,
                    "status": status,
                },
                "event_id": debt.get("event_id", ""),
                "subject": debtor,
                "causes": [debt["debt_id"]],
            }
        )
        remaining = round(remaining - paid, 2)

    overflow = 0.0
    if remaining > 0.01:
        overflow = remaining
        nodes.append(
            {
                "kind": Kind.DEBT,
                "payload": {
                    "debtor": creditor,
                    "creditor": debtor,
                    "amount": round(remaining, 2),
                    "status": "overpaid",
                },
                "subject": creditor,
                "causes": [],
            }
        )

    return {
        "nodes": nodes,
        "updates": [],
        "settled_total": round(float(amount) - overflow, 2),
        "overflow": round(overflow, 2),
    }


# ── 查询答案组装 ─────────────────────────────────


def balance_answer(event: Node, balance: Node | None) -> dict[str, Any]:
    """事件余额查询答案。"""
    return {
        "event_title": event.payload.get("title", ""),
        "balances": (balance.payload.get("balances", {}) if balance else {}),
    }


def debt_answer(
    debts: list[dict[str, Any]], debtor: str = "", creditor: str = ""
) -> dict[str, Any]:
    """债务查询答案（按人过滤未清债务）。"""
    matched = [
        {"debtor": d["debtor"], "creditor": d["creditor"], "amount": d["remaining"]}
        for d in debts
        if (not debtor or d["debtor"] == debtor) and (not creditor or d["creditor"] == creditor)
    ]
    return {"debts": matched, "total": round(sum(d["amount"] for d in matched), 2)}


def person_debt_answer(debts: list[dict[str, Any]], person: str, mode: str) -> dict[str, Any]:
    """某人欠别人（mode=owes）或被别人欠（mode=owed_by）的答案。"""
    if mode == "owes":
        matched = [d for d in debts if d["debtor"] == person]
    else:
        matched = [d for d in debts if d["creditor"] == person]
    items = [
        {"debtor": d["debtor"], "creditor": d["creditor"], "amount": d["remaining"]}
        for d in matched
    ]
    return {
        "person": person,
        "mode": mode,
        "debts": items,
        "total": round(sum(i["amount"] for i in items), 2),
    }


def identity(x: Any) -> Any:
    """原样返回（查询结果直接透传为答案）。"""
    return x


# ── 预定 / 事件 / 结算 ───────────────────────────


def remind_at(time_str: str, hours_before: int = 1) -> str:
    """提醒时间：预定时间提前 1 小时。解析失败则原样返回。"""
    try:
        t = datetime.fromisoformat(str(time_str).replace("Z", "+00:00"))
        return (t - timedelta(hours=hours_before)).isoformat()
    except (ValueError, AttributeError):
        return time_str


def event_payload(
    title: str, auto_settle_at: str | None, auto_settle_hours: int, now: datetime
) -> dict[str, Any]:
    """新事件节点的 payload。"""
    at = auto_settle_at or (now + timedelta(hours=auto_settle_hours)).isoformat()
    return {"title": title, "status": "active", "auto_settle_at": at}


def activation_notice(reservation: Node) -> dict[str, Any]:
    """预定到期的激活通知文案与数据。"""
    title = reservation.payload.get("title", "")
    people = reservation.payload.get("people", [])
    text = f"🔔 {title} 要开始啦！参与人：{', '.join(people) if people else '大家'}"
    return {
        "text": text,
        "data": {"op": "event_activation_notify", "title": title, "people": people, "text": text},
    }


def plan_activations(reservations: list[Node]) -> dict[str, Any]:
    """到期预定的激活计划：通知 reply 节点 + 状态推进（防止重复通知）。"""
    nodes = []
    updates = []
    for r in reservations:
        notice = activation_notice(r)
        nodes.append(
            {
                "kind": Kind.REPLY,
                "payload": {"text": notice["text"], "data": notice["data"], "status": "pending"},
                "event_id": r.event_id,
                "causes": [r.id],
            }
        )
        updates.append({"node_id": r.id, "status": "activated"})
    return {"nodes": nodes, "updates": updates}


def build_settlements(
    events: list[Node],
    expenses_lists: list[list[Node]],
    participants_lists: list[list[str]],
    debts_lists: list[list[dict[str, Any]]],
) -> dict[str, Any]:
    """批量结算计划：每个事件产出 settlement 节点 + 通知 reply + 状态推进。"""
    nodes: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []

    for event, expenses, participants, debts in zip(
        events, expenses_lists, participants_lists, debts_lists, strict=True
    ):
        title = event.payload.get("title", "")
        total = round(sum(float(e.payload.get("amount", 0)) for e in expenses), 2)
        summary = {
            "event_title": title,
            "participants": participants,
            "financial_summary": {
                "total_expense": total,
                "expense_count": len(expenses),
                "outstanding_debts": [
                    {"debtor": d["debtor"], "creditor": d["creditor"], "amount": d["remaining"]}
                    for d in debts
                ],
            },
        }
        nodes.append(
            {
                "kind": Kind.SETTLEMENT,
                "payload": summary,
                "event_id": event.id,
                "causes": [event.id] + [e.id for e in expenses],
            }
        )
        reply_text = f"📋 「{title}」已结算：共 {len(expenses)} 笔支出，合计 {total} 元。"
        nodes.append(
            {
                "kind": Kind.REPLY,
                "payload": {
                    "text": reply_text,
                    "data": {"op": "event_settled", "text": reply_text, **summary},
                    "status": "pending",
                },
                "event_id": event.id,
                "causes": [event.id],
            }
        )
        updates.append({"node_id": event.id, "status": "settled"})

    return {"nodes": nodes, "updates": updates}


# ── 回复文案 ─────────────────────────────────────


def expense_reply(user_name: str, amount: float, note: str, event: Node | None) -> dict[str, Any]:
    """记账成功的回复文案与数据。"""
    title = event.payload.get("title", "") if event else ""
    where = f"（{title}）" if title else ""
    text = f"✅ 已记账：{user_name} 支出 {amount} 元{where}。"
    return {
        "text": text,
        "data": {
            "op": "expense_recorded",
            "user_name": user_name,
            "amount": amount,
            "note": note,
            "event_title": title,
            "text": text,
        },
    }


def repay_reply(plan: dict[str, Any], debtor: str, creditor: str) -> dict[str, Any]:
    """还款结果的回复文案与数据。"""
    settled = plan.get("settled_total", 0)
    overflow = plan.get("overflow", 0)
    text = f"✅ {debtor} 已向 {creditor} 还款 {settled} 元。"
    if overflow > 0:
        text += f"多出 {overflow} 元，记为 {creditor} 欠 {debtor}。"
    return {
        "text": text,
        "data": {
            "op": "repayment_done",
            "debtor": debtor,
            "creditor": creditor,
            "settled": settled,
            "overflow": overflow,
            "text": text,
        },
    }


def reservation_reply(title: str, time: str, people: list[str]) -> dict[str, Any]:
    """预定成功的回复文案与数据。"""
    text = f"📅 已预定「{title}」，时间 {time}，参与人：{', '.join(people) if people else '待定'}。"
    return {
        "text": text,
        "data": {
            "op": "reservation_created",
            "title": title,
            "time": time,
            "people": people,
            "text": text,
        },
    }


def open_reply(event: Node | None, title: str) -> dict[str, Any]:
    """开启事件的回复文案与数据。"""
    text = f"🎉 已开启事件「{title}」。"
    return {
        "text": text,
        "data": {"op": "event_opened", "title": title, "text": text},
    }


def cancel_reply(title: str) -> dict[str, Any]:
    """取消事件的回复文案与数据。"""
    text = f"🚫 已取消事件「{title}」。"
    return {
        "text": text,
        "data": {"op": "event_cancelled", "title": title, "text": text},
    }


# ── 注册表 ───────────────────────────────────────

FUNCTIONS = {
    # 谓词
    "found": found,
    "empty": empty,
    # 支出 / 余额 / 债务
    "merge_trigger_expense": merge_trigger_expense,
    "ensure_people": ensure_people,
    "compute_balances": compute_balances,
    "plan_debts": plan_debts,
    "plan_add_participants": plan_add_participants,
    # 还款
    "plan_repayment": plan_repayment,
    # 查询答案
    "balance_answer": balance_answer,
    "debt_answer": debt_answer,
    "person_debt_answer": person_debt_answer,
    "identity": identity,
    # 预定 / 事件 / 结算
    "remind_at": remind_at,
    "event_payload": event_payload,
    "activation_notice": activation_notice,
    "plan_activations": plan_activations,
    "build_settlements": build_settlements,
    # 回复文案
    "expense_reply": expense_reply,
    "repay_reply": repay_reply,
    "reservation_reply": reservation_reply,
    "open_reply": open_reply,
    "cancel_reply": cancel_reply,
}
