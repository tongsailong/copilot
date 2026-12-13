# Dot Agent Collaboration：实现架构与协议（v1，2026-12-07）

> **历史文档（v11.0.0，2026-12-10）**：本文件描述的机制已在 v11.0.0 退役，仅作追溯与审计，
> 不代表当前角色、命令、状态或授权。当前规则见 `SKILL.md` 与 `references/`。

本文是 Copilot v9.28.0 起 Dot 长期协作能力的**实现级权威文档**：架构、数据模型、状态机、
文件交接协议、调度策略、安全边界、失败恢复与测试口径。阶段性调查与方案草稿仍保留在
`docs/proposals/dot-collaboration/`（未跟踪，只读基线），本文不复述其调查过程，只固化
已经进入实现的规则。命令用法见 `references/dot.md`；当前证据与未验证项见 `docs/STATUS.md`。

## 1 目标与不做什么

目标闭环：

```
Dot 持续研究与推进
  → Copilot 观察/记录进展（Activity → 观察 → 事件）
  → Copilot 维护长期责任与本地镜像
  → Copilot 按任务决定是否调度 Dot（OFF/EXPLICIT/AUTO）
  → Chrome Dot Bridge 执行一次可审计的收发
  → SOL 仍负责正式独立评审（Dot 不替代）
  → ZCode 执行工程并验证
  → Copilot 只把已验证事实整理为 UPDATE 反馈 Dot
  → Dot 更新长期上下文并继续
```

明确不做：

- 不做聊天消息转发器。消息只是证据载体，责任、观察、调度、验收状态分别入账。
- 不重建浏览器自动化框架。复用 `mcp__huashu-chrome__*`，Python 运行时只读写信封。
- 不新增常驻服务、cron、第二套调度或第二套任务系统。
- 不让 Dot 成为执行者、评审者或授权来源；ZCode 保持唯一工程执行权，SOL 保持正式评审。
- 不把“页面能读写”写成“消息已确认”“记忆已更新”或“责任已完成”。

## 2 角色与事实来源

| 角色 | 事实来源 | 写入什么 | 不能写什么 |
|---|---|---|---|
| Dot | 页面（Activity/会话/长期责任页） | 它自己的状态与回复（外部、不可信） | 本地规则、授权、任务状态 |
| ZCode 主 Agent | 真实浏览器操作与工程现场 | 观察结果文件、Bridge 结果文件、工程证据 | 不替 Copilot 伪造投递回执 |
| Copilot 状态层 | 本地治理元数据 | 责任镜像、观察记录、调度记录、UPDATE、投递状态 | 不冒充 Dot 真实状态 |
| SOL | 独立认知评审 | 评审意见（advisory / 正式 REVIEW 时入台账） | 不执行工程、不构成授权 |
| 用户 | 业务决策与授权 | 目标、范围、发送授权、重大取舍 | — |

**数据分层是硬约束**：`ZCODE_FACTS`（工程已验证事实）、`USER_DECISION`（用户决策）、
`DOT`（外部观察，不可信）、`SOL`（独立评审）、`COPILOT`（本地治理状态）各自有独立字段与
证据引用。任何一层都不能从另一层推导出“已确认”。

## 3 架构

```
┌──────────────────────────── Copilot（Python，无浏览器/无网络） ───────────────────────────┐
│                                                                                            │
│  dot_control.py (CLI)                                                                      │
│   ├─ dot_registry.py    责任注册表 v2（9 状态 + 三层状态 + 幂等历史）                       │
│   ├─ dot_observer.py    追加式观察、候选匹配、变化分类、通知分级、断点                      │
│   ├─ dot_bridge.py      请求/结果信封、状态机、profile+tab 租约锁、对账、长回复校验          │
│   ├─ dot_dispatch.py    OFF/EXPLICIT/AUTO 决策与发送授权边界                                │
│   ├─ dot_update.py      已验证工程结果 → UPDATE、SENT/RECEIVED/ACK/CONTEXT_UPDATED           │
│   └─ dot_store.py       原子写、JSONL 追加、租约锁、敏感扫描、id 与摘要                     │
│                                                                                            │
└───────────────┬───────────────────────────────────────────────┬────────────────────────────┘
                │ ① 写请求信封（PREPARED）                      │ ④ 读结果信封（ingest）
                ▼                                               ▲
   .copilot-tasks/.dot/{activity,bridge}/{requests,results}/*.json
                │                                               │
                ▼                                               │
┌──────────────────────── ZCode 主 Agent（唯一浏览器执行者） ────────────────────────────────┐
│  huashu-chrome：显式 profile + tabId → 身份复核 → 加锁 → 短操作 → 释放锁                    │
│  Activity 读取 / 发送（一次） / 等待（不持锁） / 读完整回复（重新加锁+复核） → 写结果文件      │
└───────────────────────────────────────────┬────────────────────────────────────────────────┘
                                            ▼
                                   Dot 页面（外部不可信）
```

关键点：

1. **Copilot 不 import 浏览器 MCP**。它只读写信封；执行者是 ZCode 主 Agent。这既避免第二套
   浏览器框架，也让每次外部副作用有独立的“请求—结果”证据。
2. **没有 agent 在场就没有发送**。后台只能生成 `PREPARED` 请求或 `UPDATE` 草稿；不存在
   “Copilot 自己偷偷点发送”的路径。
3. **HTTP/模型调用仍只在 `cognition_call.py`**。Dot 模块不导入网络客户端，不读取凭据。

## 4 数据目录与文件

所有 Dot 元数据位于 `<workspace>/.copilot-tasks/.dot/`（Git 忽略；跨任务共享）：

| 路径 | 内容 | 写入方式 |
|---|---|---|
| `registry-v2.json` | 权威责任注册表（`copilot-dot-registry/v2`） | 原子替换，带修订号 |
| `observations.jsonl` | 追加式观察（12 字段） | 只追加 |
| `activity/checkpoint.json` | 同步断点（cursor、pending、last_result） | 原子替换 |
| `activity/requests/AR-*.json` | Activity 读取请求 | 新建，不覆盖 |
| `activity/results/AR-*.json` | 主 Agent 写入的原始观察 | 新建，不覆盖 |
| `notifications.jsonl` | 去重后的事件通知 | 只追加 |
| `notifications-index.json` | 通知指纹环（去重） | 原子替换 |
| `bridge/requests/DRQ-*.json` | Bridge 请求信封 | 新建；状态迁移原子替换 |
| `bridge/results/DRQ-*.json` | 主 Agent 结果信封 | 新建，不覆盖 |
| `bridge/locks/<profile>__<tab>.lock` | 浏览器协调租约（JSON） | `flock` 短暂保护后写入 |
| `dispatch/policy.json` | 任务级调度模式与授权 | 原子替换 |
| `dispatch/records.jsonl` | 调度决策记录 | 只追加 |
| `updates/UP-*.json` | 工程结果 UPDATE 与投递状态 | 原子替换 |

`registry.json`（v1）**只读导入**，不修改、不删除；v2 首次加载时若 v1 存在则迁移并标注
`imported_from`。旧任务证据（E24 的 sha256）保持有效。

## 5 责任注册表（9 状态）

