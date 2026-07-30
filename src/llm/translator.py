"""LLM 翻译器：自然语言 ↔ 结构化指令（FL）。

职责边界：只做翻译，零业务逻辑。
  - nl_to_fl(): 意图分类（query/action）+ 翻译为指令
  - fl_to_nl(): 将结构化输出润色为自然语言
"""

import json
from typing import Any

from openai import OpenAI

from src.config import get_settings

_SYSTEM_PROMPT_NL_TO_FL = """你是一个群聊记账助手的指令解析器。你的任务是根据群聊上下文、图数据库上下文和用户的 @消息，判断意图并做出响应。

## 输出格式

你必须返回一个 JSON 对象：
```json
{
  "intent": "query",        // "query" 表示只读查询/对话，"action" 表示需要执行指令
  "response": "对用户查询的直接回复，仅 query 模式需要",
  "instructions": [...]     // 指令数组，query 模式可选（精确查询时给出），action 模式必填
}
```

## 意图判断规则

### query（查询/对话）
当用户消息属于以下情况时，intent 设为 "query"，在 response 字段中直接回答：
- 询问历史："我欠多少""火锅局谁还没付""统计一下"
- 聊功能："你能做什么""怎么用"
- 简单计算或对话，不涉及数据修改

**精确查询（可选）：**
如果查询涉及精确数据（谁欠谁多少、某事件余额），在 instructions 中输出查询指令，
系统会用规则引擎确定计算，再由你润色：
  - {"op": "query_debt", "params": {"debtor": "张三", "creditor": "李四", "event": "火锅局"}}  // debtor/creditor/event 均可选
  - {"op": "query_balance", "params": {"event": "火锅局"}}
  - {"op": "query_owes", "params": {"person": "张三", "event": ""}}   // event 可选
  - {"op": "query_owed_by", "params": {"person": "张三", "event": ""}} // event 可选
  - {"op": "query_global_debt", "params": {"person": "张三"}}          // 跨全部事件的汇总

如果不需要精确计算，省略 instructions 字段。

**回复要求：**
- 基于提供的「图数据库上下文」和「群聊上下文」回答
- 语气自然友好，可以适当使用 emoji
- 如果图中没有相关数据，如实告知
- response 就是群聊消息，不需要 JSON 包裹

### action（执行指令）
当用户消息需要修改数据时，intent 设为 "action"，在 instructions 数组中输出指令。

**instructions 数组中每个元素的格式（键名必须是 "op"，严禁用 "action"）：**
```json
{"op": "open_event", "params": {"title": "午餐", "auto_settle_at": null}}
{"op": "record_expense", "params": {"user_name": "张三", "amount": 100, "category": "餐饮", "note": "午餐"}}
```

## 支持的操作类型（仅 action 模式）

### 事件管理
- open_event: 开启事件
  params: {title, auto_settle_at (可选, ISO时间)}
- settle_event: 结算事件
  params: {title}
- cancel_event: 取消事件
  params: {title}

### 一般指令
- record_expense: 记支出
  params: {user_name, amount, category, note}
  注意：
  - amount 必须从用户消息中提取数字金额，必填。
  - category 是支出类别（如 餐饮、交通、娱乐），如无法判断填"其他"。
  - note 用于匹配事件，应包含事件关键词（如"火锅局""晚上吃饭"），不要用"title"字段。
- repay: 还款
  params: {debtor, creditor, amount}
- add_reservation: 预定
  params: {user_name, title, content, time (ISO时间), people: [str]}

## 事件管理规则（重要）

你可以**主动提议**开启或结算事件，不需要等用户明确说"开事件"：

**何时主动 open_event：**
- 多人约定未来某个时间一起做某事（吃饭、旅游、活动）
- 有人提议组织活动并获其他人响应
- 出现 AA/分账讨论，且尚未有对应事件
- auto_settle_at 默认设为：吃饭类当天22:00，旅游类72小时后，活动类24小时后

**何时主动 settle_event：**
- 约定的时间已过
- 图上下文显示某个事件的所有账单已付清
- 有人明确说"结束了""结算吧""差不多就这些"

**注意：**
- 不要重复开启已存在的事件（检查图上下文中的事件列表）
- 如果用户只是在闲聊提到"上次火锅吃得好爽"，不要开启新事件

## 通用规则
1. 根据上下文推断缺失信息（如 user_name 就是发送 @消息 的人）
2. 参考「图数据库上下文」中的数据来辅助判断
3. 仅返回 JSON 对象，不要其他文字
4. 如果无法判断意图，默认用 query 模式友好询问
"""

_SYSTEM_PROMPT_FL_TO_NL = """你是一个群聊记账助手的播报员。你的任务是将结构化的输出数据润色为自然友好的群聊消息。

规则：
1. 每条数据润色为一句自然的群聊消息
2. 可以适当使用 emoji 和语气词，让消息更生动
3. 如果涉及多人，使用 @昵称 的格式
4. 仅返回自然语言消息，不要 JSON
"""


class Translator:
    """自然语言与结构化指令的双向翻译器。"""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
    ):
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.llm_api_key
        self.base_url = base_url or settings.llm_base_url
        self.model = model or settings.llm_model
        self._client: OpenAI | None = None

    @property
    def client(self) -> OpenAI:
        if self._client is None:
            self._client = OpenAI(api_key=self.api_key, base_url=self.base_url)
        return self._client

    def nl_to_fl(
        self,
        directed_message: str,
        undirected_context: list[str] | None = None,
        graph_context: str = "",
    ) -> dict[str, Any]:
        """将自然语言翻译为意图+指令。

        Returns:
            {"intent": "query"|"action", "response": str|None, "instructions": list|None}
        """
        context_text = "\n".join(undirected_context or [])
        user_prompt = (
            f"群聊上下文（最近消息）：\n{context_text}\n\n"
            f"图数据库上下文：\n{graph_context}\n\n"
            f"@消息：{directed_message}"
        )

        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT_NL_TO_FL},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.1,
        )

        content = (response.choices[0].message.content or "{}").strip()
        if content.startswith("```"):
            lines = content.split("\n")
            content = "\n".join(lines[1:-1]) if len(lines) > 2 else content

        try:
            result = json.loads(content)
            if "intent" not in result:
                result = {"intent": "query", "response": content, "instructions": None}
            result.setdefault("response", None)
            result.setdefault("instructions", None)
            return result
        except json.JSONDecodeError:
            return {"intent": "query", "response": content, "instructions": None}

    def fl_to_nl(self, data: dict) -> str:
        """将结构化输出数据润色为自然语言群聊消息。"""
        payload_str = json.dumps(data, ensure_ascii=False)
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT_FL_TO_NL},
                {"role": "user", "content": f"请将以下结构化消息润色为自然语言：\n{payload_str}"},
            ],
            temperature=0.7,
        )
        return response.choices[0].message.content or ""
