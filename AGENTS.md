# AGENTS.md

本文件给协作者（人 / AI agent）提供本项目的关键工作流信息。

## 项目定位

图记忆驱动的 QQ 群记账助手。核心：**数据不可变 + 因果可追溯（DATA_LINE）**。
LLM 负责自然语言理解，规则引擎做确定计算。

## 关键命令

### 运行测试（零 LLM 消耗，全 Mock）

```powershell
py -3.12 -m pytest tests/ -v
```

测试通过 Mock Translator + 内存 kuzu 数据库执行，不调用任何真实 LLM API。

### 类型检查 / Lint

当前项目未集成 mypy / ruff。如需静态检查，可手动运行：

```powershell
py -3.12 -m py_compile src/bot.py
```

后续若引入 ruff，请运行 `ruff check src/ tests/`。

### 启动 bot

```powershell
py -3.12 bot.py
```

启动后访问 `http://127.0.0.1:8080/admin`（默认端口）。

## 代码结构（阶段 0-7 重构后）

```
src/
├── graph/                  # 图数据库层
│   ├── connection.py       # 单例连接（线程安全，带锁）
│   ├── schema.py           # DDL：5 节点 + 1 关系（DATA_LINE；BELONGS_TO 已用 event_id 字段替代）
│   ├── base_repo.py        # 基类：execute / fetch_one / fetch_all / unpack_payload / transaction
│   ├── data_point_repo.py  # DataPoint CRUD + mark_debt_settled
│   ├── event_repo.py       # Event CRUD（查询已委托 QueryService）
│   ├── action_log_repo.py  # ActionLog CRUD（关系遍历已委托 QueryService）
│   ├── formal_language_repo.py
│   ├── raw_message_repo.py
│   ├── context_assembler.py # LLM 上下文格式化（查询通过 QueryService）
│   └── query_service.py    # ★ 单一查询真相源（合并旧 GraphSearcher + repos 查询）
│
├── engine/                 # 规则引擎 + 推理层
│   ├── rule_engine.py      # Rule / Clause / Fact / Var / Binding DSL
│   ├── inference.py        # 前向/后向链（ContextVar 隔离 _ops + 递归保护）
│   ├── graph_searcher.py   # 兼容入口（re-export QueryService as GraphSearcher）
│   ├── action_handler.py   # 内置动作（balance / 债务贪心 / 穿透还款 / reminder / income）
│   ├── translator.py       # LLM 翻译器（NL↔FL）
│   ├── event_manager.py    # 结算摘要生成
│   └── rules/              # 声明式规则库
│       ├── expense_rules.py    # 支出 → balance → 债务
│       ├── aa_rules.py         # 债务查询 + 穿透还款
│       ├── reservation_rules.py
│       └── settlement_rules.py # + set_reminder + record_income
│
├── pipeline/               # 流程编排层
│   ├── orchestrator.py     # 主编排器（使用 EventService / ReplyTemplates）
│   ├── event_service.py    # ★ 统一 settle/cancel（消除三处复制）
│   ├── replies.py          # ★ 集中群聊 UX 文案
│   └── scheduler.py        # APScheduler（set_sender 注入真正投递）
│
├── plugins/                # NoneBot2 插件层
│   ├── listener.py         # 群消息监听（单例 repo + 错误净化）
│   └── web_admin.py
│
└── web/                    # Web 管理后台
    ├── admin.py            # FastAPI 路由（鉴权 + settle 复用 EventService）
    └── static/index.html
```

## 重构历史（已完成阶段）

- **阶段 0**：清理死代码 + 工具函数（unpack_payload / fetch_one / fetch_all）+ 上提 _new_id + emit_op 公开接口
- **阶段 1**：QueryService 合并三处重复 Cypher；GraphSearcher 作为兼容别名
- **阶段 2**：`_ops` ContextVar 隔离（并发安全）+ 递归保护 + _prove_link/_prove_action 异常吞噬
- **阶段 3**：EventService 统一 settle（消除三处复制）+ ReplyTemplates 集中文案 + listener 去重存储
- **阶段 4**：scheduler.set_sender 注入（修复 Bug #1：定时回复/自动结算通知只 log 不发送）
- **阶段 5/6**：Web admin 鉴权（X-Admin-Token 或本地回环）+ 模块级单例 repo + 错误文案净化
- **阶段 7**：启用 repay / 实现 set_reminder / record_income；删除 split_bill / pay_bill
- **方案 B（关系精简）**：删除 6 条只写不读的审计关系（PRODUCED/CONSUMED/GENERATED/TRIGGERED/TRANSLATES_TO/MANAGES），从 8 关系精简到 2 关系（BELONGS_TO + DATA_LINE）。关联信息改由列字段承载。ActionLog 节点保留作纯字段审计。
- **BELONGS_TO 移除**：进一步删除 BELONGS_TO 边——DataPoint 不"归属"于 Event，而是自带 `event_id` 字段作为上下文标签。事件由命令/dp 开启，事件中的点是独立的。从 2 关系精简到 1 关系（仅 DATA_LINE 因果链）。

## 已知遗留

- **schema 字段未提升**：payload 仍是 JSON 字符串，部分查询需 Python 过滤（如 due_scheduled_fls、pending_reservations）。未来可把 amount/debtor/creditor/status 提升为列以让 Cypher 服务端过滤。
- **时间戳未统一 UTC**：写入用 naive local datetime，比较也用 naive（已统一在 QueryService）。未来 schema 升级时切到 tz-aware UTC。
- **AsyncOpenAI 未启用**：translator 仍用同步 OpenAI 客户端，会阻塞事件循环。多用户高频并发场景下需要改 async。

## 测试盲区

- 真实 LLM 端到端测试（需要 API key）
- 多 bot 实例并发的集成测试
- Web admin 前端（index.html）的自动化测试