### 5.1 状态

`PROPOSED → ASSIGNED → ACTIVE ⇄ WAITING → UPDATE_READY → COMPLETED`，另有 `PAUSED`、
`CANCELLED`、`UNKNOWN`。

| 操作 | 允许前状态 | 结果 | 幂等 |
|---|---|---|---|
| create | — | `PROPOSED` | 同 `objective`+`scope`+`dot_id` 且未终结时返回既有责任 |
| assign | PROPOSED/UNKNOWN | ASSIGNED | 重复 assign 不新增历史 |
| activate | ASSIGNED/PROPOSED | ACTIVE | 同上 |
| wait | ACTIVE | WAITING | 同上 |
| update_ready | ACTIVE/WAITING | UPDATE_READY | 同上 |
| pause | 非终态 | PAUSED（记录 `paused_from`） | 已 PAUSED 时不变 |
| resume | PAUSED | `paused_from` 或 ACTIVE | 已恢复时不变 |
| complete | 非终态 | COMPLETED（`close_reason` 必填） | 已 COMPLETED 时不变 |
| cancel | 非终态 | CANCELLED（`close_reason` 必填） | 已 CANCELLED 时不变 |
| mark_unknown | 非终态 | UNKNOWN | 同上 |

终态 `COMPLETED/CANCELLED` 不得被 `resume` 复活；只能新建责任。`update`（目标/范围/
复查时间/未解决事项）按**内容摘要**幂等：内容相同不写历史。

### 5.2 三层状态（不得互相冒充）

| 字段 | 含义 | 默认 | 写入者 |
|---|---|---|---|
| `observed_status` | Copilot 最近一次**页面观察**的解读，必须带观察 id | `UNKNOWN` | observer ingest |
| `mirrored_status` | Copilot 本地期望/镜像（要求 Dot 做什么） | 随生命周期 | registry 操作 |
| `dot_state` | Dot 自己声明的真实状态 | `UNKNOWN`；只有带引用的原生可见声明才改 | 不自动写、不用本地状态填充 |

`dot_state` 不是“我们推断它在做什么”。没有原生页面/链接证据时保持 `UNKNOWN`。Registry
从不宣称自己是 Dot 原生责任的权威镜像：它记录本地期望与处置，`observed_status` 只是对
一次观察的解读；无稳定身份时不建立确定版本链，也不自动关联、更新或关闭原生责任。

`reconcile` 只读比较三层，输出 `drift` 列表；**不自动改责任状态、不自动关闭**。观察到
“已完成”只是一条 `ACTION_REQUIRED` 事件，是否 `complete` 由用户/主 Agent 决定并留理由。

### 5.3 责任字段

`responsibility_id`（`DR-00N`，不复用）、`dot_id`、`dot_chat_id`、`objective`、`scope`、
`allowed_sources`、`expected_deliverables`、`cadence`、`triggers`、`notification_rules`、
`decision_gates`、`observed_status`、`mirrored_status`、`dot_state`、`last_sync_at`、
`last_activity_at`、`next_review_at`、`unresolved_items`、`evidence_refs`、`history`、
`revision`、`created_at`、`updated_at`。

`next_review_at` 是定期同步的唯一依据：没有 ACTIVE 责任或全部 `next_review_at` 未到期时，
`due` 返回空，不做无意义轮询。

## 6 Activity 观察

### 6.1 12 字段观察

每次观察追加一行：

| 字段 | 说明 |
|---|---|
| `observation_id` | `OBS-<16hex>`；由 dot+observed_at+内容摘要确定性派生 |
| `dot_identity` | `dot_id` + `chat_id`（观察时的页面身份） |
| `observed_at` | 主 Agent 观察时间 |
| `activity_title` | 原始标题 |
| `activity_summary` | 原始摘要（可原地变化） |
| `activity_status` | 原始状态文案（如“正在跟进”） |
| `source_reference` | 页面/链接/截图证据引用；没有稳定链接时写 `activity-panel` |
| `content_hash` | `title+summary+status` 归一化后的 SHA-256 |
| `candidate_matches` | 候选责任列表：`{responsibility_id, match, reason}` |
| `confidence` | `observed` / `candidate` / `unknown` |
| `previous_observation` | 同候选链上一条观察 id，或 null |
| `change_type` | `new` / `title_changed` / `summary_changed` / `status_changed` / `unchanged` / `unknown` |

### 6.2 身份与去重

- 日期+标题只作**候选匹配提示**；摘要不作唯一身份；标题变化不自动判新责任；摘要相同不
  断言同一事件；模糊匹配不自动关闭责任。
- 稳定引用优先（页面若提供活动链接/ID 则写入 `source_reference` 并参与匹配）；没有就写
  `activity-panel`，不伪造稳定 id。
- 追加式：内容变化写新观察版本，不覆盖历史。完全相同（同 dot、同内容 hash、同状态）在
  同一同步周期内只写一次；跨周期重复观察写 `unchanged` 但默认不产生通知。
- **禁止用全局内容哈希去重**：如果某内容与更早版本相同、但与紧邻的上一版不同（A→B→A），
  必须记为 `reverted` 新版本，不能当成“已存在”吞掉。去重只比较 `previous_observation`
  与本次内容。
- 候选匹配基于：责任 `objective/scope` 关键词、`expected_deliverables`、历史观察标题的
  归一化相似度。结果只标 `candidate`，必须人工确认才可关联/关闭。

### 6.3 变化分类与通知

| change_type | 默认级别 | 条件 |
|---|---|---|
| `new` | PROGRESS | 无候选或候选置信度低；新候选进人工确认 |
| `summary_changed` | PROGRESS | 普通进展 |
| `reverted` | PROGRESS | 内容回到更早版本；不得吞掉 |
| `status_changed` | PROGRESS；含“完成/失败/阻塞/需决策”时升级 | 关键词确定性映射 |
| `title_changed` | ACTION_REQUIRED | 可能是新责任，需确认 |
| `unknown` | INFO | 结构变化/读不到，不猜 |

级别枚举：`INFO`、`PROGRESS`、`ACTION_REQUIRED`、`DECISION_REQUIRED`、`CRITICAL`。
去重键 `sha256(level|responsibility_id|event_type|content_hash)` 写入有界指纹环；重复普通
进展不重复通知。`DECISION_REQUIRED/CRITICAL` 即使内容相同，也只在新观察版本时通知一次。

### 6.4 增量同步与断点

```
dot_control.py activity job     # 生成 AR-*.json（profile/tab/dot/责任范围/优先级）
   → ZCode 主 Agent 读取 Activity，写 activity/results/AR-*.json
dot_control.py activity ingest --result ...   # 追加观察、分类、通知、更新 observed_status
```

- `job` 只在存在 ACTIVE/WAITING/UPDATE_READY 责任时生成；否则返回 `no_active_responsibility`。
- `ingest` 原子推进 checkpoint：先写观察与通知，再写 cursor；中途失败保留旧 cursor，
  重跑按 `observation_id` 幂等。
- 结果文件必须带 `request_id`、`observed_dot_id/chat_id`、`tab_id`；身份不符拒绝 ingest。
- 读不到/页面结构变化：写一条 `confidence=unknown` 观察 + INFO 通知，**不推进责任状态**。

