# 06 Browser Bridge 设计

Bridge 只做三件事：**把请求交给浏览器、把结果交回治理层、把过程留成证据。**
不解释语义、不做决策、不重试、不持有登录态。

## 1 组成

| 组件 | 位置 | 职责 |
|---|---|---|
| `dot-bridge.py prepare` | Copilot | 生成 `dot-request.json`（含 request_id、消息体、校验字段） |
| 执行清单 | 主 Agent | 按请求文件逐步操作 Chrome，每步记结果 |
| `dot-result.json` | 主 Agent | 输出观察与结果（不含 Cookie/凭据） |
| `dot-bridge.py ingest` | Copilot | 校验 request_id/摘要/时间，登记台账与证据，推进状态机 |

运行时文件目录：`<workspace>/.copilot-tasks/.dot/inbox|outbox|active/`（Git 忽略）。

## 2 请求文件（`copilot-dot-request/v1`）

```json
{
  "schema": "copilot-dot-request/v1",
  "request_id": "DOT-20261207-0001",
  "op": "consult",
  "responsibility_id": "DR-001",
  "copilot_task_id": "dot-collab-phase0",
  "dot_ref": {"dot_id": "...", "chat_id": "...", "url": "https://chatgpt.com/dots/..."},
  "message": {
    "text": "...",
    "marker_line": "[DOTREQ:DOT-20261207-0001]",
    "sha256": "…"
  },
  "expected": {"max_wait_seconds": 180, "min_reply_chars": 40},
  "guards": {
    "forbid_secrets": true,
    "forbid_file_upload": true,
    "forbid_new_chat": true,
    "forbid_other_dots": true
  },
  "created_at": "2026-12-07T18:00:00+08:00"
}
```

要点：

- `marker_line` 是**唯一关联锚点**。页面没有 request_id 字段，只能把标记写进消息正文首行。
- `message.sha256` 覆盖 `marker_line + "\n" + text`，用于回填时核对"发出去的就是这个"。
- `guards` 是给主 Agent 的硬约束：不得上传文件、不得新开会话、不得切到别的 Dot。

## 3 执行清单（主 Agent 必须逐步留痕）

1. `tabs select <tabId>`（本会话固定标签页；**之后每条命令都带 tabId**）
2. 核对 `dot_id`/`chat_id` 与请求一致；不一致 → 停止，写 `wrong_dot`
3. `snapshot` 记录发送前尾部指纹：最后一条消息文本摘要 + 消息数量
4. 定位输入框 → 输入 `marker_line + "\n" + text`
5. 重新 `snapshot` 核对输入框内容 sha256 == `message.sha256`（发送前自检）
6. 点击「发送」（敏感控件；必须有本轮授权）
7. 轮询式**只读**观察（`read_text`），直到出现 marker 且其后新增 assistant 消息，或超时
8. 输出 `dot-result.json`
9. 不改动会话其它内容；不删除、不点赞、不重新生成

## 4 并发锁（必须自建）

浏览器工具本身**不互斥**（实测：缺省标签页槽会被其它会话改写）。但 **SOL 评审指出原设计的
锁粒度是错的**：`dot_id~chat_id` 锁保护不了跨会话共享的浏览器槽，也约束不了未参与加锁的会话。
因此锁必须跟随**实际共享资源**：

```
<workspace>/.copilot-tasks/.dot/locks/<browser-profile>~<controlled-tab>.lock
```

- 锁对象 = 浏览器 profile + 受控标签页（即真正被多个会话争用的东西），不是 Dot 会话。
- 同一 Dot 的读操作可并发；**写操作（输入/发送）必须在锁内**，且锁内第一步是**核对目标身份**
  （URL 中 `dot_id`/`chat_id` 必须与请求一致），不一致立即 `wrong_dot` 退出。
- 拿不到锁 → `NEEDS_USER`，**不排队、不强行写**。
- **长等待不占锁**：点击发送后即释放锁，再以只读方式轮询回复；避免长时间锁死别人的浏览器。
- 锁超时（默认 300 s）自动释放并记事件。
- marker 前缀只是关联锚点，**不能**把共享槽变成隔离通道（SOL 评审明确提示）。

## 5 结果文件（`copilot-dot-result/v1`）

```json
{
  "schema": "copilot-dot-result/v1",
  "request_id": "DOT-20261207-0001",
  "state": "RECEIVED",
  "observed": {
    "url": "https://chatgpt.com/dots/...",
    "dot_id": "...", "chat_id": "...",
    "message_count_before": 42, "message_count_after": 44,
    "marker_found": true,
    "reply": {"text": "...", "sha256": "...", "truncated": false, "completed": true},
    "activity_items": [{"key": "…", "day": "星期四", "title": "…", "status": "正在跟踪", "summary": "…"}]
  },
  "screenshots": ["shots/dot-20261207-0001.png"],
  "error": null,
  "observed_at": "2026-12-07T18:03:10+08:00",
  "agent": {"agent_id": "zcode-main", "session": "…"}
}
```

- `completed` 只表示**页面看起来已经稳定**（无加载态、有消息操作按钮），不表示质量合格。
- 回复过长时 `truncated=true` 并保存 `read_text` 全文到结果目录，不静默截断。
- 失败时 `state` 取 `FAILED / SEND_UNKNOWN / NEEDS_USER`，`error.error_class` 用固定枚举
  （`no_extension`、`wrong_dot`、`composer_not_found`、`send_blocked`、`timeout`、`lock_busy`、`login_required`）。

## 6 为什么不让主 Agent 自动重试

发送是**不可逆外部动作**。工具本身也明确规定：副作用控件结果不明时只做只读核验，不重放。
所以 Bridge 的策略是：**一次执行、一次对账、人工决定**。

## 7 降级路径

| 场景 | 处理 |
|---|---|
| 扩展桥断开且 `doctor` 不可恢复 | 只读改用 computer-use 截图（像素级），写操作转 `NEEDS_USER` |
| 页面改版导致选择器失效 | `composer_not_found` → 停止并报告，不猜坐标点击 |
| 登录失效 | `login_required` → 交用户扫码/登录，不代答 |
| 出现验证码 | 立即停止，交用户 |
| 同一 Dot 被人工接管 | `NEEDS_USER`，等用户结束后再同步 |
