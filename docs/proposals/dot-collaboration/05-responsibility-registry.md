# 05 Dot 长期责任管理（Registry）

目标：让 Copilot 能建立、查询、更新、暂停、恢复、结束 Dot 的长期责任，**同时不重建 Dot 的调度器**。

## 1 三个状态必须分开（用户的硬要求）

| 状态 | 含义 | 谁写 | 默认 |
|---|---|---|---|
| `dot_state` | Dot 真实状态（它自己认为在做什么） | 只能由 Dot 侧的观察推出 | **UNKNOWN** |
| `observed_state` | Copilot 最近一次**观察到**的状态 | 主 Agent 页面读取 → 结果文件 | `null` |
| `local_mirror` | Copilot 本地责任镜像（我们要求它做什么） | Copilot CLI | `active` |

禁止用 `local_mirror` 冒充 `dot_state`。三者不一致时以 `observed_state` 为准并标 `drift`。

## 2 数据模型

存储位置：`<workspace>/.copilot-tasks/.dot/registry.json`（Git 忽略；跨任务共享，非任务状态）。

```json
{
  "schema": "copilot-dot-registry/v1",
  "dot_identity": {
    "display_name": "稳稳",
    "dot_id": "3a1caefadbd79943346c923213cd9d4a444453d18e4ea21ae3161de83f4e32b3",
    "chat_id": "6b10ec78185c81958f88eb1c54257f4c",
    "account_plan": "plus",
    "verified_at": "2026-12-07T17:55:00+08:00",
    "verification": "url-pattern+page-title"
  },
  "responsibilities": [
    {
      "responsibility_id": "DR-001",
      "objective": "跟进 Google Play 申诉与海外上架状态",
      "scope": ["play-console-appeal", "release-status"],
      "allowed_sources": ["dot-own-research", "github-connector", "copilot-provided-facts"],
      "forbidden_sources": ["local-filesystem", "credentials", "production-db"],
      "cadence": {"mode": "dot-scheduled", "task_ref": "复查 Google Play 申诉回执"},
      "supported_triggers": ["dot-scheduled-task", "copilot-assign", "user-message"],
      "expected_deliverables": ["status-summary", "blocking-questions"],
      "notification_rules": {"surface": "activity", "escalate_when": ["needs-user-decision"]},
      "decision_gates": ["提交申诉材料前必须用户确认"],
      "local_mirror": {"state": "active", "updated_at": "..."},
      "observed_state": {
        "state": "tracking",
        "observed_at": "2026-12-07T17:52:00+08:00",
        "evidence": ["activity:sha256:ab12…"],
        "confidence": "observed"
      },
      "dot_state": "UNKNOWN",
      "last_synced_at": "2026-12-07T17:52:00+08:00",
      "last_verified_activity": {"key": "2026-12-04|跟进 Google Play 申诉", "status": "正在跟踪"},
      "evidence_references": ["E12", "E13"]
    }
  ],
  "history": [{"at": "...", "op": "create|update|pause|resume|end|sync", "by": "zcode", "note": "..."}]
}
```

字段说明（对应需求清单，全部落位）：

| 要求字段 | 落位 |
|---|---|
| responsibility_id | `DR-00N`，稳定不复用 |
| dot_identity | 顶层，一次核验多处引用 |
| dot_thread_reference | `chat_id` + 会话 URL |
| objective / scope | 原样 |
| allowed_sources | 白名单；**默认拒绝**，与 09 一致 |
| cadence | `dot-scheduled`（首选）/ `manual` |
| supported_triggers | 只列**官方支持**的：Dot 定时任务、Copilot 显式 ASSIGN、用户消息 |
| expected_deliverables | 用于判断"完成"而不是"发过消息" |
| notification_rules | 只落到活动流/会话，不额外开通道 |
| decision_gates | 需要用户裁决的点 |
| last_synced_at / mirrored_status / last_verified_activity | 观察侧 |
| evidence_references | 指向 Copilot 证据 ID |

## 3 活动去重键（实测约束决定）

```python
activity_key = sha256(f"{day}|{title}").hexdigest()[:16]
```

- 摘要变化 → **update**（同一 key，改 `summary_digest`）。
- 标题变化 → `candidate_new`（不直接判 new）。
- 无 key 时（页面结构变了）→ `unknown_activity`，不猜。

依据：活动项无稳定 DOM id，且本轮实测同一条目摘要在几分钟内原地改写（v5.8.2→v5.8.6）。

**能力边界（SOL 评审采纳）**：该键是**候选匹配提示**，不是身份。已知失效：同日同名撞键、
标题改写导致同项被拆、跨日推进被当新条目。因此匹配结果必须带 `match=exact|candidate|none`，
`candidate` 与 `none` 都进入人工确认队列；**不得据此自动关闭责任、标记完成或派生工作项**。

## 4 生命周期操作

| 操作 | 语义 | 允许前条件 |
|---|---|---|
| create | 新增责任（本地镜像 active，dot_state=UNKNOWN） | 用户确认目标与边界 |
| update | 改目标/范围/允许来源 | 用户确认（范围变化需重述） |
| sync | 拉取活动/定时任务，更新 observed_state | 只读 |
| pause | 本地停止派发 ASSIGN/CONSULT/UPDATE | 不影响 Dot 自己的定时任务（那是 Dot 的事） |
| resume | 恢复派发 | 重新 sync 一次 |
| end | 结束责任；保留历史，不再派发 | 用户确认 |

**关键区分**：`pause` 只冻结 Copilot 侧的派发，**不等于**停掉 Dot 的定时任务。
要停 Dot 的定时任务必须在 Dot 页面上操作（敏感动作，需授权）。这一点必须在实现里显式提示，
否则用户会以为"Copilot 暂停了"就等于"Dot 停了"。

## 5 与任务治理的关系

- 责任 ≠ 任务。责任是长期的（跨任务），任务是短期的（有合同与收口）。
- 任务可以 `responsibility_id` 关联责任；一个任务可以触发一次 STATUS/UPDATE，但不改变责任生命周期。
- 任务收口不自动结束责任；结束责任不自动关闭任务。
- Registry 不参与 G1–G3，也不作为收口门禁；它只是证据来源。