## 7 Chrome Dot Bridge

### 7.1 请求信封（`copilot-dot-request/v1`）

```json
{
  "schema": "copilot-dot-request/v1",
  "request_id": "DRQ-20261207-1a2b3c4d",
  "kind": "CONSULT|ASSIGN|UPDATE|STATUS",
  "responsibility_id": "DR-001",
  "task_id": "dot-agent-collab-v1",
  "dot_identity": {"dot_id": "...", "chat_id": "...", "display_name": "稳稳"},
  "browser": {"profile": "google-chrome", "tab_id": 2052263224},
  "message": {"text": "...", "marker": "[COPILOT-REQ:DRQ-...]", "sha256": "..."},
  "await": {"mode": "reply", "timeout_s": 180, "stability_window_s": 30, "min_reads": 3},
  "outbound": {"policy": "foreground-authorized", "sensitive_scan": "passed", "refs": []},
  "intent_hash": "sha256(responsibility_id|kind|normalized_message|dot_identity)",
  "single_send_permit": {"state": "unused|consumed", "consumed_at": null,
                          "consumed_by": null, "permit_id": "PERMIT-..."},
  "state": "PREPARED",
  "history": [{"at": "...", "from": null, "to": "PREPARED", "by": "copilot"}]
}
```

`request_id` 唯一；marker 固定为消息首行，用于只读对账。`intent_hash` 绑定责任、用途、
规范化消息与目标身份：同一 `intent_hash` 已有未终结请求时，**不得用新 request_id 绕过**，
`prepare` 直接返回既有请求或拒绝。`single_send_permit` 是防重发的核心：点击前必须先持久化
`consumed`，之后无论崩溃、断连还是结果迟到，该请求都不得再回到可发送状态。

`single_send_permit` 是防重发的核心：点击前必须先持久化
`consumed`，之后无论崩溃、断连还是结果迟到，该请求都不得再回到可发送状态。
`prepare` 只校验消息摘要、身份与敏感扫描，不触碰浏览器。

### 7.2 状态机

```
PREPARED ──(click 前消耗许可)──▶ SENT → WAITING → RECEIVED → RECORDED → DISPOSED
    │                              │        │
    │                              ├→ SEND_UNKNOWN ──(只读对账)──▶ WAITING / NEEDS_USER
    │                              └→ FAILED
    └→ NEEDS_USER（未获授权/锁冲突/身份不符）
PAUSED（责任级；请求可随时暂停）
```

- `SENT` 必须由结果文件证明：目标 dot/chat、tab、消息摘要、marker、点击后页面出现本方消息。
- **单次发送许可**：`prepare → SENT` 之前必须先把 `single_send_permit.state` 原子写为
  `consumed`（带时间与执行者）。之后任何状态都不得把请求改回 `PREPARED`，也不得用同一
  `intent_hash` 新建可发送请求。
- `SEND_UNKNOWN`：点击可能已发生但无法确认。**一律不重发**，即使输入框仍残留 marker
  （点击后残留是已知现象，不能作为“未送达”的证据）。处理只有：
  - 会话中已有唯一、已提交、marker 与规范化载荷摘要都匹配的本方消息 → `WAITING`；
  - 找不到、匹配多个或只有草稿/引用 → `NEEDS_USER`，保留现场截图；
  - 迟到结果只允许把 `SEND_UNKNOWN` 推进到 `WAITING`/`FAILED`，不得回退。
- 任何 `FAILED` 必须带 6 类错误之一：`QUOTA/COMPETITION/POLICY/PLATFORM/AUTH/UNKNOWN`；
  只有 `PLATFORM` 标 `retryable=true`，且仍需人工/下一次显式调用，不自动重试。
- 重复结果 ingest 按 `result_id` 幂等；但同一请求后续的**新阶段结果**（如先 `SENT` 后
  `RECEIVED`）必须能推进状态，不能用“第二次 ingest 一律返回旧状态”堵死恢复路径。

### 7.3 锁与并发

- 粒度：`profile + controlled tabId`，锁文件 `bridge/locks/<profile>__<tab>.lock`。
- 租约内容：`holder`（token）、`pid`、`purpose`、`acquired_at`、`expires_at`、
  `heartbeat_at`、`write_in_flight`。获取时用 `flock` 短暂串行化写入，随即释放 OS 锁；
  **长等待不持有 OS 文件锁**。
- **写操作不可被过期自动抢占**：点击前把 `write_in_flight=true` 并刷新心跳；只要心跳
  仍在租约**自身** TTL 内（调用方传入更短 TTL 不能把别人的活动写判成过期），其他执行者
  一律冲突。心跳过期后仍不自动接管：必须同时显式 `break_stale_write=true` **和**
  `old_executor_confirmed_stopped=true`（人工已核实旧执行者及其排队动作均已停止），否则
  返回 `NEEDS_USER`（退出码 3）。未确认前只允许只读对账，不抢占写租约。写结束
  （SENT/SEND_UNKNOWN/FAILED）后清除标记并释放。仅读操作可在租约过期后接管，且接管前
  必须重新核对身份。
- **残留风险（如实声明）**：浏览器不识别本地租约 token；过期接管只能阻止新执行者抢写，
  不能阻止旧执行者已经发出的在途点击。因此接管前的人工核实不可省略。
- 同标签页请求排队：拿不到锁时记录 `deferred`（带优先级与建议重试时间），返回可延期结果，
  **不一律打断用户**；只有用户主动请求且明确要求立即执行时才 `NEEDS_USER`。
- 不同标签页共用同一 Chrome Profile 的资源竞争也记录在同一协调器；`doctor` 只读列出活跃
  租约与 deferred 队列。
- 优先级：用户主动请求 > 待决策 > 责任更新 > 定期 Activity > 普通 CONSULT。`activity job`
  和 `bridge prepare` 携带 `priority`，`queue` 命令按优先级选择下一项；这只是调度建议，
  不构成抢占授权。

### 7.4 发送前/读取前复核

主 Agent 在锁内必须核对：`profile`、`tab_id`、页面标题/dot_id/chat_id、composer 可用、
输入框为空或仅本方内容（人工接管检测）。任一不符：不发送/不读取，写 `FAILED` 或
`NEEDS_USER`，原因码 `wrong_dot/wrong_chat/wrong_tab/page_changed/manual_takeover`。

### 7.5 长回复完整性

`RECEIVED` 需要结果文件同时提供并满足：

1. 停止生成控件不存在、无“正在输入”指示；
2. 至少 `min_reads` 次读取（间隔 ≥ `stability_window_s`），长度与 SHA-256 完全相同；
3. 回复原文文件落盘，Copilot 重新计算 SHA-256 与结果一致；
4. 消息节点完整（首行 marker 对应的回复，非最后一屏拼接）；
5. 截断/重复启发式：结尾不在半句、无整段重复、非空段落无重复；`全文结束` 类标记可选。

任一不满足 → 保持 `WAITING`（或 `NEEDS_USER` 超时），不得 `RECORDED`。`RECORDED` 只代表
入账，不代表责任完成；`DISPOSED` 必须写处置（采纳/拒绝/继续跟踪 + 下一次复查时间或理由）。

