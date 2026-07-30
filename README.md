# bot — 有向图记忆驱动的 QQ 群记账助手

基于 **kuzu 图数据库** + **声明式规则引擎** + **LLM** 的群聊记账机器人。

核心思想一句话：**有向图 = 数据点 + 因果边**。引擎输入 N 个数据点 + 一条指令（FL），
输出 N 个数据点 + 回复，数据点之间的连线就是因果关联，边即审计链。
规则引擎做确定计算，LLM 只负责理解自然语言。

---

## 1. 数据模型

图中只有**一种节点**和**一种边**。

### 1.1 Node（唯一的数据点）

```
Node { id, kind, event_id, subject, payload(JSON), created_at }
```

- `kind` 是开放词汇：`message` / `instruction` / `reply` / `event` / `expense` /
  `balance` / `debt` / `debt_settled` / `participant` / `reservation` / `settlement`
- `event_id`、`subject` 是查询索引列；`payload` 只存不查，结构由代码层 TypedDict 约束
- 节点**不可变**；唯一例外是管理类节点（`event` / `reservation` / `reply`）的
  `payload.status` 允许原地推进
- 时间一律 UTC aware（`src/core/time.py` 是唯一时间来源）

### 1.2 CAUSED（唯一的边）

```
(cause)-[:CAUSED]->(effect)   "effect 由 cause 推导/引发"
```

一笔记账的因果链：

```
message ──→ instruction ──→ expense ──→ balance ──→ debt ──→ debt_settled
                 └──────────────→ reply
```

任何数据点都能沿因果边追溯前因后果（`store.causes(id)` / `store.effects(id)`）。

---

## 2. 引擎

### 2.1 契约

```python
run(instruction: Node) -> EvalResult   # 输入一条指令节点
materialize(result, instruction)       # 落地：建节点 + 连因果边 + 推进状态
```

- 动作指令（`record_expense` / `repay` / `add_reservation` / `open_event` /
  `settle_event` / `cancel_event` / `tick`）→ 产出节点规格，落地后连因果边
- 查询指令（`query_balance` / `query_debt` / `query_owes` / `query_owed_by` /
  `query_global_debt`）→ 不产出节点，答案经 `EvalResult.data` 返回

### 2.2 声明式规则

规则只声明"匹配什么指令、需要哪些输入、产出什么节点"：

```python
Rule(
    name="record_expense_with_event",
    op="record_expense",
    steps=(
        Need("find_event_like", {"title": Ref("params.note")}, out="event"),
        Guard("found", {"x": Ref("event")}),
        Need("event_participants", {"event_id": Ref("event.id")}, out="participants"),
        Derive("compute_balances", {...}, out="balances"),
        Emit(Kind.BALANCE, {"balances": Ref("balances")}, caused_by=("expense",)),
        Derive("plan_debts", {...}, out="debt_plan"),
        Produce(Ref("debt_plan")),   # 动态数量的产出（还款、批量结算）
    ),
)
```

步骤封闭集：`Need`（查询输入，支持 for_each）/ `Derive`（纯函数推导）/
`Emit`（产出节点）/ `SetStatus`（状态推进）/ `Produce`（动态计划）/ `Guard`（条件门）。

- 推导逻辑全部是 `src/engine/functions.py` 里的**纯函数**，可纯单测
- 上下文未定义的键立即抛 `InferenceError`，绝不静默降级
- 定时任务是普通指令：调度器周期性地把 `{"op": "tick"}` 输入引擎，
  由规则激活到期预定、结算到期事件

**新增能力 = 加规则（+ 可能一个纯函数），不动引擎。**

---

## 3. 执行流程

```
群聊消息
  ├─ 无向消息 → 存 message 节点（供上下文窗口）
  └─ @bot 有向消息 → Orchestrator.on_directed_message()
      1. 存 message 节点
      2. 组装上下文（区间消息 + 发言者追溯 + 活跃事件列表）
      3. LLM 翻译 → {intent, response?, instructions?}
      4. query  → 查询规则确定计算 → LLM 润色 → 回复
         action → 存 instruction 节点（因果边连 message）
                → 引擎求值 → 落地 → draft 回复节点润色发送

定时任务（APScheduler，间隔见配置）
  ├─ 定时回复检查：到期 reply 节点 → 润色 → 发群
  ├─ tick：激活到期预定 + 结算到期事件 → 通知发群
  └─ 清理过期无向消息
```

