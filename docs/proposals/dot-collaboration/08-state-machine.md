# 08 状态机

## 1 状态

```
PREPARED ──▶ SENT ──▶ WAITING ──▶ RECEIVED ──▶ RECORDED
    │           │          │            │
    │           ├──▶ SEND_UNKNOWN ──────┤
    │           └──▶ FAILED             │
    └──────────────▶ NEEDS_USER ◀───────┘
PAUSED（责任级，任意时刻可进入）
```

| 状态 | 含义 | 谁写入 |
|---|---|---|
| PREPARED | 请求文件已生成，尚未动浏览器 | Copilot |
| SENT | 页面确认输入框内容与摘要一致并已点击发送 | 主 Agent 结果文件 |
| WAITING | 已发送，尚未看到回复 | 主 Agent 观察 |
| RECEIVED | 观察到 marker 且其后新增 assistant 消息 | 主 Agent 结果文件 |
| RECORDED | Copilot 已登记台账与证据 | Copilot ingest |
| SEND_UNKNOWN | 点了发送但无法确认是否投递 | 主 Agent |
| FAILED | 明确失败（无输入框、被拦截、登录失效…） | 主 Agent |
| NEEDS_USER | 需要人工：验证码、登录、人工接管、锁忙 | 主 Agent / Copilot |
| PAUSED | 责任被暂停，不再派发 | Copilot |

## 2 SEND_UNKNOWN 处理（最重要的一条）

**禁止盲目重发。** 处理顺序固定：

1. **只读对账**：`read_text` 搜 marker。
   - 找到 marker 且在用户消息里 → 已发送，转 `WAITING`（不是重发）。
   - 找到 marker 且在输入框里（未提交）→ 可安全重新发送一次。
   - 找不到 marker → 记 `SEND_UNKNOWN`，保留现场截图，交用户决定。
2. **超时**不等于失败：默认 `max_wait_seconds=180`，超时只转 `WAITING→expired`，
   下一次会话再对账。
3. **重复发送代价**：Dot 会把它当新请求，产生重复研究与额度消耗，且可能给出矛盾结论。
   所以宁可让用户拍一次板，也不自动重发。

## 3 完成判据（回复是否"说完"）

本轮未实测流式结束信号，因此设计采用**三重判据**，全部满足才判 `RECEIVED`：

1. 页面没有加载/生成中状态（无"正在加载…"、无停止按钮）；
2. 出现新 assistant 消息，且其文本在两次连续观察（间隔 ≥3 s）中**摘要一致**；
3. 消息数在观察期间不再增长。

任一不满足 → 继续 `WAITING`，到超时为止。**不得凭单次读取就判定完成。**

## 3b RECORDED ≠ 完成（SOL 评审采纳）

RECORDED 只说明"已入账"。责任是否推进必须分三层判定，缺一层就不算闭环：

| 层 | 判据 | 失败表现 |
|---|---|---|
| 请求可关联 | `request_id`/marker 唯一命中，且目标 dot/chat 正确 | 只有发送成功，无法证明是这一条 |
| 结果完整 | 三重判据通过；`expected_deliverables` 逐项存在 | 半截回复被当结论 |
| 结果已处置 | 有人（主 Agent/用户）做了采纳/补证/拒绝/继续跟踪之一，并写下**下一次回看时间或关闭理由** | 台账里躺着没人管的"已完成" |

长期责任还必须写 `next_review_at` 或 `close_reason`，否则 Registry 里永远是"正在跟踪"。
另一条约束：回显锚点与同页面多个信号**不能互相充当独立佐证**——它们来自同一个不可信页面。

## 4 失败恢复矩阵（用户要求逐项验证）

| 场景 | 检测 | 处理 |
|---|---|---|
| 发送成功但页面未刷新 | 输入框仍含 marker | 重新读取会话，必要时刷新一次再判 |
| 发送超时但实际已发出 | 只读搜到 marker | 转 WAITING，不重发 |
| 长回复尚未完成 | 三重判据未满足 | 继续等，超时转 WAITING-expired |
| 错误 Dot / 错误账户 | URL 中 dot_id/chat_id 不匹配 | 立即停止，`wrong_dot` |
| 浏览器登录失效 | 出现登录页/提示 | `login_required`，交用户 |
| DOM / UI 改版 | 输入框或发送键找不到 | `composer_not_found`，停，不改用坐标盲点 |
| 多任务并发 | 拿不到锁 | `NEEDS_USER`，不排队强写 |
| 用户手动接管 | 检测到输入框有非本方内容 | 放弃本回合，`NEEDS_USER` |
| Dot 任务暂停 | 活动流无新增 + 定时任务被关 | 记 `dot_idle`，不催、不重发 |
| Dot 请求用户决策 | 回复含决策请求 | `RECORDED` + 生成用户待决项 |
| Activity 与本地状态不一致 | `observed_state != local_mirror` | 标 `drift`，以观察到为准，提示用户 |

## 5 幂等与审计

- `request_id` 唯一；同一 id 的 ingest 重复调用幂等（第二次只返回既有记录）。
- 每次状态迁移写一条事件：`{at, from, to, by, evidence, note}`，只增不改。
- 截图与 `read_text` 全文作为证据登记（SHA-256），收口时可复核。
- 状态机**不参与 G1–G3**；它只回答"这条消息现在到底怎么样了"。