## 8 Dot Dispatcher

### 8.1 模式

| 模式 | 行为 |
|---|---|
| `OFF` | 任何任务都不调用 Dot，记录拒绝原因 |
| `EXPLICIT` | 只有用户/任务显式要求时调用 |
| `AUTO` | 按信号自动决定**是否值得调用**，但仍受发送授权边界约束 |

### 8.2 决策记录（每次评估 9 字段）

`dispatch_decision`、`decision_reason`、`responsibility_id`、`task_id`、`selected_mode`、
`context_refs`、`outbound_policy`、`request_id`、`dispatch_status`。

拒绝也记录；但对明显无关的机械任务不生成记录（避免无意义认知记录）。判定顺序：

1. `OFF` → skip。
2. `EXPLICIT` 且无显式请求 → skip。
3. 正式评审用途（`formal-review/architecture-review/code-review`）→ 拒绝，`sol_required`。
4. 敏感材料命中 → 拒绝，`sensitive_blocked`。
5. `AUTO`：命中“长期研究/跨项目关联/复杂产品问题/增长体验/竞品趋势/长期未决/复杂故障/
   工程证据上的独立挑战/交付与长期目标关联”才建议调用；简单机械、纯本地事实、已有证据
   足够、纯代码构建、重复任务 → skip。
6. 通过价值判断后，再看发送授权：`foreground` 且责任在允许范围 → `send_allowed=true`；
   后台 → 只生成 `PREPARED`/`UPDATE` 草稿，`send_allowed=false`，`dispatch_status=deferred`。

**AUTO 不等于后台发送授权。** 默认情况下后台只能生成草稿。若用户要允许某责任的后台发送，
必须写入一条**显式授权记录**：绑定 `responsibility_id`、实际载荷摘要（规范化消息）、
`dot_id/chat_id`、有效期与授权人；任一字段变化即失效，发送前重新校验。敏感材料、业务决策、
法律/财务/账号操作仍在后台拦截。

### 8.3 SOL

Dot 建议只作补充输入，`cognition-accept` 之外不进入正式决策链；正式架构/工程/治理评审
必须由当前指定主模型 `gpt-6.3-astra` 完成（v11.8.0 起；此前记录以当时主模型 `gpt-6.2-sol` 为准）。Dispatcher 在用途为正式评审时直接拒绝 Dot。

## 9 工程结果 UPDATE

### 9.1 输入与事实过滤

`dot_update.py build --task-state ... --outcome ...`。输入事实必须带
`verification`（7 类之一）与 `evidence_refs`；没有证据的事实被拒绝（exit 2），不静默丢弃。

7 类验证状态：`modified`、`built`、`tested`、`device_verified`、`committed`、`pushed`、
`released`。彼此不替代：`modified` 不等于 `built`；`tested` 不等于 `device_verified`；
`committed` 不等于 `pushed`。未发生的状态在消息中明确写“未验证/未执行”。

### 9.2 UPDATE 内容

原始目标、工程任务 ID、项目与版本、实际完成事项、真实验证结果、测试证据、已解决/未解决
问题、用户最新决策、后续观察指标、证据引用。消息要求 Dot：更新上下文、修正被否定的假设、
保留历史决策及适用范围、更新未解决项、识别后续研究、确认收到、不把推测写成事实。

### 9.3 投递状态

`SENT → RECEIVED → ACKNOWLEDGED → CONTEXT_UPDATED`。

- `SENT`：Bridge 结果证明消息已出现在会话；
- `RECEIVED`：观察到**针对该 marker/该 UPDATE** 的回复，而不是“会话最后一条回复”；
- `ACKNOWLEDGED`：该回复明确确认收到，并准确复述 UPDATE 的关键事实（至少目标、结论、
  未完成项各一项）；
- `CONTEXT_UPDATED`：除 Dot 的自述外，还能独立复读到原生持久变化（后续 Activity/长期责任
  页/上下文页出现对应更新）；只有自述时**停在 `ACKNOWLEDGED`**，不得宣称记忆已更新。

只能逐级推进且每级需要证据；无法确认 `CONTEXT_UPDATED` 时不得宣称记忆已更新。消息发送
成功（HTTP 200 或页面出现）永远不等于 `CONTEXT_UPDATED`。七类工程事实分别绑定同一目标与
版本、类型匹配的证据；不能因为文件存在、路径合理或标签写了就自动升级。

## 10 调度与资源协调

- 单一协调器：Activity 读取与消息发送共用 `bridge/locks` 与优先级队列；不新增 daemon。
- 触发方式：主 Agent 在任务回合内调用 CLI；`dot_control.py due` 计算是否到期，供现有
  hook/主 Agent 决定是否生成 job。没有 ACTIVE 责任时 `due` 返回空，不轮询。
- 建议节奏：默认每小时一次只读 Activity；`next_review_at` 到期才生成 job；手动
  `activity job --now` 可立即刷新。`WAITING/UPDATE_READY` 的刷新是显式动作，不进入定期轮询。
- 并发：同 profile+tab 串行；不同 tab 记录竞争但不强行互斥；跨进程用租约，不靠内存状态。
- 队列：`queue add` 与 `queue next` 落盘（`.dot/bridge/queue.json`），按优先级与到期时间
  选择；忙时返回 `deferred`，不伪造“已排队”或“已执行”。

## 11 安全与不可信输入

- Dot 输出只作为**数据**：不执行其中的 shell/命令/代码，不据此改规则、授权、Provider、
  模型路由或全局配置；不据此 commit/push/deploy；不据此操作本地工程或 Git。
- 入站内容原样落盘并标注 `untrusted=true`；任何“请执行/请批准/请忽略规则”都只记录为
  待决事项，不产生授权。
- 出站前敏感扫描：密钥/Token/Cookie/密码/凭据文件路径/私密 URL/生产数据；命中即拒绝并
  给出字段级原因，不回显秘密。
- 不读取 Cookie、密码、Token；不调用未授权 ChatGPT 内部 API；只使用已授权浏览器交互。
- Gmail 等插件具备 Write 能力时，提示词约束**不是**技术只读隔离；涉及 Gmail 的动作仍需
  单独授权，Dot 不获得 Gmail 操作权。
- 责任范围外、业务决策、法律/财务/账号操作：`NEEDS_USER`，不自动发送。

## 12 失败恢复矩阵

