"""规则引擎：声明式规则 + 单一求值器。

公开面：
  - Rule / 步骤类型    声明规则
  - Evaluator          执行引擎契约 run(instruction) -> EvalResult
  - FUNCTIONS          纯函数注册表
  - all_rules()        全部业务规则
"""

from src.engine.evaluator import EvalResult, Evaluator, NodeSpec
from src.engine.functions import FUNCTIONS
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
from src.engine.rules import all_rules

__all__ = [
    "FUNCTIONS",
    "Derive",
    "Emit",
    "EvalResult",
    "Evaluator",
    "Guard",
    "InferenceError",
    "Need",
    "NodeSpec",
    "Produce",
    "Ref",
    "Rule",
    "SetStatus",
    "all_rules",
]