债务语义：还款产出 `debt_settled` 节点（因果边连向被清偿的 debt），
欠款查询 = 债务总额 − 已清偿总额，支持跨事件穿透还款与溢出反向债权。

---

## 4. 项目结构

```
src/
├── config.py             # Settings（pydantic-settings，唯一配置入口）
├── core/
│   ├── time.py           # UTC aware 时间工具
│   ├── node.py           # Node 模型、kind 词汇表、payload TypedDict
│   └── store.py          # kuzu 连接 + Node/因果边 CRUD + 全部命名查询
├── engine/
│   ├── rule.py           # Rule / Step 声明式定义（typed dataclass）
│   ├── evaluator.py      # 单一求值器 + 落地
│   ├── functions.py      # 纯函数注册表（均摊/债务/还款/结算…）
│   └── rules/            # 业务规则（expense/query/repay/reservation/settlement）
├── llm/translator.py     # NL ↔ FL 翻译器（零业务逻辑）
├── pipeline/
│   ├── orchestrator.py   # 编排：存储→上下文→LLM→引擎→落地→回复
│   ├── normalize.py      # LLM 输出清洗（可单测）
│   └── scheduler.py      # 定时任务（回复经注入回调发群）
├── plugins/              # NoneBot2 插件层（listener / web_admin 挂载壳）
└── web/                  # 管理后台（FastAPI router + 静态页面）
```

## 5. 环境配置

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `LLM_API_KEY` | LLM API Key | - |
| `LLM_BASE_URL` | API 地址 | `https://api.deepseek.com` |
| `LLM_MODEL` | 模型名 | `deepseek-chat` |
| `TARGET_GROUP_ID` | 定时消息目标群号 | - |
| `KUZU_DB_PATH` | 图数据库路径 | `data/bot.kuzu` |
| `SCHEDULED_CHECK_INTERVAL` | 定时回复检查间隔（秒） | `30` |
| `AUTO_SETTLE_CHECK_INTERVAL` | tick 间隔（秒） | `60` |
| `AUTO_SETTLE_HOURS` | 事件自动结算时间（小时） | `24` |
| `UNDIRECTED_WINDOW_MINUTES` | 无向消息窗口（分钟） | `30` |
| `UNDIRECTED_RETENTION_MINUTES` | 无向消息保留（分钟） | `60` |
| `CLEANUP_INTERVAL_MINUTES` | 清理任务间隔（分钟） | `10` |

## 6. 快速开始

```powershell
# Python 3.11+（kuzu 暂无 3.14 wheel，推荐 3.11/3.12）
py -3.11 -m venv .venv && .venv\Scripts\activate
pip install -e ".[dev]"
copy .env.example .env   # 编辑填入 LLM_API_KEY 和 TARGET_GROUP_ID
python bot.py
```

启动后访问 `http://127.0.0.1:8080/admin` 进入 Web 管理后台（无鉴权，仅本地/内网使用）。

## 7. Web 管理后台

- **仪表盘**：各 kind 节点数量、因果边数量、活跃事件数
- **事件管理**：列表 / 详情（含因果链）/ 手动结算 / 取消
- **数据点浏览器**：全部节点，按事件和 kind 筛选，单节点含因果前后件
- **消息流**：原始群聊消息，按群和有向/无向筛选

API 前缀 `/admin/api/*`：`health` / `stats` / `events` / `events/{id}` /
`events/{id}/settle` / `events/{id}/cancel` / `datapoints` / `datapoints/{id}` / `messages`。

## 8. 测试

86 个测试，三层覆盖：

| 层 | 内容 |
|---|------|
| `tests/unit/` | 纯函数、Store 查询（含还款扣减/到期过滤）、求值器机制、normalize、时间、Web API |
| `tests/integration/` | 支出→余额→债务全链路、穿透还款多场景、查询规则、tick/调度器投递、编排器全链路（Mock LLM） |

```powershell
python -m pytest tests/ -q     # 全部测试（零 LLM 调用，临时 kuzu 库隔离）
ruff check src/ tests/ bot.py  # 静态检查
ruff format                    # 格式化
```

## 9. 技术栈

- **Bot 框架**: NoneBot2 + OneBot V11
- **图数据库**: kuzu（嵌入式，零配置）
- **规则引擎**: 自研声明式步骤管线（typed dataclass + 单一求值器）
- **LLM**: DeepSeek / OpenAI 兼容 API
- **任务调度**: APScheduler
- **Web 服务**: FastAPI（挂在 NoneBot2 内置应用上）