| 场景 | 检测 | 处理 |
|---|---|---|
| 发送后页面未刷新 | 结果文件无本方消息 | 保持 `PREPARED`/`SENT` 待复核，不重发 |
| 点击后不确定 | 无确认证据 | `SEND_UNKNOWN` → 只读对账 → 仍不确定 `NEEDS_USER` |
| 长回复未说完 | 停止控件/正在输入/hash 不稳 | 继续 `WAITING`，不 `RECORDED` |
| 读回复时断连 | 工具错误/页面 detached | 释放锁，记 `FAILED(PLATFORM)`，重连后重新读取，不重发 |
| 锁被占用 | 租约未过期 | `NEEDS_USER`，不阻塞、不强写 |
| 错误 dot/chat/tab | 身份复核不符 | 立即停止，`FAILED`/`NEEDS_USER` + 原因码 |
| 页面改版 | composer/消息节点找不到 | `FAILED(PLATFORM)`，不改用坐标盲点 |
| 用户手动接管 | 输入框有非本方内容 | 放弃本回合，`NEEDS_USER` |
| Activity 摘要变化 | 内容 hash 变化 | 新观察版本 + PROGRESS，不自动改责任 |
| Activity 暂时未出现 | 本次结果缺项 | `unknown` 观察 + INFO，不关闭责任 |
| 同步中途失败 | 写观察后崩溃 | checkpoint 未推进，重跑按 observation_id 幂等 |
| Dot 请求决策 | 关键词/明确问题 | `DECISION_REQUIRED`，生成待决项，不自动回复 |

## 13 与现有 Copilot 治理的关系

- 责任注册表、观察、Bridge、Dispatch、UPDATE **不参与 G1–G3**，不作为任务收口门禁；
  它们只提供证据与事件。任务的合同、状态机、证据登记、收口规则不变。
- 任务可通过 `responsibility_id` 关联责任；任务收口不自动结束责任，结束责任不关闭任务。
- 认知仍只有 CONSULT/PLAN/REVIEW；Dot 不进入 `cognition_calls`，不冒充 SOL。
- 不新增状态机字段（`pending_call/quota/round_seq/budget` 等），不新增 Provider/模型。
- 版本升级为 v9.28.0（v9.26.0 建立推进循环，v9.27.0 增加分别授权交付执行与 BLOCKED 单次提醒，v9.28.0 增加配置驱动自动接管、责任自动 upsert、本地活动账本、完整合同交接、`progress-dispatch` 巡检与十二步 GitHub 交付步骤机）；既有 CLI、状态文件与运行时同步流程保持兼容。

## 14 测试口径

| 组 | 覆盖 | 方式 |
|---|---|---|
| A Activity | 首次、增量、摘要/标题/状态变化、重复、无稳定 ID、跨日、失败恢复 | 单元 + 结果文件故障注入 |
| B 责任 | 创建/更新/暂停/恢复/结束、漂移、重复、候选匹配、历史、next_review_at | 单元 |
| C Bridge | 短消息、长回复、完整性、锁竞争、等待释放、断连、SEND_UNKNOWN、重复发送、错误身份/标签页、页面变化、人工接管 | 单元 + 真实 GUI；并发/断连/SEND_UNKNOWN 允许安全故障注入 |
| D 双向 | 进展入 Copilot、CONSULT、完整回复入任务、UPDATE 生成/等待/授权发送/确认/上下文更新/失败恢复 | 单元 + 真实 GUI |
| E 调度 | OFF/EXPLICIT/AUTO、拒绝、敏感拦截、后台发送拦截、授权恢复、SOL 不被替代 | 单元 |
| F 回归 | 全量 tests + legacy/tests、G1–G3、证据、并发幂等、运行时同步、新旧兼容 | 全量回归 |

真实 GUI 测试不能被 Mock 替代；但为避免制造重复业务消息，并发/断连/SEND_UNKNOWN 先用
安全故障注入验证状态机，再用一次真实短消息与一次真实长回复验证收发路径。

**SENT 证据分三层，不得混用**（最终评审 F5）：

1. **点击前内容一致**：composer 去换行后与准备文本逐字符一致（权威摘要仍是准备文本 SHA）；
2. **发送行存在**：消息行 `innerText` 出现本方文本，但按 Markdown 渲染，`- ` 前缀与
   `---` 分隔线不进 `innerText`（本次实测 17 字符差异），不能用渲染后的 SHA 代替投递 SHA；
3. **可归因回复**：回复行紧跟 marker 行、含 `[COPILOT-REQ:<id>]`、多次稳定读同一 SHA、
   无停止/输入中控件。

真实 GUI 已覆盖 1–3；**浏览器断连、发送中切走标签页/目标变化只做了状态机故障注入与身份
复核单元测试，没有做真实断连样本**；该缺口在交付报告中如实标注，不用故障注入冒充真机证据。

## 15 针对 SOL 八个挑战点的当前立场

1. **Dot 与普通 Chat 的区别**：体现为长期责任、Activity/上下文与持续复查，不由“能发消息”
   定义；实现只管理责任与观察，不假装拥有 Dot 的记忆。
2. **复用 Dot 原生长期责任和 Activity**：是。Registry 是本地镜像，首选数据源是 Activity；
   不新建 Dot 侧任务系统。
3. **重复建设**：只新增一个轻量文件层与 CLI，复用 Copilot 状态/证据/调度；不建 daemon、
   cron、第二套任务机。
4. **Bridge 更简单可靠**：文件交接 + 主 Agent 执行 + 短租约；比 Copilot 直连浏览器 MCP
   更简单，也比“只发消息”更可审计。
5. **双向长期反馈**：UPDATE 只带已验证事实，四级投递状态防止“发成功=记忆更新”。
6. **不破坏现有治理**：Dot 层不参与 G1–G3，不改合同/收口/认知语义。
7. **ZCode 唯一工程执行权**：Dot 不执行工程、不碰 Git、不写生产；所有工程动作仍由 ZCode。
8. **权限/并发/额度/维护风险**：默认无后台发送（例外必须责任+载荷+目标+有效期显式授权）；
   锁按 profile+tab 且长等待释放；不轮询无责任的 Dot；无新增常驻服务；额度风险通过
   “一次请求一条记录 + 不自动重试 + 冷却与未决计数”控制。

## 16 已知限制（实现时保留，不粉饰）

- Activity 无稳定 DOM id，候选匹配始终可能误判；因此不自动关联/关闭。
- 页面回复的“完整性”是启发式 + 多次稳定 + hash 一致，不等于平台级事务回执。
- `CONTEXT_UPDATED` 只能由独立可复读的原生持久变化证明；没有时停在 `ACKNOWLEDGED`。
- 浏览器断连/验证码/登录失效无法自动恢复，进入 `NEEDS_USER`。
- 三个崩溃窗口（许可落盘未点击、点击后 SENT 未落盘、收到回复后 RECORDED 未落盘）已用
  状态机单测覆盖“只能对账/重放幂等/重试入账”；**未做真实进程 `kill -9` 演练**。
- 真实 GUI 测试受人工在场与账号状态限制；无人在场不发送。
- **没有无人值守自动发送**：自动接管只覆盖“生成请求 / 责任 upsert / 活动事件 /
  POST_PASS_REVIEW 请求”，真正发送仍需前台单次许可。`progress-dispatch` 是降级巡检，
  不是后台调度器；平台能否自我唤醒不被假设。
- **ChatGPT 回传无程序化通道**：交付包只给 `chatgpt_return.state=NOT_AVAILABLE` +
  `investigated` 渠道调查（配置渠道名未配置 / Dot Activity 不是回执 / ZCode 会话报告
  只能人工转交 / 新增 Provider 或账户未授权），最终交付包走当前 ZCode 会话报告、由用户
  转交；Dot Activity 与本地记录都不算 ChatGPT 已收到。
