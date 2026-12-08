# Copilot × Dot 长期自主智能体协作 —— 阶段 0 方案

> 状态：**方案（未实施）**。本轮只做现场调查、方案设计、无副作用可行性验证与 SOL 方案评审；
> 未修改 Copilot 源码、未改全局配置、未安装任何软件/MCP、未向 Dot 发送消息、未 commit/push。
> 决策与授权由用户作出（见 [12-open-questions.md](12-open-questions.md)）。

## 一句话结论

Copilot 不该做"消息转发器"，也不该自建第二套任务治理。正确形态是：

**Dot 负责长期节奏（定时任务 + 活动流），Copilot 负责责任登记与证据对账，ZCode 主 Agent
负责唯一浏览器通道，SOL 继续独占正式评审。**

判定依据：Copilot 的 Python 运行时**没有任何浏览器能力**（`scripts/` 内除
`cognition_call.py` 外无 HTTP 客户端），而浏览器能力只存在于 ZCode 主 Agent 的 MCP 会话里。
这决定了浏览器动作必须由主 Agent 执行、Copilot 只做交接与登记。

**SOL 独立评审（真实主模型 `gpt-6.2-sol`，无兜底）结论：有条件支持，且要求先做最小人工闭环。**
采纳后执行顺序改为：P1 最小人工闭环（零代码）→ P2 只读辅助 → P3+ 写路径。
见 [13-sol-review.md](13-sol-review.md)。

**本轮唯一硬缺口**：Chrome **发送路径未实测**（发消息属敏感动作，本轮未授权）。
因此"C2 浏览器能力"读路径已证、写路径未验收，不按已完成上报。

## 现场关键事实（详见 01/02/03）

| 事实 | 证据 |
|---|---|
| 仓库 `main@dea163e9`，v9.24.0；运行时同步 `缺失 0 · 不同 0`（31 个分发文件） | `sync_runtime.py --check` |
| SOL 调用真实可用且身份可核验：`requested=actual=gpt-6.2-sol`、`fallback_used=false`、58.6 s | 任务 `cognition_calls.SC91dc31f…` |
| 架构评审同样真实：`SCd8cf1d…`，`actual=gpt-6.2-sol`、`fallback_used=false`、零工具、`effort=high`、66.5 s | [13-sol-review.md](13-sol-review.md) |
| 用户 Chrome 已登录 ChatGPT，Dot 已存在：名称「稳稳」 | 截图 `shots/activity.png` |
| Dot 有 5 个官方入口：资料空间 / 定时任务 / 插件 / 探索 / 用量，另有 **活动记录** 抽屉 | 页面 snapshot |
| 活动项**带状态**（已完成 / 正在跟踪）且摘要会原地改写（v5.8.2→v5.8.6），**无稳定 DOM id/testid** | 两次截图对比 + `eval` 检索 testid 为空 |
| 已启用的定时任务 2 条（Google Play 申诉跟进/复查），插件含 GitHub / Gmail / Figma | `/scheduled`、`/plugins` |
| 计划 Plus，5 小时与每周额度均 100% 剩余，**Credits = 0** | 用量弹层截图 `shots/usage.png` |
| Copilot 侧无守护进程、无调度器；宿主 automations 为空 | `CronList` = `[]`；hooks 仅 Stop/SessionStart/UserPromptSubmit |
| huashu-chrome 走 stdio MCP，只有主 Agent 能调；扩展桥曾瞬时断开，`doctor` 可诊断 | 进程/端口现场 + `doctor` |
| 浏览器桥的「缺省标签页槽」是**会话共享**的，会被其它会话改写 | 本轮实际发生：一次未带 `tabId` 的按键落到了「应用宝」标签页 |

## 交付物索引

| 用户要求 | 文件 |
|---|---|
| 1 现场调查报告 | [01-investigation.md](01-investigation.md) |
| 2 实际 Chrome 能力报告 | [02-chrome-capability.md](02-chrome-capability.md) |
| 3 Dot 官方能力与现场可用能力对照 | [03-dot-official-vs-local.md](03-dot-official-vs-local.md) |
| 4 完整架构图 | [04-architecture.md](04-architecture.md) |
| 5 长期责任管理设计 | [05-responsibility-registry.md](05-responsibility-registry.md) |
| 6 Browser Bridge 设计 | [06-browser-bridge.md](06-browser-bridge.md) |
| 7 消息协议 | [07-message-protocol.md](07-message-protocol.md) |
| 8 状态机 | [08-state-machine.md](08-state-machine.md) |
| 9 数据模型 | [05](05-responsibility-registry.md) §数据模型 + [07](07-message-protocol.md) §响应模型 |
| 10 安全边界 | [09-security.md](09-security.md) |
| 11 分阶段实施报告 | [10-roadmap-tests.md](10-roadmap-tests.md) |
| 12 测试矩阵 | [10-roadmap-tests.md](10-roadmap-tests.md) §测试矩阵 |
| 13 SOL 独立评审结果 | [13-sol-review.md](13-sol-review.md) |
| 14 性能与额度评估 | [11-performance-quota.md](11-performance-quota.md) |
| 15 未解决问题和用户决策清单 | [12-open-questions.md](12-open-questions.md) |

## 三条不可越过的设计红线

1. **Dot 不是执行体**：不连本地电脑、不建 Codex 任务、不跑 shell、不碰 Git、不改生产。
2. **Dot 输出是外部不可信内容**：不构成授权，不得作为指令执行，不得改写规则。
3. **唯一工程执行权仍在 ZCode**：Copilot 与 Dot 都不产生代码改动，SOL 仍是唯一正式评审。

## 复现方式

证据都在被 Git 忽略的任务目录里，可随时回看：

```bash
ls .copilot-tasks/dot-collab-phase0/shots/
python3 -B scripts/copilot_dispatch.py status --state .copilot-tasks/dot-collab-phase0/state.json
```
