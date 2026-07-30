"""主编排器：串联消息存储、上下文组装、LLM、引擎与落地。

数据流：
  有向消息 → 存 message 节点 → 组装上下文 → LLM 翻译
    → query  : 查询规则确定计算 → LLM 润色 → 回复
    → action : 存 instruction 节点 → 引擎求值 → 落地（节点+因果边）
               → draft 回复节点润色发送
"""

import logging
from typing import Any

from src.config import Settings, get_settings
from src.core.node import Kind, Node
from src.core.store import Store
from src.core.time import now
from src.engine import FUNCTIONS, Evaluator, InferenceError, all_rules
from src.llm import Translator
from src.pipeline.normalize import normalize_instruction

logger = logging.getLogger(__name__)


class Orchestrator:
    """流程编排器。LLM 负责理解，引擎负责计算， Store 负责记忆。"""

    def __init__(
        self,
        store: Store | None = None,
        translator: Translator | None = None,
        evaluator: Evaluator | None = None,
        settings: Settings | None = None,
    ):
        self.settings = settings or get_settings()
        self.store = store or Store()
        self.translator = translator or Translator()
        self.evaluator = evaluator or Evaluator(self.store, FUNCTIONS, all_rules())

    # ── 消息入口 ────────────────────────────────

    def record_message(
        self,
        content: str,
        sender: str,
        group_id: str,
        is_directed: bool = False,
        mentions: list[str] | None = None,
    ) -> Node:
        """存储一条群聊消息。"""
        return self.store.add(
            Node(
                kind=Kind.MESSAGE,
                subject=sender,
                payload={
                    "content": content,
                    "group_id": group_id,
                    "is_directed": is_directed,
                    "mentions": mentions or [],
                },
            )
        )

    def on_directed_message(
        self,
        content: str,
        sender: str,
        group_id: str,
        mentions: list[str] | None = None,
    ) -> str:
        """处理一条 @bot 的有向消息，返回回复文本。"""
        mentions = mentions or []
        msg = self.record_message(content, sender, group_id, is_directed=True, mentions=mentions)
        logger.info(f"[orchestrator] 有向消息 {msg.id}: {sender}: {content}")

        # 上下文：区间消息 + 发言者追溯 + 活跃事件
        graph_ctx, context_texts = self._build_context(sender, group_id)

        # LLM 翻译
        result = self.translator.nl_to_fl(content, context_texts, graph_ctx)
        intent = result.get("intent", "query")
        instructions = result.get("instructions") or []
        logger.info(f"[orchestrator] 意图: {intent}, 指令: {instructions}")

        if intent == "query":
            return self._handle_query(
                instructions, response=result.get("response"), sender=sender, text=content, msg=msg
            )
        return self._handle_actions(
            instructions, sender=sender, text=content, mentions=mentions, msg=msg
        )

    # ── query 路径 ──────────────────────────────

    def _handle_query(
        self,
        instructions: list[Any],
        *,
        response: str | None,
        sender: str,
        text: str,
        msg: Node,
    ) -> str:
        """查询：有结构化指令则规则引擎确定计算 + LLM 润色，否则直接用 LLM 回答。"""
        if instructions:
            instr = normalize_instruction(instructions[0], sender=sender, text=text)
            if instr and instr["op"].startswith("query_"):
                data = self._run_instruction(instr, msg)
                if data:
                    return self._polish({"op": "computed_answer", "sender": sender, "result": data})
                logger.info("[orchestrator] 查询无结果，回退到 LLM 直接回答")
        return response or "收到，但我不知道该怎么回复哦 😅"

    # ── action 路径 ─────────────────────────────

    def _handle_actions(
        self,
        instructions: list[Any],
        *,
        sender: str,
        text: str,
        mentions: list[str],
        msg: Node,
    ) -> str:
        """动作：逐条规范化 → 引擎执行 → 收集 draft 回复润色发送。"""
        replies: list[str] = []
        for raw in instructions:
            instr = normalize_instruction(raw, sender=sender, text=text, mentions=mentions)
            if instr is None:
                logger.warning(f"[orchestrator] 无法规范化的指令: {raw}")
                continue
            reply_nodes = self._run_instruction(instr, msg)
            for node in reply_nodes:
                replies.append(self._deliver_reply(node))
        return "\n".join(r for r in replies if r) or "指令已执行"

    # ── 引擎执行 ────────────────────────────────

    def _run_instruction(self, instr: dict, msg: Node | None) -> Any:
        """执行一条规范化指令。

        查询规则返回答案 data；动作规则返回新建节点中的 draft 回复节点。
        """
        instruction = self.store.add(Node(kind=Kind.INSTRUCTION, payload=instr))
        if msg is not None:
            self.store.link(msg.id, instruction.id)
        try:
            result = self.evaluator.run(instruction)
        except InferenceError as e:
            logger.error(f"[orchestrator] 推理失败: {e}")
            return None
        if result.data is not None:
            return result.data  # 查询类
        created = self.evaluator.materialize(result, instruction)
        return [n for n in created if n.kind == Kind.REPLY and n.payload.get("status") == "draft"]

    # ── 回复投递 ────────────────────────────────

    def _deliver_reply(self, node: Node) -> str:
        """润色 draft 回复节点并标记已发送，返回文本。"""
        text = self._polish(node.payload.get("data") or {"text": node.payload.get("text", "")})
        if not text:
            text = node.payload.get("text", "")
        self.store.set_status(node.id, "sent")
        return text

    def _polish(self, data: dict) -> str:
        """LLM 润色结构化输出；失败时回退到原文。"""
        try:
            return self.translator.fl_to_nl(data)
        except Exception as e:
            logger.warning(f"[orchestrator] LLM 润色失败，使用原文: {e}")
            return data.get("text", "")

    # ── 定时任务 ────────────────────────────────

    def process_scheduled_replies(self) -> list[str]:
        """检查到期的定时回复，润色后返回文本列表（由调度器发送到群）。"""
        due = self.store.due_replies(now())
        messages = []
        for node in due:
            text = self._polish(node.payload.get("data") or {"text": node.payload.get("text", "")})
            messages.append(text or node.payload.get("text", ""))
            self.store.set_status(node.id, "sent")
        if messages:
            logger.info(f"[orchestrator] 发送 {len(messages)} 条到期定时回复")
        return messages

    def tick(self) -> list[str]:
        """定时检查：激活到期预定 + 结算到期事件。返回待发送文本。"""
        instruction = self.store.add(
            Node(kind=Kind.INSTRUCTION, payload={"op": "tick", "params": {}})
        )
        try:
            result = self.evaluator.run(instruction)
        except InferenceError as e:
            logger.error(f"[orchestrator] tick 推理失败: {e}")
            return []
        created = self.evaluator.materialize(result, instruction)
        messages = []
        for node in created:
            if node.kind == Kind.REPLY and node.payload.get("status") == "pending":
                text = self._polish(
                    node.payload.get("data") or {"text": node.payload.get("text", "")}
                )
                messages.append(text or node.payload.get("text", ""))
                self.store.set_status(node.id, "sent")
        return messages

    def cleanup_messages(self) -> int:
        """清理过期无向消息，返回清理条数。"""
        return self.store.cleanup_old_undirected(self.settings.undirected_retention_minutes)

    # ── 上下文组装 ──────────────────────────────

    def _build_context(self, sender: str, group_id: str) -> tuple[str, list[str]]:
        """组装 LLM 上下文：(图上下文文本, 群聊消息文本列表)。"""
        s = self.settings
        interval = self.store.interval_messages(
            group_id, s.undirected_window_minutes, s.context_interval_messages
        )
        senders = {m.subject for m in interval if m.subject and m.subject != "bot"}
        senders.add(sender)
        traces = self.store.recent_by_senders(sorted(senders), s.context_per_speaker_limit)

        parts = []
        trace_lines = []
        for person, msgs in sorted(traces.items()):
            short = [m.payload.get("content", "")[:60] for m in msgs[-3:]]
            if short:
                trace_lines.append(f"- {person}: {' | '.join(short)}")
        if trace_lines:
            parts.append("[参与者最近发言]\n" + "\n".join(trace_lines))

        event_lines = []
        for e in self.store.active_events()[:10]:
            participants = "/".join(self.store.event_participants(e.id)) or "无"
            event_lines.append(f"- id:{e.id} {e.payload.get('title', '')}(参与者:{participants})")
        if event_lines:
            parts.append("[活跃事件]\n" + "\n".join(event_lines))

        graph_ctx = "\n\n".join(parts) if parts else "（无上下文）"
        context_texts = [m.payload.get("content", "") for m in interval]
        return graph_ctx, context_texts