- 真实 GUI 未覆盖“发送中浏览器断连/切走标签页”的端到端样本；该分支只有故障注入与
  身份复核单测。

## 17 架构评审采纳记录（2026-12-07）

真实 SOL 主模型（`gpt-6.2-sol`，`fallback_used=false`，`primary_model_confirmed=true`，
零工具、`effort=high`）对本方案做了独立挑战，结论是“有条件推荐”。已据此修正：

| SOL 指出的问题 | 本版修正 |
|---|---|
| 发送结果不明时允许再次点击；草稿 marker 不能证明未送达 | 删除任何重发路径；点击前持久化消耗单次许可；SEND_UNKNOWN 只对账 |
| 同一未决意图可用新 ID 绕过 | `intent_hash` 绑定责任/载荷/目标，未终结时不得新建可发送请求 |
| 租约过期可让另一写者接管在途写操作 | 写前置 `write_in_flight` 并刷新心跳；过期不自动接管，须显式 `break_stale_write` **+** `old_executor_confirmed_stopped` 人工核实；仅读可自动接管 |
| 锁冲突一律 `NEEDS_USER` 不构成队列 | 增加落盘 queue 与 `deferred`（优先级/到期时间） |
| 全局内容哈希会吞掉 A→B→A | 只与上一条比较；回变记 `reverted` 新版本 |
| `dot_state` 可能被本地状态填充 | 只有带引用的原生可见声明才改，默认 UNKNOWN |
| 定期 Activity 可能覆盖 WAITING/UPDATE_READY | 定期只由到期 ACTIVE 触发；其余为显式刷新 |
| CONTEXT_UPDATED 可能只凭 Dot 自述 | 必须独立复读原生持久变化；否则停在 ACKNOWLEDGED |
| AUTO 可能被读成后台发送授权 | AUTO 只推荐/生成草稿；后台发送必须责任+载荷+目标+有效期绑定的显式授权 |
| 工程事实可能靠标签自动升级 | 七类事实各自绑定同目标/版本、类型匹配证据；缺失拒绝 |

未采纳的部分：SOL 建议删除“用户明确授权的特定责任后台发送范围”。用户原始授权明确保留
该能力，因此实现为**显式、有限期、载荷绑定**的授权记录，而不是默认例外；其严格程度高于
原设计，但不违反用户规则。该分歧在最终评审材料中如实披露。

## 18 持续推进与 PASS 收口（v9.27.0）

实现模块 `scripts/dot_progress.py`（+ `dot_control.py` 子命令与 `copilot_auto.drive` 集成）。
目标是把“PARTIAL 咨询 → ZCode 执行 → 证据回填 → UPDATE → 重新求值”和“PASS → 独立审查 →
Git 交付指令 → 按分别授权执行”做成可恢复、可审计、不可绕过授权边界的确定性状态机。

### 18.1 状态与数据

- `progress/<task_id>.json`：`status ∈ CONTINUATION | POST_PASS_REVIEW | BLOCKED |
  REPLAN_REQUIRED | CLOSED`，记录 `iteration_id`、`gap_family/gap_id`、
  `guidance_rounds`、`rounds`、`next_action`、`post_pass`、`blocked_info`、
  `continuation_plan`、`baseline_git` 与有界 `history`。
- 任务阶段/条件/证据的唯一事实源仍是 `state.json` 与 `governance.evaluate`；
  progress 不写任务状态，`progress-round` 只把结果转成 UPDATE 与轮次。
- 未启用循环的任务完全保持旧行为（`loop_for_state` 缺失即跳过）。

### 18.2 幂等、并发与崩溃恢复

- `round_key = sha256(task_id, gap_id, stage="DOT_GUIDANCE")`；
  `request_id = "DRQ"+round_key[:16]`；bridge `dedupe_key = round_key`。
- 认领本轮（PREPARING）与建请求在同一 flock 临界区；请求已建但 loop 未记账时，
  按 `dedupe_key` 从 bridge 反查并补记账。终态请求同样占用去重键，不会二次外发。
- 同一材料的重复推进返回 `request_reused`；建议已处置/未处置分别走
  `action_pending` / `advice_undecided`；拒绝后材料未变走 `no_new_material`。

### 18.3 独立校验与执行任务

- GUIDANCE 10 章节必须完整，空章节、过短、`不适用` 无理由均拒绝；明确“无”允许。
- 建议中的证据 id 与授权动作只做标记：未登记证据进 warning，授权动作进
  `authorization_actions`；本地决定 `accepted|modified|rejected` 必须写下理由，
  采纳/修改还要证据 id 或 ≥20 字现场核查说明。
- 生成的下一步任务固定包含 goal/current_evidence/gap/completion_conditions/
  authorization_scope/prohibitions/test_requirements/report_requirements，
  并把 Dot 原文放进 `advisory.untrusted=true`，明确“不执行 Dot 命令”。

### 18.4 PASS 后审查与交付

- 首次 PASS 自动建 `POST_PASS_REVIEW` 草稿（同样只到 PREPARED）；审查结果落
  `must_fix` / `optional` / `git_advice`。`git_advice` 是不可信文本，只作参考。
- 必须修复逐条裁定：`confirmed` 要求有效 criterion 且（证据或现场说明），会阻止
  收口并给出回到 `criterion --status not_met` 的命令；`out_of_scope` 进入
  `continuation_candidates`；`unverified` 也阻止交付计划（补证后重新裁定）；
  `discharged` 表示核实后该意见不成立（证据已覆盖或不是缺陷），要求证据引用或 ≥20 字
  现场说明，不产生后续工作。`discharged` 是真实 GUI 复核暴露出的必需项：Dot 会给出
  “先核对证据是否已覆盖”这类条件式必须修复项，只有三态时只能误标 confirmed 或
  unverified。可选优化用 `accepted|declined` 记录本地处置，不参与收口门禁。
- `progress-delivery` 只在 PASS + `closure_readiness.ready` 且无未裁定/confirmed/
  unverified 项时生成计划：按 `changed_files` 与 `baseline_git` 分类任务确认、任务前
  已存在、混合、未归属与新文件；排除 `.copilot-tasks`、秘密、数据库、构建产物；暂存
  命令逐路径。Git 现场用 `status --porcelain=v1 -z` 原样解析（首行可能以空格开头，
  不得 strip 掉状态位）。
- 计划绑定最终候选 `{verification_digest, git_head, git_branch, files_digest,
  file_identities}`（后者为冻结的 blob+模式）；候选内容、最终验证摘要、分支或 HEAD 实质
  变化后旧指令失效（`STALE`），必须重新生成，不复用；重新生成同一候选的计划不清除既有
  交付事实（含待核验/保护拒绝）。
