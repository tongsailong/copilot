# 01 现场调查报告

调查时间：2026-12-07（CST）。全部结论来自现场命令、真实浏览器页面与任务状态，不引用历史报告。
凡未能观察到的，明确标 `UNKNOWN`。

## 1 Copilot 侧

| 项目 | 实测值 |
|---|---|
| 仓库 | `/media/vdb/projects/copilot`，`main@dea163e91c3c`，工作区 clean |
| 版本 | `SKILL.md` = v9.24.0 |
| 运行时 | `~/.zcode/skills/copilot` = v9.24.0，分发 31 文件，`缺失 0 · 不同 0` |
| 运行时多出文件 | `docs/CONTEXT-ENGINE.md`、`docs/DECISIONS.md`、`hm.txt`（未受管理，默认保留） |
| 状态机 | `RUNNING / PARTIAL / PASS / BLOCKED / CLOSED`；证据绑定 SHA-256；G1–G3 fail-closed |
| 认知入口 | `cognition-consult` / `cognition-plan` / `cognition-review`（零工具、单轮、advisory） |
| 网络能力 | **只有 `cognition_call.py` 有 HTTP 客户端**；`governance.py`/`copilot_dispatch.py`/`host_records.py`/`efficiency_report.py` 仅 `urllib.parse` 等文本工具 |
| 守护进程/调度 | **无**。只有 Stop / SessionStart / UserPromptSubmit 三个钩子；宿主 `CronList` 返回空 |
| 并发控制 | 认知调用共用 `.cognition.lock`；任务用 `claims` 短租约避免重复领取 |

**直接推论（架构约束）**：Copilot 的 Python 进程不可能自己打开浏览器、读页面或发消息。
任何"Copilot 直接操控 Dot"的设计都要求把 Chrome 客户端塞进 Copilot 运行时——这不仅与现有
"活动脚本不读 Provider 配置/凭据"的边界冲突，也会让治理层变成浏览器运维层。**否决**。

## 2 SOL 调用链与身份核验

- 通道：本机 CPA `127.0.0.1:8317`（`cli-proxy-api` 进程监听，现场 `ss -lntp` 可见）。
- 模型常量只在 `cognition_call.py` 定义：默认 `gpt-6.2-sol`，`gpt-6.2-astra` 显式可选且是唯一一次兜底。
- 身份核验是**硬门**：上游回显 `model` / `reasoning.effort` / `reasoning.mode` 不一致即拒绝消费（退出码 9）。
- 本轮实测（A 窗口义务 SO1）：`requested_model=gpt-6.2-sol`、`actual_model=gpt-6.2-sol`、
  `fallback_used=false`、`primary_model_confirmed=true`、`status=completed`、`latency_ms=58616`。
  → **真实主模型，不是兜底。** 这条也是评审优化强制义务的核销依据。

## 3 浏览器侧（详见 02）

- `huashu-chrome` = stdio MCP（`node .../cli.js mcp --client zcode`），桥进程 pid 3640672 / 端口 8899，
  扩展 v1.3.1（npm 包 1.4.2，版本差只提示不阻断）。
- 本轮开始时 `status` 报 `NO_EXTENSION`（桥已等待 40 s），`huashu-chrome doctor` 显示扩展随后已在线
  （最近断开 16:47:47 → 最近连上 17:40:49）。**结论：扩展桥存在瞬时断连，必须有可诊断、可降级路径。**
- `computer-use-linux`（X11 + xdotool + AT-SPI）可用：`list_windows`/`screenshot` 正常；
  但 Chrome **未以 `--force-renderer-accessibility` 启动**，AT-SPI 只暴露窗口外壳，
  **拿不到 Web 内容无障碍树**。所以 GUI 路线只能"看像素 + 敲键点鼠标"，不能结构化读页面。

## 4 Dot 侧（真实 Chrome，只读观察）

- 页面：`https://chatgpt.com/dots/3a1caefadbd79943346c923213cd9d4a444453d18e4ea21ae3161de83f4e32b3~6b10ec78185c81958f88eb1c54257f4c`
- URL 结构：`dots/<dot_id>~<chat_id>`（`~` 分隔）；Dot 名称「稳稳」，有独立自定义指令。
- 顶部导航：首页 / **资料空间** `/space?tab=suggested` / **定时任务** `/scheduled` / **插件** `/plugins` /
  **探索**（能力浮层：项目·图像·健康·站点·地图·GPT·Figma·Codex）/ **用量**。
- Dot 会话右侧：**打开活动记录** 抽屉（"活动"），条目形如
  `标题 · <已完成|正在跟踪> · 摘要`，按星期分组。
- 观察到的实际能力：读取用户近期 ChatGPT 项目对话并主动给出跟进建议；对照 GitHub 核对 PR；
  创建并跟进定时任务（Google Play 申诉复查）；持有独立自定义指令与资料空间文件。
- 计划与额度：Plus；5 小时额度 100%、每周额度 100%、**Credits 0**。

## 5 数据来源合法性

| 来源 | 可用性 | 说明 |
|---|---|---|
| 用户原话/决策 | 可用 | 唯一权威，必须由用户给出 |
| 工作区工程事实（Git、测试、证据） | 可用 | 由 Copilot 登记、主 Agent 观察；Dot **不能**直接读本地磁盘 |
| GitHub 仓库 | 可用（间接） | Dot 已装 GitHub 插件；仓库为 Public，Dot 可自行核对（本轮已观察其引用 PR/commit） |
| Dot 自身活动/定时任务/资料空间 | 可用 | 只读观察面 |
| 友盟、应用市场后台、项目 DB | 需单独授权 | 不得假定 Dot 能读；也不得默认把账号材料交给 Dot |
| 本地 Chrome Cookie/凭据 | **禁止** | 不读、不导出、不传 |

## 6 未观察到 / UNKNOWN（不得猜测）

- Dot 是否有"云端电脑"或可连接本地电脑的入口：**未观察到**（导航与插件页均无此类入口）。
- Dot 的 Activity 是否有官方事件推送/Webhook：**未观察到**；只有页面读取。
- Dot 回复的字符上限与流式结束信号：**未实测**（本轮不发送消息）。
- 多标签/多会话同时操作同一 Dot 会话的行为：桥会提示但**不阻断**（见 02 §并发）。

## 7 本轮边界执行情况

未修改源码、未改全局配置、未安装、未发送消息、未 commit/push。唯一写入是：
`docs/proposals/dot-collaboration/`（设计文档）与 `.copilot-tasks/dot-collab-phase0/`（Git 忽略的治理元数据与截图）。
