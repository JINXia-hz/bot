"""LLM 指令清洗：把模型不稳定的输出修补为引擎可执行的指令。

只处理格式问题与默认值，不做业务判断。无法修补的指令返回 None。
"""

import logging
import re
from typing import Any

from src.config import get_settings

logger = logging.getLogger(__name__)

_AMOUNT_RE = re.compile(r"(\d+(?:\.\d+)?)")


def normalize_instruction(
    instr: Any,
    *,
    sender: str,
    text: str = "",
    mentions: list[str] | None = None,
) -> dict[str, Any] | None:
    """规范化一条 LLM 指令。

    - 兼容模型把 "op" 写成 "action"
    - 补齐各 op 的缺省参数（user_name、category、people、event 等）
    - record_expense 缺金额时从原文提取第一个数字兜底

    Returns:
        {"op": ..., "params": {...}}，无法规范化时返回 None
    """
    if not isinstance(instr, dict):
        return None

    if "op" not in instr and "action" in instr:
        logger.warning(f"[normalize] 指令使用了 'action' 键，自动转为 'op': {instr}")
        instr = {"op": instr["action"], "params": instr.get("params", {})}

    op = instr.get("op")
    params = instr.get("params")
    if not isinstance(op, str) or not op or not isinstance(params, dict):
        return None

    params = dict(params)
    mentions = mentions or []
    settings = get_settings()

    if op == "record_expense":
        # LLM 有时把 note 写成 title
        if "title" in params and "note" not in params:
            params["note"] = params.pop("title")
        params.setdefault("user_name", sender)
        if "amount" not in params:
            match = _AMOUNT_RE.search(text)
            if match:
                params["amount"] = float(match.group(1))
            else:
                logger.warning(f"[normalize] record_expense 缺少金额且无法从原文提取: {text}")
                return None
        params["amount"] = float(params["amount"])
        params.setdefault("category", "其他")
        params.setdefault("note", "")
        # 参与者：记账人 + 消息中 @ 的人
        params["people"] = list(
            dict.fromkeys([params["user_name"], *params.get("people", []), *mentions])
        )

    elif op == "repay":
        params.setdefault("debtor", sender)
        params.setdefault("creditor", "")
        if "amount" not in params:
            match = _AMOUNT_RE.search(text)
            if match:
                params["amount"] = float(match.group(1))
            else:
                return None
        params["amount"] = float(params["amount"])

    elif op == "add_reservation":
        params.setdefault("user_name", sender)
        params.setdefault("content", "")
        params.setdefault("people", [params["user_name"], *mentions])
        params.setdefault("auto_settle_hours", settings.auto_settle_hours)
        if not params.get("title") or not params.get("time"):
            return None

    elif op == "open_event":
        params.setdefault("user_name", sender)
        params.setdefault("auto_settle_at", "")
        params.setdefault("auto_settle_hours", settings.auto_settle_hours)
        if not params.get("title"):
            return None

    elif op in ("settle_event", "cancel_event"):
        if not params.get("title"):
            return None

    elif op in ("query_debt", "query_owes", "query_owed_by"):
        params.setdefault("event", "")
        params.setdefault("person", sender)
        params.setdefault("debtor", "")
        params.setdefault("creditor", "")

    elif op == "query_balance":
        params.setdefault("event", "")

    elif op == "query_global_debt":
        params.setdefault("person", sender)

    return {"op": op, "params": params}