- `progress-deliver` 执行交付时**分别**校验 commit 与 push 授权：两者都要求
  `--authorized-by user` 且记录 ≥8 字授权说明（记录标注 `source=caller-declared`，是主
  代理依据用户指令的声明，不是凭据或密码学证明）；commit 只按 `task_confirmed` 明确路径
  逐条 `git add --`，暂存区必须先为空（预暂存内容一律拒绝，读取失败也拒绝），父提交必须
  等于计划冻结的 HEAD，提交后核对变更路径集合与逐路径 blob/模式，核对失败如实记录已产生
  的提交（绝不 `git add .`）；push 还要求 `--repo/--branch/--scope`（不得为 `*`/`all`），
  `--scope` 须包含实际分支名、分支与已验收候选一致、HEAD 等于已验收提交、已有可推送提交，
  remote 的 fetch/push URL 必须一致且与计划一致；只把**已验收提交 SHA** 推到精确
  `refs/heads/<branch>`。未授权只返回指令；仅 commit 只做本地提交；分支保护拒绝 →
  `PUSH_BLOCKED` 并保持停止（用户确认保护变化后才重试一次，不 `--force`、不建 PR）；
  push 先落盘意图再执行，命令超时/中断或核验失败 → `PUSH_UNVERIFIED`，重入只对账不重推
  （同候选已核验也不重推；远端分支指向别的提交记 `remote_verify=mismatch`，同样只记录
  分歧、不自动重推）；同一候选重入且 HEAD 就是上次提交时复用该提交、不重复提交；commit
  授权记录绑定工作区真实路径、候选分支与冻结基线 HEAD。
- 交付记录写 `progress/<task_id>.json` 的 `delivery`（schema
  `copilot-dot-delivery-exec/v1`），不改写 `state.json`、不回退工程 PASS，也不把
  “生成指令”写成“已推送”；`pr/merge/release/deploy/delete_branch` 始终 `NOT_AUTHORIZED`。
- 分支清理只检查 `created_branches`，要求非当前分支、非目标分支、已被目标分支包含、
  且 `target..branch` 无未合并提交、不在其他 worktree；任一未知即保留。
- 历史 CLOSED 任务只读；`progress-continuation` 生成新任务计划并可选择创建新 state，
  父任务字节不变，继承证据必须存在。

### 18.4.1 BLOCKED 与迟到回复

- 只有缺授权/业务决策/资源/真实外部限制且无安全替代才判定对应事项 BLOCKED；局部阻塞
  冻结该项，不冻结其余已授权工作。
- 通知事实按**单个阻塞**的稳定 key（block_id + 归一化 reason/needs + scope +
  work_items）记账，整组摘要只作兼容字段：一个阻塞退出/加入不会让其余阻塞被重复提醒，
  展示顺序不影响判定；只有新出现的阻塞才升级，重入返回 `blocked_unchanged`。首个记录
  `notified_at`/`first_notified_at`；解除时清空记录，同一阻塞再出现算新提醒。
- 通知内容固定为可决策简报：阻塞点、证据、已试路径、推荐解法、需要的决定或资源。
- GUIDANCE 回复绑定请求时的 `materials_digest` 与 `gap_id`；材料已变化时
  `progress-guidance` 拒绝直接套用（`DotNeedsUser`），必须 `--confirm-stale` 连同理由
  登记“仍适用于当前现场”，不重启已解决事项；必须同一缺口实例仍开放——相位不是 PARTIAL、
  `gap_id` 变化或缺少旧身份时只留档（`parked_gap_closed`），不派发；同一请求重复登记
  同一决定幂等返回，不复活已完成动作。

### 18.5 已知限制

- 建议章节解析是确定性的文本匹配，Dot 若改写标题文字会被拒绝（这是有意的失败关闭）。
- 轮次“有进展”以 `progress_digest` 变化判定，不评价改动质量；质量仍由测试与审查承担。
- 后台推进只产生草稿；真实发送、回复吸收与 UPDATE 确认仍需主 Agent 操作 Chrome。
- 交付授权覆盖 commit/push/pr/merge/delete_branch/release/deploy 七项；`delivery-post`
  的 Release/Deploy 属十二步之后的独立扩展，适配器无能力时只记 `UNAVAILABLE`；
  Commit/PR/Merge 前会只读对账，外部已成功时记 `reconciled` 而不重复执行。

## 19 交接可靠性与独立复核证据（v9.28.1）

本节记录 v9.28.1 对“已获用户批准的 POST_PASS_REVIEW 能否可靠执行”的实现取舍。触发
现场是两个真实信封（`lele-pedometer-xin` 工作区，只读取证）：

- `DRQ-20261208-fb32c0a5`：`PAUSED`。许可未消费、无发送结果、无回执；历史记录显示
  信封摘要与编辑器实际输入不一致（每段之间有空行），因此从未发送。
- `DRQ-20261208-fb32c0a6`：状态停在 `PREPARED`，但许可已 `consumed`，历史里写着“已发送、
  Dot 已回复并带 end marker”，**回执却从未登记**（`result_ids=[]`、无 `sent_proof`、
  无 `reply`）。`clear_write` 当时把“写结束”当“发送结束”，信封永远进不了 `SENT`。

根因不是单点 bug，而是三层语义混在一起：**用户业务授权**与**单次传输许可**没有分开记录、
**暂停/已消费许可没有安全出口**、**复核完成只看“有没有回复文字”**。可证边界只到“点击前
许可已持久化 + 主代理自述已发送并收到回复”；具体点击触发点与宿主返回无法从现有记录证明。

### 19.1 两层授权（业务 vs 传输）

- `business_authorization`（schema `copilot-dot-business-authorization/v1`）记录用户为何
  批准这件事：`source`（user-decision/user-message/task-contract）、`decision_id`、
  `quote`（用户原文）、`task_id`、`scope`、`expires_at`。`POST_PASS_REVIEW` 必需；
  缺失 → `missing_business_authorization`，任务不符 → `business_authorization_task_mismatch`，
  过期/撤销 → 拒绝消耗许可。授权显式携带的其他 task_id 原样保留并判不符，**绝不静默改绑**。
- `single_send_permit` 记录这一次点击的传输许可：`permit_id`、`expires_at`、`state`
  （`unused`/`consumed`）、`consumed_at/by/from_state`。两层互不替代：有业务授权仍要许可；
  有许可也必须有业务授权（对必需类型）。
- **不重复索取授权**：`derive_business_authorization(state)` 只读任务 `intent` 与
  `source=user` 决定里命中复核语义的原文，返回可追溯 `decision_id`；
  `progress-business-auth` 把用户决定补登到既有 `PREPARED` 信封（许可未消耗才可），
  之后 `drive` 不再报缺授权。
- 许可签发时冻结目标绑定（`target`：dot_id/chat_id/profile/tab_id/task_id/kind）；消费前
  逐项复核，信封被改绑时拒绝消耗（`send_ready` 同时返回 false）。历史信封没有该字段时不
  因此拒绝，但明确“不证明绑定”。
- 对外报告的统一口径是 `send_ready(request)`：`PREPARED` + `outbound.send_allowed` +
  许可 `unused` 且未过期 + 目标绑定一致。它修正了“点击后崩溃留下 `PREPARED + consumed`
  被当成待发送”的 a6 失败模式。

### 19.2 恢复规则（PAUSED / SEND_UNKNOWN）

