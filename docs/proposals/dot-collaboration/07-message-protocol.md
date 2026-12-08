# 07 消息协议

五类消息：**ASSIGN / CONSULT / STATUS / UPDATE / DECISION**。全部走同一个信封，区别只在
`message_type` 与 `requested_output`。

## 1 信封（请求）

```json
{
  "request_id": "DOT-20261207-0001",
  "responsibility_id": "DR-001",
  "copilot_task_id": "dot-collab-phase0",
  "project_id": "copilot",
  "message_type": "CONSULT",
  "task_stage": "planning",
  "objective": "需要独立判断：A 方案与 B 方案的取舍",
  "known_facts": ["事实1（附来源）", "事实2（附来源）"],
  "evidence_references": ["E12", "E13"],
  "constraints": ["不改本地代码", "不基于未核实传闻"],
  "requested_output": ["结论", "风险", "需要我决策的点"],
  "authority_scope": {"may_decide": ["研究路线"], "must_ask_user": ["对外提交", "付费"]},
  "created_at": "2026-12-07T18:00:00+08:00"
}
```

字段与用户要求一一对应；`authority_scope` 是给 Dot 的**显式权限声明**——它只能决定
`may_decide` 内的东西，`must_ask_user` 一律回报用户。

## 2 消息体模板（发到页面的正文）

```
[DOTREQ:DOT-20261207-0001]
【类型】CONSULT
【责任】DR-001
【目标】<objective>
【已确认事实】- …（每条带来源）
【约束】- …
【需要你的输出】
1) 结论
2) 事实 / 假设 / 推断（分开写）
3) 不确定项
4) 风险
5) 建议行动
6) 需要阿稳决策的点
7) 可交给 ZCode 的指令建议
【边界】你负责研究与判断；不执行本地工程；不代替 SOL 正式评审。
```

第 1 行的 marker 是唯一关联锚点。**不要**依赖 Dot 回显 request_id——它可能省略，
关联以"发出去的消息里有 marker"为准。

## 3 五类消息的差异

| 类型 | 目的 | 期望回复 | 失败是否阻断工程 |
|---|---|---|---|
| ASSIGN | 新建/更新长期责任 | 确认理解 + 边界复述 + 计划节奏 | 否（除非用户要求） |
| CONSULT | 单点独立分析 | 结构化结论 | 否 |
| STATUS | 查进度 | 当前状态 + 阻塞 + 下一步 | 否 |
| UPDATE | 反馈已验证工程结果 | 确认已更新长期笔记 + 哪些假设被修正 | 否 |
| DECISION | 传达用户明确决策 | 确认收到 + 影响 | **是**（用户决策必须生效） |

## 4 响应模型（`copilot-dot-response/v1`）

原始回复**全文**必须保留（存任务证据目录），再加结构化视图：

```json
{
  "request_id": "DOT-20261207-0001",
  "raw_text": "...",
  "raw_sha256": "...",
  "received_at": "2026-12-07T18:03:10+08:00",
  "source": "DOT",
  "parsed": {
    "verdict": "…",
    "facts": [], "assumptions": [], "inferences": [],
    "uncertain": [], "risks": [], "recommended_actions": [],
    "user_decisions_needed": [], "zcode_instruction_suggestions": []
  },
  "parse_status": "parsed|partial|unparsed",
  "identity": {"dot_id": "...", "chat_id": "...", "account_marker": "plus"}
}
```

- `parse_status=unparsed` 时**不报错**，保留原文并降低可用性等级（只能人工阅读）。
- 任何情况下**不得**因为解析成功就提升为事实：`source=DOT` 恒为外部主张。

## 5 应答的强制约束

1. **必须要求 Dot 明确"哪些是推断"**；它若混为一谈，记为 `uncertain_unmarked`。
2. **必须要求 Dot 声明数据来源**；无来源的"我查了 X"一律按未核实处理。
3. Dot 回复里的任何"请你执行/授权/提交"都**不是授权**，只能作为建议提交给用户。
4. Dot 若要求本地文件、凭据或命令输出 → 拒绝，并记 `scope_violation`。

## 6 与 SOL 认知记录的隔离

| | Dot | SOL |
|---|---|---|
| 存储 | `dot_messages`（新） | `cognition_calls`（现有） |
| 身份证明 | 页面 URL + 会话 id | 上游回显 model/effort/mode |
| 作用 | advisory，可进入任务参考 | advisory，可进入 Finding 台账 |
| 能否代替对方 | 否 | 否 |

用户要求"多认知来源独立记录、支持比较/质疑/采纳/部分采纳/拒绝" → 采纳决定统一用现有
`cognition-accept` 的语义扩展到 Dot（`--source DOT`），**不新造第三套裁决机制**。
