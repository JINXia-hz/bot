"""引擎求值器：实现引擎契约。

    run(instruction) -> EvalResult

输入一条指令节点（FL），按 op 匹配规则，逐步执行：
取输入（Need）→ 推导（Derive）→ 声明产出（Emit / SetStatus / Produce）。
产出是"节点规格"（NodeSpec，id 预生成），由 materialize() 统一落库并连因果边。
查询类规则不产出节点，把答案放入 ctx["result"] 经 EvalResult.data 返回。
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from src.core.node import Node
from src.core.store import Store, new_id
from src.core.time import now
from src.engine.rule import (
    Derive,
    Emit,
    Guard,
    InferenceError,
    Need,
    Produce,
    Ref,
    Rule,
    SetStatus,
)

logger = logging.getLogger(__name__)


@dataclass
class NodeSpec:
    """待落库的节点规格（id 预生成，供同批产出互相引用因果）。"""

    kind: str
    payload: dict[str, Any]
    id: str = field(default_factory=new_id)
    event_id: str = ""
    subject: str = ""
    causes: list[str] = field(default_factory=list)  # 前因节点 id


@dataclass
class StatusUpdate:
    node_id: str
    status: str


@dataclass
class EvalResult:
    """一次求值的产出。"""

    rule_name: str = ""
    nodes: list[NodeSpec] = field(default_factory=list)
    updates: list[StatusUpdate] = field(default_factory=list)
    data: Any = None  # 查询类规则的答案（ctx["result"]）


class Evaluator:
    """单一求值器。动作与查询共用一套机制。"""

    def __init__(
        self,
        store: Store,
        functions: dict[str, Callable[..., Any]],
        rules: list[Rule],
    ):
        self.store = store
        self.functions = functions
        self.rules = rules

    # ── 契约入口 ────────────────────────────────

    def run(self, instruction: Node) -> EvalResult:
        op = instruction.payload.get("op", "")
        rules = [r for r in self.rules if r.op == op]
        if not rules:
            raise InferenceError(f"没有规则处理指令 op={op!r}")

        last_err: Exception | None = None
        for rule in rules:
            try:
                return self._run_rule(rule, instruction)
            except _RuleRejected:
                continue  # Guard 未通过，尝试下一条规则
            except InferenceError as e:
                last_err = e
                logger.warning(f"[engine] 规则 {rule.name} 推理失败: {e}")
                continue
        raise InferenceError(f"op={op!r} 的所有候选规则均失败: {last_err}")

    # ── 落地 ────────────────────────────────────

    def materialize(self, result: EvalResult, instruction: Node) -> list[Node]:
        """把求值产出落库：建节点、连因果边、推进状态。返回新建节点。"""
        created: list[Node] = []
        for spec in result.nodes:
            node = self.store.add(
                Node(
                    kind=spec.kind,
                    payload=spec.payload,
                    id=spec.id,
                    event_id=spec.event_id,
                    subject=spec.subject,
                )
            )
            for cause_id in dict.fromkeys([instruction.id, *spec.causes]):
                if cause_id and cause_id != node.id:
                    self.store.link(cause_id, node.id)
            created.append(node)
        for upd in result.updates:
            self.store.set_status(upd.node_id, upd.status)
        return created

    # ── 内部 ────────────────────────────────────

    def _run_rule(self, rule: Rule, instruction: Node) -> EvalResult:
        ctx: dict[str, Any] = {
            "instruction": instruction,
            "params": instruction.payload.get("params", {}),
            "now": now(),
        }
        result = EvalResult(rule_name=rule.name)

        for step in rule.steps:
            if isinstance(step, Need):
                self._exec_need(step, ctx, rule)
            elif isinstance(step, Derive):
                ctx[step.out] = self._call_function(step.fn, step.inputs, ctx, rule)
            elif isinstance(step, Emit):
                spec = self._exec_emit(step, ctx, rule)
                result.nodes.append(spec)
                if step.out:
                    ctx[step.out] = spec
            elif isinstance(step, SetStatus):
                node = self._resolve(step.node, ctx, rule)
                node_id = node.id if isinstance(node, Node) else str(node)
                result.updates.append(StatusUpdate(node_id=node_id, status=step.status))
            elif isinstance(step, Produce):
                self._exec_produce(step, ctx, rule, result)
            elif isinstance(step, Guard):
                ok = bool(self._call_function(step.fn, step.inputs, ctx, rule))
                if step.negate:
                    ok = not ok
                if not ok:
                    raise _RuleRejected
            else:  # pragma: no cover - 防御
                raise InferenceError(f"规则 {rule.name} 含未知步骤: {step!r}")

        result.data = ctx.get("result")
        return result

    def _exec_need(self, step: Need, ctx: dict, rule: Rule) -> None:
        method = getattr(self.store, step.query, None)
        if method is None:
            raise InferenceError(f"规则 {rule.name}: Store 无查询 {step.query!r}")
        if not step.for_each:
            params = {k: self._resolve(v, ctx, rule) for k, v in step.params.items()}
            ctx[step.out] = method(**params)
            return
        items = self._resolve(Ref(step.for_each), ctx, rule)
        if not isinstance(items, list):
            raise InferenceError(f"规则 {rule.name}: for_each 目标 {step.for_each!r} 不是列表")
        collected = []
        for element in items:
            ctx[step.item] = element
            params = {k: self._resolve(v, ctx, rule) for k, v in step.params.items()}
            collected.append(method(**params))
        ctx.pop(step.item, None)
        ctx[step.out] = collected

    def _call_function(self, name: str, inputs: dict, ctx: dict, rule: Rule) -> Any:
        fn = self.functions.get(name)
        if fn is None:
            raise InferenceError(f"规则 {rule.name}: 未注册的函数 {name!r}")
        resolved = {k: self._resolve(v, ctx, rule) for k, v in inputs.items()}
        return fn(**resolved)

    def _exec_emit(self, step: Emit, ctx: dict, rule: Rule) -> NodeSpec:
        payload = self._resolve(step.payload, ctx, rule)
        event_id = self._resolve(step.event_id, ctx, rule) if step.event_id else ""
        subject = self._resolve(step.subject, ctx, rule) if step.subject else ""
        causes: list[str] = []
        for key in step.caused_by:
            dep = self._resolve(Ref(key), ctx, rule)
            nodes = dep if isinstance(dep, list) else [dep]
            for n in nodes:
                if isinstance(n, Node | NodeSpec):
                    causes.append(n.id)
                elif isinstance(n, str) and n:
                    causes.append(n)
        return NodeSpec(
            kind=step.kind,
            payload=payload,
            event_id=str(event_id or ""),
            subject=str(subject or ""),
            causes=causes,
        )

    def _exec_produce(self, step: Produce, ctx: dict, rule: Rule, result: EvalResult) -> None:
        plan = self._resolve(step.plan, ctx, rule)
        if not isinstance(plan, dict):
            raise InferenceError(f"规则 {rule.name}: Produce 计划不是 dict")
        for spec in plan.get("nodes", []):
            result.nodes.append(
                NodeSpec(
                    kind=spec["kind"],
                    payload=spec.get("payload", {}),
                    event_id=spec.get("event_id", ""),
                    subject=spec.get("subject", ""),
                    causes=list(spec.get("causes", [])),
                )
            )
        for upd in plan.get("updates", []):
            result.updates.append(StatusUpdate(node_id=upd["node_id"], status=upd["status"]))

    def _resolve(self, value: Any, ctx: dict, rule: Rule) -> Any:
        """解析步骤参数：Ref 取上下文（含点号路径），dict/list 递归，其余原样。"""
        if isinstance(value, Ref):
            current: Any = ctx
            for part in value.key.split("."):
                if isinstance(current, dict):
                    if part not in current:
                        raise InferenceError(f"规则 {rule.name}: 上下文未定义键 {value.key!r}")
                    current = current[part]
                elif isinstance(current, Node | NodeSpec):
                    if part in ("id", "kind", "event_id", "subject", "payload"):
                        current = getattr(current, part)
                    else:
                        current = current.payload.get(part)
                else:
                    raise InferenceError(
                        f"规则 {rule.name}: 无法从 {type(current).__name__} 取 {value.key!r}"
                    )
            return current
        if isinstance(value, dict):
            return {k: self._resolve(v, ctx, rule) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self._resolve(v, ctx, rule) for v in value]
        return value


class _RuleRejected(Exception):
    """Guard 未通过，放弃当前规则（内部控制流）。"""