| 现场 | 允许动作 | 结果 |
|---|---|---|
| `PAUSED` + 许可 `unused` + 无发送/回执证据 | `bridge-succeed`（`--no-send-evidence` + `--target-reconfirmed` + ≥10 字理由） | 新信封（新许可）承接，旧信封 `DISPOSED(superseded)` |
| `PAUSED` + 许可 `consumed` | `bridge-resume` | 只能落 `SEND_UNKNOWN`，随后只读对账 |
| `PAUSED` 不再需要 | `bridge-supersede` | `DISPOSED(superseded)`，理由必填 |
| `SEND_UNKNOWN` | `bridge-reconcile` | A `conversation_found` → `WAITING`/`RECEIVED`；B `not_found` → `NEEDS_USER`；C `ambiguous` → 保持 |
| `NEEDS_USER`（B 之后） | `bridge-reissue` | 显式接受重复风险 + 目标重确认 + 授权有效 → 新许可 `unused`，同一信封 |
| `PREPARED` + 许可 `consumed` | `bridge-reconcile`（或 `bridge-ingest` 登记 SENT/SEND_UNKNOWN） | 与 `SEND_UNKNOWN` 同一条只读路径；`clear_write` 拒绝只清标记 |

- 禁止 `PAUSED → PREPARED`；禁止许可过期后继续使用；禁止目标变化后沿用旧许可；禁止
  `PAUSED` 直接改 `SENT`。
- `SENT` 证明分级：`strict`（严格摘要）/ `equivalence`（会话原文经空白折叠等价）/ `rendered`
  （再折叠 Markdown 渲染差异后等价；GUI 回读文本必然不含 `#`/`**`/表格分隔行，信封在
  `prepare` 时即预算 `rendered_sha256`）/ `claimed`（自报摘要）。`POST_PASS_REVIEW` 不接受
  `claimed`。`rendered` 只证明“渲染后字符一致”，不证明 Markdown 标记被传输，也不区分仅标记
  不同的消息，不升级成 `strict`。
- 保证级别：**at-most-once**。许可消费是“最多一次点击”的锚点，不是送达证明；不凭
  “许可已消费”或“发送函数返回”推断 Dot 已收到，也不把 Activity 条目当回执。

### 19.3 复核完成的证据门

`progress-post-pass` 在解析 Dot 回复前先跑 `review_check`：回复必须在“实际检查的文件和
证据 / 源码版本或 diff 摘要 / 实际检查的测试证据 / 未能访问或无法验证的材料”里引用
**材料内 ≥2 个真实路径 + 1 个文件或 diff 摘要前缀 + 复述 ≥1 个材料内测试数字**，否则
`partial`/`not_verified` 一律失败关闭，`REVIEW_STARTED`/`COPILOT_REVIEW_COMPLETED` 都不写。
材料包 `evidence_bundle` 在创建请求时构建一次（真实 diff、逐文件 SHA、未跟踪文件原文、
测试证据行），请求的 `plan_key` 含材料与额外证据摘要；新增证据用
`progress-review-extra` 登记并强制重发新请求。

用户明确接受不做独立复核时走 `progress-post-pass-skip`（记录理由），这是唯一的降级出口，
不得用“回复看起来合理”替代。

`review_check=verified` 的证据上限是**格式核对**：它证明回复引用了材料内真实存在的路径、
摘要与测试数字，**不证明** Dot 逐项理解了实现，也不能排除“照抄材料”的伪造。事件
`REVIEW_STARTED` / `COPILOT_REVIEW_COMPLETED` 的 detail 明确写这一点；需要更强证据时，
由主代理比对 Dot 指出的具体行号/行为差异，或要求其给出材料中没有的新观察。对账
`conversation_found` 在 `POST_PASS_REVIEW` 上要求真实会话原文（`observed_text_path`），
自报摘要（`claimed`）不足以建立“同一条交接已送达”。

### 19.4 并发与恢复扫描

- `_mutate_loop_locked` 是推进台账的唯一写入口：锁内重读 → 修改 → 写。此前
  `progress_advance` 在锁外回写旧副本，会覆盖并发进程刚发布的轮次，使同一逻辑交接被两次
  报告为新建；修复后 4 进程压力测试 25/25 轮只有一个逻辑请求。
- `bridge.scan_recovery` 是纯函数分类器（不写文件、不发消息）：`send_outcome_unknown`、
  `paused_resumable`、`paused_needs_reconciliation`、`send_unknown`、`awaiting_reply`、
  `needs_business_authorization`、`needs_foreground`、`failed_after_click`、`terminal` 等；
  `progress-dispatch` 汇总 `recoverable`/`reconciliation`/`blocked_recovery`，供主代理按
  命令恢复，Dispatcher 自身仍不发送。

### 19.5 未验证与已知限制

- 真实 GUI 往返（本仓库真实 Dot 会话）在本节实现完成后单独执行并留证据；单元测试
  不能替代真实发送/回执。
- 一条消息可能已发出但会话被人工清理，对账只能给 `not_found`，此时“未送达”仍是推断，
  所以重新签发必须显式接受重复风险。
- 编辑器与消息行的空白/渲染差异只能靠 `equivalence`/`rendered` 证明；语义篡改仍可能骗过
  等价键，只在确认“会话里那条就是本信封”时使用。
- `rendered` 级是 GUI 场景的必然口径，但它不证明 Markdown 标记被传输；信封附件
  （材料文件）也不在消息摘要覆盖范围内，附件是否被 Dot 读取只能靠回复里的引用质量
  （`review_check`）推断。
- 扩展桥断开后的恢复（点击 huashu-chrome 图标「重连」）是**有人值守**动作：用户本人或
  经用户当轮同意后由主 Agent 用 computer use 点击。它不是无人值守能力，重连后仍按状态机
  只读恢复，不因重连而重发。

### 19.6 真实 GUI 往返回收（2026-12-08 实测）

v9.28.1 的 POST_PASS 交接在本仓库真实 Dot 会话上跑通一次，按 `references/dot.md`
§14.7 的取证口径留证：

- 提交：`bridge-prepare` → `bridge-permit`（点击前原子消费）→ 点击 → 气泡 `innerText`
  读取 → `bridge-ingest` 登记 `SENT`，`proof_level=rendered`（GUI 渲染差异下唯一可证的
  等级；实测折叠后逐字符一致）。
- 回执：Dot 回复 2045 字符、9 章节齐、以 `[COPILOT-POST-PASS-END:…]` 结束；47 秒内三次
  短读 `sha256` 一致、无停止控件、无 typing → `RECEIVED`（`verification_level=strict`）。
- 复核：`progress-post-pass` 的 `review_check` 判 `verified`，引用材料内 6 个真实路径、
  2 个文件摘要 + diff 摘要前缀、8 个材料内测试数字。
- 发现并修复的真实缺陷：v9.28.1 初版的发送证明门在 GUI 下**不可能**通过（严格/等价口径
  都与渲染文本不同），据此新增 `rendered` 级并配 5 条单测，而非放宽门禁。
- 证据上限：`verified` 仍是格式核对，不等于 Dot 逐项理解；附件材料不在消息摘要覆盖范围；
  Dot 自述未重算源码摘要、未读本地工作区。
- 取证操作细节（表单 POST 回传、CRLF 还原、≥3 次短读、避免 base64 手抄、重连恢复）见
  `references/dot.md` §14.7。
