"""内置动作处理器。

规则引擎遇到 Clause.action("op_name", params) 时，由 InferenceEngine 调用此类的方法。

这些动作在推理过程中被"证明"：
  - 查询类动作（extract_debt_item）：将数据绑定到变量
  - 输出类动作（compute_per_person_balance）：计算数据并绑定
  - 副作用动作（create_personal_reservations）：通过 engine.emit_op 收集到 ops 队列
"""

import logging
from datetime import datetime, timedelta
from typing import Any

from src.engine.rule_engine import Var, Binding
from src.graph.base_repo import _new_id, unpack_payload

logger = logging.getLogger(__name__)


class ActionHandler:
    """处理规则引擎中的 action 子句。

    每个 handle_xxx 方法接收:
      - params: 已绑定解析的参数 dict
      - binding: 当前变量绑定
      - engine: InferenceEngine 实例（用于收集 ops）

    返回:
      - 成功时返回 (True, 新 binding | None)
      - 失败时返回 (False, None)
    """

    def __init__(self, engine):
        self.engine = engine

    def handle(self, op: str, params: dict, binding: Binding) -> tuple[bool, Binding | list[Binding] | None]:
        """分发到具体处理器。"""
        method = getattr(self, f"_h_{op}", None)
        if method is None:
            logger.warning(f"[action_handler] 未知动作: {op}")
            # 默认：通过公开接口加入 ops 队列，供上层识别执行
            self.engine.emit_op({"type": "action", "op": op, "params": params})
            return True, binding
        return method(params, binding)

    # ═══════════════════════════════════════════════
    # 计算类动作
    # ═══════════════════════════════════════════════

    def _h_compute_per_person_balance(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """为每个参与者计算：已付、应付、净额。

        params: {people, expenses, per_person, result: Var}
        产出: { "张三": {paid: 150, owe: 110, net: 40}, ... }
        """
        people = params.get("people", [])
        expenses = params.get("expenses", [])
        per_person = float(params.get("per_person", 0))
        result_var = params.get("result")

        if not isinstance(people, list):
            people = []
        if not isinstance(expenses, list):
            expenses = []

        balances = {}
        for person in people:
            # 汇总该人的所有支出
            total_paid = 0.0
            for exp in expenses:
                if not isinstance(exp, dict):
                    continue
                if exp.get("user_name", "") != person:
                    continue
                pl = unpack_payload(exp)
                total_paid += float(pl.get("amount", 0))

            net = round(total_paid - per_person, 2)
            balances[person] = {
                "paid": round(total_paid, 2),
                "owe": round(per_person, 2),
                "net": net,
            }

        if result_var is not None and isinstance(result_var, Var):
            b = binding.extend(result_var, balances)
            if b is None:
                return False, None
            return True, b

        return True, binding

    def _h_prepend_trigger_expense(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """将本次 trigger 的支出合并到已有 expense 列表前。

        前向链一次性推理时，新 expense 尚未写入数据库，需要手动合并。
        params: {expenses, trigger_dp_id, user_name, amount, category, note, result}
        """
        expenses = list(params.get("expenses", [])) if isinstance(params.get("expenses"), list) else []
        trigger_dp_id = params.get("trigger_dp_id", "")
        user_name = params.get("user_name", "")
        amount = params.get("amount", 0)
        category = params.get("category", "")
        note = params.get("note", "")
        result_var = params.get("result")

        new_expense = {
            "id": trigger_dp_id,
            "dp_type": "expense",
            "user_name": user_name,
            "payload": {"amount": amount, "category": category, "note": note},
        }
        merged = [new_expense] + expenses

        if result_var is not None and isinstance(result_var, Var):
            b = binding.extend(result_var, merged)
            if b is None:
                return False, None
            return True, b
        return True, binding

    def _h_add_user_to_people(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """确保触发支出的用户被计入参与者列表。"""
        people = list(params.get("people", [])) if isinstance(params.get("people"), list) else []
        user_name = params.get("user_name", "")
        result_var = params.get("result")

        if user_name and user_name not in people:
            people = people + [user_name]

        if result_var is not None and isinstance(result_var, Var):
            b = binding.extend(result_var, people)
            if b is None:
                return False, None
            return True, b
        return True, binding

    def _h_decompose_debts(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """将 balance 拆解为债务 dp。

        params: {event_id, balance: {dp dict} or balance payload dict}
        对每对净额为正/负的人创建 debt dp。

        采用"大债优先匹配"贪心：creditors 与 debtors 都按金额降序排列，
        然后用单一游标走完 creditors 列表，使生成的 transaction 数量最少。
        """
        event_id = params.get("event_id", "")
        balance = params.get("balance", {})

        # 支持完整 dp dict 或 payload dict
        if isinstance(balance, dict) and ("payload" in balance or "dp_type" in balance):
            pl = unpack_payload(balance)
        elif isinstance(balance, dict):
            pl = balance
        else:
            pl = {}

        # 分类：正净额（多付的债权人）vs 负净额（欠债人）
        creditors = []  # (person, amount > 0)
        debtors = []    # (person, amount > 0)
        for person, data in pl.items():
            if not isinstance(data, dict):
                continue
            net = data.get("net", 0)
            if net > 0:
                creditors.append((person, float(net)))
            elif net < 0:
                debtors.append((person, float(-net)))

        # 按金额降序排列，减少 transaction 数
        creditors.sort(key=lambda x: -x[1])
        debtors.sort(key=lambda x: -x[1])

        dc_idx = 0
        dropped = 0.0
        for debtor, debt_amount in debtors:
            remaining = debt_amount
            while remaining > 0.01 and dc_idx < len(creditors):
                creditor, credit_amount = creditors[dc_idx]
                if credit_amount < 0.01:
                    dc_idx += 1
                    continue
                assign = min(remaining, credit_amount)
                self.engine.emit_op({
                    "type": "create_dp",
                    "dp_type": "debt",
                    "dp_id": _new_id(),
                    "user_name": debtor,
                    "payload": {
                        "debtor": debtor,
                        "creditor": creditor,
                        "amount": round(assign, 2),
                    },
                    "event_id": event_id,
                })
                # BELONGS_TO 由 Orchestrator 在落地 create_dp 时统一建立
                remaining -= assign
                creditors[dc_idx] = (creditor, round(credit_amount - assign, 2))
                if creditors[dc_idx][1] < 0.01:
                    dc_idx += 1
            if remaining > 0.01:
                # 不应发生（净额求和为 0）—— 记录以便排查
                dropped += remaining
                logger.warning(
                    f"[action_handler] decompose_debts: {debtor} 残留 {remaining:.2f} 未分配（可能由浮点累计误差引起）"
                )

        if dropped > 0.01:
            logger.warning(f"[action_handler] decompose_debts: 总未分配 {dropped:.2f}")

        return True, binding

    def _h_extract_debt_item(self, params: dict, binding: Binding) -> tuple[bool, list[Binding]]:
        """从债务列表中提取所有匹配的项并绑定变量。

        params: {debts: [dp dict], debtor: Var/str, creditor: Var/str, amount: Var}
        这是后向链的回溯点：每个 match 产生一个 binding。
        """
        debts = params.get("debts", [])
        target_debtor = params.get("debtor")
        target_creditor = params.get("creditor")
        amount_var = params.get("amount")

        if not isinstance(debts, list):
            return False, []

        bindings: list[Binding] = []
        for debt_dp in debts:
            if not isinstance(debt_dp, dict):
                continue
            pl = unpack_payload(debt_dp)

            d_debtor = pl.get("debtor", "")
            d_creditor = pl.get("creditor", "")
            d_amount = pl.get("amount", 0)

            b = binding.copy()

            if isinstance(target_debtor, Var):
                ext = b.extend(target_debtor, d_debtor)
                if ext is None:
                    continue
                b = ext
            elif target_debtor != d_debtor:
                continue

            if isinstance(target_creditor, Var):
                ext = b.extend(target_creditor, d_creditor)
                if ext is None:
                    continue
                b = ext
            elif target_creditor is not None and target_creditor != d_creditor:
                continue

            if isinstance(amount_var, Var):
                ext = b.extend(amount_var, d_amount)
                if ext is None:
                    continue
                b = ext

            bindings.append(b)

        return (len(bindings) > 0), bindings

    # ═══════════════════════════════════════════════
    # 预定类动作
    # ═══════════════════════════════════════════════

    def _h_create_personal_reservations(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """为每个参与者创建个人预定 dp。

        params: {people, title, time, event_id?}
        """
        people = params.get("people", [])
        title = params.get("title", "")
        time_str = params.get("time", "")
        event_id = params.get("event_id")

        if not isinstance(people, list):
            people = []

        for person in people:
            if not isinstance(person, str):
                continue
            self.engine.emit_op({
                "type": "create_dp",
                "dp_type": "personal_reservation",
                "dp_id": _new_id(),
                "user_name": person,
                "payload": {
                    "title": title,
                    "time": time_str,
                    "status": "pending",
                },
                "event_id": event_id,
            })

        return True, binding

    def _h_schedule_reminder(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """产出定时提醒 FL。

        params: {title, time, people, event_id?}
        """
        title = params.get("title", "")
        time_str = params.get("time", "")
        people = params.get("people", [])

        # 提前1小时的提醒
        try:
            event_time = datetime.fromisoformat(str(time_str).replace("Z", "+00:00"))
            remind_time = (event_time - timedelta(hours=1)).isoformat()
        except (ValueError, AttributeError, TypeError):
            remind_time = time_str

        self.engine.emit_op({
            "type": "create_fl",
            "payload": {
                "op": "reservation_reminder",
                "params": {
                    "title": title,
                    "people": people,
                    "time": time_str,
                },
                "schedule_at": remind_time,
            },
            "reply_type": "scheduled",
            "schedule_at": remind_time,
        })

        return True, binding

    def _h_activate_reservation_event(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """激活预定对应的事件，产出发送通知的 FL。

        params: {reservation: {dict}}
        """
        reservation = params.get("reservation", {})
        pl = unpack_payload(reservation) if isinstance(reservation, dict) else {}

        title = pl.get("title", "")
        people = pl.get("people", [])

        self.engine.emit_op({
            "type": "create_fl",
            "payload": {
                "op": "event_activation_notify",
                "params": {
                    "title": title,
                    "people": people,
                    # 文案集中由 ReplyTemplates / translator 处理；此处仅留结构化字段
                    "message_kind": "event_about_to_start",
                },
            },
            "reply_type": "immediate",
            "schedule_at": None,
        })

        return True, binding

    def _h_notify_event_start(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """发送事件开始通知。"""
        title = params.get("title", "")
        people = params.get("people", [])

        self.engine.emit_op({
            "type": "create_fl",
            "payload": {
                "op": "event_start_notify",
                "params": {
                    "title": title,
                    "people": people,
                    "message_kind": "event_started",
                },
            },
            "reply_type": "immediate",
            "schedule_at": None,
        })

        return True, binding

    # ═══════════════════════════════════════════════
    # 参与者自动补入
    # ═══════════════════════════════════════════════

    def _h_ensure_participants_in_event(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """批量确保多个用户作为参与者加入事件。

        params: {people, event_id, title}
        """
        people = params.get("people", [])
        event_id = params.get("event_id", "")
        event_title = params.get("title", "")

        if not isinstance(people, list):
            people = []

        for person in people:
            if not isinstance(person, str) or not person:
                continue
            self.engine.emit_op({
                "type": "create_dp",
                "dp_type": "participant_entry",
                "dp_id": _new_id(),
                "user_name": person,
                "payload": {"event_title": event_title, "role": "participant"},
                "event_id": event_id,
            })

        return True, binding

    def _h_ensure_user_in_event(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """幂等地确保用户作为 participant_entry 加入事件。

        params: {user_name, event_id, event_title}

        通过 QueryService.user_in_event 检查存在性，已存在则不重复创建。
        """
        user_name = params.get("user_name", "")
        event_id = params.get("event_id", "")
        event_title = params.get("event_title", "")

        if not user_name or not event_id:
            return True, binding

        # 幂等检查：通过 graph searcher 查询是否已存在
        try:
            existing = self.engine.searcher.execute("user_in_event", {
                "user_name": user_name,
                "event_id": event_id,
            })
            if existing:
                return True, binding
        except Exception as e:
            logger.warning(f"[action_handler] ensure_user_in_event 检查失败: {e}")

        self.engine.emit_op({
            "type": "create_dp",
            "dp_type": "participant_entry",
            "dp_id": _new_id(),
            "user_name": user_name,
            "payload": {"event_title": event_title, "role": "participant"},
            "event_id": event_id,
        })
        return True, binding

    # ═══════════════════════════════════════════════
    # 穿透还款（跨事件，溢出填补）
    # ═══════════════════════════════════════════════

    def _h_repay_with_overflow(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """穿透还款：按金额升序逐一清偿，溢出部分填补下一笔。

        params: {debts: [{event_id, event_title, amount, dp_id}], total_amount, debtor, creditor}

        重要：对完全清偿的原 debt dp，会额外产出一条 ``mark_debt_settled`` op，
        由 Orchestrator 落地时把原 dp 的 status 字段更新为 ``settled``，
        避免下次 global_debts_between 再次返回它（修复幽灵债务）。
        """
        debts = params.get("debts", [])
        total_amount = float(params.get("total_amount", 0))
        debtor = params.get("debtor", "")
        creditor = params.get("creditor", "")

        if not isinstance(debts, list) or not debts:
            return True, binding

        # 防御性再排序：确保升序（小债先还）
        debts = sorted(debts, key=lambda x: x.get("amount", 0))
        remaining = total_amount

        for debt in debts:
            if remaining <= 0.01:
                break
            debt_amount = float(debt.get("amount", 0))
            event_id = debt.get("event_id", "")
            dp_id = debt.get("dp_id", "")

            if remaining >= debt_amount:
                # 完全清偿这笔债
                settlement_dp_id = _new_id()
                self.engine.emit_op({
                    "type": "create_dp",
                    "dp_type": "debt_settled",
                    "dp_id": settlement_dp_id,
                    "user_name": debtor,
                    "payload": {
                        "debtor": debtor,
                        "creditor": creditor,
                        "amount": debt_amount,
                        "status": "fully_paid",
                    },
                    "event_id": event_id,
                })
                # 标记原 debt dp 已结算，避免重复返回
                if dp_id:
                    self.engine.emit_op({
                        "type": "mark_debt_settled",
                        "dp_id": dp_id,
                    })
                self.engine.emit_op({
                    "type": "link",
                    "rel_type": "DATA_LINE",
                    "from_id": dp_id,
                    "to_id": settlement_dp_id,
                    "props": None,
                })
                remaining -= debt_amount
            else:
                # 部分清偿：创建 residual debt dp
                residual_dp_id = _new_id()
                self.engine.emit_op({
                    "type": "create_dp",
                    "dp_type": "debt",
                    "dp_id": residual_dp_id,
                    "user_name": debtor,
                    "payload": {
                        "debtor": debtor,
                        "creditor": creditor,
                        "amount": round(debt_amount - remaining, 2),
                        "status": "partial",
                    },
                    "event_id": event_id,
                })
                # 标记原 debt dp 已结算（被 residual 替代）
                if dp_id:
                    self.engine.emit_op({
                        "type": "mark_debt_settled",
                        "dp_id": dp_id,
                    })
                self.engine.emit_op({
                    "type": "link",
                    "rel_type": "DATA_LINE",
                    "from_id": dp_id,
                    "to_id": residual_dp_id,
                    "props": None,
                })
                remaining = 0

        # 如果还有剩余，创建 credit dp（对方反过来欠）
        if remaining > 0.01:
            credit_dp_id = _new_id()
            # 注意：溢出产生的反向 debt 必须挂在某事件下，否则不会被
            # global_debts_between 检索到。挂在最大那笔的原事件下。
            fallback_event_id = next(
                (d.get("event_id", "") for d in debts if d.get("event_id")),
                "",
            )
            self.engine.emit_op({
                "type": "create_dp",
                "dp_type": "debt",
                "dp_id": credit_dp_id,
                "user_name": creditor,
                "payload": {
                    "debtor": creditor,
                    "creditor": debtor,
                    "amount": round(remaining, 2),
                    "status": "overpaid",
                },
                "event_id": fallback_event_id,
            })

        return True, binding

    # ═══════════════════════════════════════════════
    # 事件管理动作
    # ═══════════════════════════════════════════════

    def _h_open_event(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """创建新事件。

        params: {title, created_by, auto_settle_at?, result?}
        预生成 event_id 并绑定到 result Var，以便后续子句引用。
        """
        event_id = params.get("event_id") or _new_id()
        self.engine.emit_op({
            "type": "create_event",
            "event_id": event_id,
            "title": params.get("title", "未命名事件"),
            "created_by": params.get("created_by", "system"),
            "trigger_type": params.get("trigger_type", "manual"),
            "auto_settle_at": params.get("auto_settle_at"),
        })

        result_var = params.get("result")
        if isinstance(result_var, Var):
            b = binding.extend(result_var, event_id)
            if b is None:
                return False, None
            return True, b

        return True, binding

    def _h_settle_event(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """结算事件。

        params: {event_id, title?}
        """
        self.engine.emit_op({
            "type": "settle_event",
            "event_id": params.get("event_id", ""),
            "title": params.get("title", ""),
        })
        return True, binding

    def _h_cancel_event(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """取消事件。"""
        self.engine.emit_op({
            "type": "cancel_event",
            "event_id": params.get("event_id", ""),
        })
        return True, binding

    # ═══════════════════════════════════════════════
    # 提醒（set_reminder）
    # ═══════════════════════════════════════════════

    def _h_create_reminder(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """创建一条 reminder dp + 调度到点的提醒 FL。

        params: {user_name, content, remind_at, result?}

        与 reservation 的区别：reminder 是单人单时点的轻量提醒，
        不创建事件、不涉及多人。remind_at 到期时由 scheduler 投递。
        """
        user_name = params.get("user_name", "")
        content = params.get("content", "")
        remind_at = params.get("remind_at", "")
        result_var = params.get("result")

        # 1. 创建 reminder dp（审计记录）
        reminder_dp_id = _new_id()
        self.engine.emit_op({
            "type": "create_dp",
            "dp_type": "reminder",
            "dp_id": reminder_dp_id,
            "user_name": user_name,
            "payload": {
                "content": content,
                "remind_at": remind_at,
                "user_name": user_name,
                "status": "pending",
            },
            # reminder 不强制关联事件
            "event_id": params.get("event_id"),
        })

        # 2. 调度到点的提醒 FL（immediate 在 remind_at 触发）
        self.engine.emit_op({
            "type": "create_fl",
            "payload": {
                "op": "reminder_notify",
                "params": {
                    "user_name": user_name,
                    "content": content,
                    "remind_at": remind_at,
                    "message_kind": "reminder_due",
                },
                "schedule_at": remind_at,
            },
            "reply_type": "scheduled",
            "schedule_at": remind_at,
        })

        if isinstance(result_var, Var):
            b = binding.extend(result_var, reminder_dp_id)
            if b is None:
                return False, None
            return True, b
        return True, binding

    # ═══════════════════════════════════════════════
    # 收入（record_income）
    # ═══════════════════════════════════════════════

    def _h_record_income(self, params: dict, binding: Binding) -> tuple[bool, Binding | None]:
        """记录一笔收入（与 expense 对称，但 dp_type='income'）。

        params: {user_name, amount, note, category?}

        当前实现：仅创建 income dp 作为审计记录，不强制触发 balance 重算
        （未来若要让 income 参与 AA 分摊，可在此链入 compute_event_balance）。
        """
        user_name = params.get("user_name", "")
        amount = params.get("amount", 0)
        note = params.get("note", "")
        category = params.get("category", "其他")
        result_var = params.get("result")

        income_dp_id = _new_id()
        self.engine.emit_op({
            "type": "create_dp",
            "dp_type": "income",
            "dp_id": income_dp_id,
            "user_name": user_name,
            "payload": {
                "amount": amount,
                "category": category,
                "note": note,
            },
            "event_id": params.get("event_id"),
        })

        if isinstance(result_var, Var):
            b = binding.extend(result_var, income_dp_id)
            if b is None:
                return False, None
            return True, b
        return True, binding
