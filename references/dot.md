# Dot 长期协作层（v9.27.0）

外部长期 Agent **Dot** 的治理运行时。Copilot 只做本地确定性治理与文件交接：
Python 侧不联网、不启动浏览器、不调用模型；Chrome 动作由 ZCode 主 Agent 用
`mcp__huashu-chrome__*` 执行，再把结果信封写回。Dot 的输出一律按**不可信外部内容**处理。

## 1 边界

| 能做 | 不能做 |
|---|---|
| 记录责任、观察、通知、调度决策、请求与结果信封 | 代替 SOL 做正式评审 |
| 对出站文本做敏感扫描，对入站文本做不可信标记 | 执行 Dot 返回的 Shell 命令或改授权规则 |
| 单次发送许可、租约、SEND_UNKNOWN 对账 | 直接操作本地工程、Git、生产配置 |
| 把已验证工程事实整理成 UPDATE | 把“发送成功”当成“Dot 已更新记忆” |

入站文本只标注 `inbound_flags`（`ignore_rules` / `command_exec` /
`authorization_change` 等），不执行、不自动采纳。命中即通知 `CRITICAL`。

## 2 数据布局

全部在 `<workspace>/.copilot-tasks/.dot/`（Git 忽略，跨任务共享）：

```
registry.json                v2 责任注册表
registry.v1.json             v1 只读迁移来源（存在时保留原字节）
observations.jsonl           追加式 Activity 观察
notifications.jsonl          通知（有界指纹去重）
notifications-index.json     去重指纹环（≤1000）
activity/requests|results/   AR-*.json 观察请求/结果
activity/checkpoint.json     同步断点（成功后才推进）
bridge/requests/DRQ-*.json   请求信封与单次发送许可
bridge/results/              主 Agent 写回的结果信封
bridge/queue.json            本地优先级队列
bridge/authorizations.json   后台发送授权记录
dispatch/records/            调度决策记录
updates/UP-*.json            工程结果 UPDATE
locks/<profile>__<tab>.lock  租约 + 短临界区 flock
```

## 3 责任与三层状态

九态：`PROPOSED` `ASSIGNED` `ACTIVE` `WAITING` `UPDATE_READY` `PAUSED`
`COMPLETED` `CANCELLED` `UNKNOWN`。终态 `COMPLETED`/`CANCELLED` 不再复用。

三层状态**分开存储、禁止互相写回**：

- `observed_status`：Activity 上直接看到的文案映射（可 `UNKNOWN`）；
- `mirrored_status`：只由 `reconcile` 在证据一致时镜像；
- `dot_state`：Dot 明确自述时记录，默认 `UNKNOWN`，写入必须带 `reference`。

`next_review_at` 是定期同步的唯一依据；只有 ACTIVE（或显式刷新时的
WAITING/UPDATE_READY）才产生 Activity 请求。

## 4 Activity 观察

12 字段观察见 `docs/DOT-COLLABORATION.md` §6。实现要点：

- 日期+标题只作匹配提示（`match_key`），摘要不进身份；标题变化不自动判新责任。
- `confidence`：有外部稳定引用 → `observed`；仅面板 + 候选 → `candidate`；
  无候选 → `unknown`。候选匹配**不修改责任状态**，只有唯一精确候选才写
  `observed_status`。
- `change_type`：`new` / `title_changed` / `summary_changed` / `status_changed` /
  `reverted` / `unknown`。A→B→A 记 `reverted` 新版本；去重只与紧邻上一条比较。
- 通知级别 `INFO` / `PROGRESS` / `ACTION_REQUIRED` / `DECISION_REQUIRED` /
  `CRITICAL`；去重键 `sha256(level|rid|event_type|content_hash)`。
- `ingest` 幂等（`result_id`），身份/`tab_id` 不符拒绝；失败不推进 checkpoint。
- 读不到或结构变化：`confidence=unknown` + INFO，不猜、不改责任。

## 5 Chrome Bridge

状态机：

```
PREPARED → SENT → WAITING → RECEIVED → RECORDED → DISPOSED
     ↘ SEND_UNKNOWN ↗            ↘ FAILED / NEEDS_USER / PAUSED
```

不可逆约束：

1. **单次发送许可** `single_send_permit` 在点击前消耗（`bridge-permit`），
   并发下只有一个进程成功；失败不会复位。
2. `PAUSED` 不能回到 `PREPARED`；许可已消耗时 resume 落 `SEND_UNKNOWN`。
3. `SEND_UNKNOWN` 永不重发，只做只读对账：`conversation_found` 需唯一且
   `submitted=True` + 匹配的 `message_sha256` → `WAITING`；`not_found`/`ambiguous`
   → `NEEDS_USER`。任何路径 `resent=False`。
4. `intent_hash` 只哈希规范化正文（不含 marker/request_id），同意图重复
   prepare 返回原请求，防止换 ID 绕过去重。
5. 六类错误：`PLATFORM`（唯一可重试）/ `QUOTA` / `POLICY` / `AUTH` /
   `CONCURRENCY` / `UNKNOWN`；`PLATFORM` 也只标记 `retryable`，不自动重试。
6. 长回复必须同时满足：文件 + SHA-256 + 长度、稳定读窗口与最小读数、停止键
   消失、无输入中状态、marker 匹配、最小字数、截断启发、结束标记、无重复段落、
   必需章节齐全。任一不满足拒绝，且不推进状态。

租约：键 `profile + controlled tabId`；flock 只保护短临界区。`write_in_flight`
期间心跳新鲜一律冲突；心跳过期也需显式 `break_stale_write=True` **且**
`old_executor_confirmed_stopped=True`（人工已核实旧执行者及其排队动作均已停止）
才能接管，否则退出码 3（`DotNeedsUser`）。心跳新鲜度按租约**自身**的 TTL 判断。

已知残留风险（已在文档声明）：浏览器不识别本地租约，过期接管只能防“新执行者
抢写”，不能阻止旧执行者已发出的在途点击；两个标志只是把“人工核实”变成必须
显式声明的事实，不提供技术保证。未确认前只允许只读对账（不抢占写租约）。

## 6 UPDATE（工程结果反馈）

只允许带证据的已验证事实，七类彼此不可替代：`modified` `built` `tested`
`device_verified` `committed` `pushed` `released`。每个 fact 必须
`evidence_refs`，且 `project`/`version` 与 UPDATE 一致。

投递逐级推进：`DRAFT → SENT → RECEIVED → ACKNOWLEDGED → CONTEXT_UPDATED`。

- `SENT` 必须绑定 Bridge `request_id`；
- `RECEIVED` 必须有回复证据；
- `ACKNOWLEDGED` 必须引述 ≥3 项关键事实 + 说明；
- `CONTEXT_UPDATED` 必须有独立可复读的原生持久变化（Dot 自述只能到 ACK）。
- `sync_from_bridge` 只推进 SENT/RECEIVED，绝不推断 ACK。

## 7 调度

`OFF` / `EXPLICIT` / `AUTO`。决策记录九字段：`task_id` `task_kind` `risk`
`complexity` `purpose` `decision` `reason` `signals` `created_at`。

- 正式评审用途（`sol_required`）一律拒绝：Dot 不替代 SOL。
- 敏感内容、未声明任务类型、复杂度过低或高风险的实现/验证缺口 → 不调用。
- AUTO 只生成建议；后台发送需要独立授权记录（责任 + dot/chat + 载荷 SHA +
  到期时间），且默认 `background-draft-only` 不可发送。AUTO 永不授权后台发送。

## 8 文件交接口径

1. `bridge-prepare` 生成不可变请求（含 marker、正文 SHA、许可）。
2. 主 Agent 获取租约 → `bridge-permit` → 在指定 `profile`/`tabId` 校验
   Dot 身份（dot_id/chat_id）。
3. 点击发送 → 写结果信封 `bridge/results/`（`state`、`message.sha256`、
   `seen_self`、`observed_*`、`tab_id`、`profile`；失败带 `error`）。
4. `bridge-ingest --result-file` 校验身份与哈希后推进；不一致拒绝。
5. 长回复先落文件（Blob→objectURL→fetch binary→savePath），再做稳定读校验。
6. 每步结束 `bridge-clear-write` 或 `lease-release`；异常路径先记录再释放。

## 9 命令入口

`python3 -B scripts/dot_control.py --root <workspace> <group>-<cmd>`

| 组 | 命令 |
|---|---|
| registry | `init` `create` `list` `show` `update` `transition` `reconcile` `status` |
| observe | `due` `request` `ingest` `list` `notifications` `checkpoint` |
| bridge | `prepare` `authorize` `show` `list` `permit` `clear-write` `ingest` `reconcile` `record` `dispose` `pause` `resume` |
| dispatch | `decide` `mode` `records` `authorize-background` `revoke-background` `check-background` |
| update | `build` `show` `list` `delivery` `sync` |
| lease | `status` `acquire` `heartbeat` `release` |
| 其他 | `queue-add` `queue-next` `queue-update` `queue-list` `status` `doctor` |

退出码：0 成功；2 业务/参数错误；3 需要人工；4 并发/幂等冲突。

## 10 测试边界

- 单测与 CLI 并发用真实子进程抢同一文件（许可、租约），不是函数级假并发；
- 断连/SEND_UNKNOWN 只用本地故障注入，不发业务消息；
- **真实 GUI 验收不可由 mock 替代**：Activity 读取、短消息、长回复、锁冲突、身份
  错配、人工接管必须在真实 Chrome + 真实 Dot 会话上执行，并保存证据；
- 测试不得产生重复业务消息：任何“可能已发送”的路径只允许对账。

## 11 已知限制

- Activity 项无稳定 DOM id；标题/摘要变化只能靠启发式与人工确认。
- 心跳过期的写租约会让后续写失败关闭，需人工 `break_stale_write`。
- 长回复判定是启发式（重复段落、章节、结束标记），不保证语义完整。
- 渲染文本会丢失 Markdown 标记：请求里写 `## 一、目标理解`，DOM `innerText`
  只剩 `一、目标理解`。`verify_reply` 对章节名同时接受带/不带 `#` 前缀，但若
  正文里本就重复出现同一标题文字，仍可能误判为章节存在。
- 段落分隔在编辑器和消息行里表现不同：composer（`div.ProseMirror`）每行是一个
  `<p>`，`innerText` 序列化为 `\n\n`；发出的消息行 `innerText` 是单 `\n`。发送
  前核对 composer 应先把 `\n\n` 归一为 `\n` 再与准备文本逐字符比对（本次真实
  GUI 实测归一后完全一致），正文 SHA 仍按准备文本计算。
- 发出的消息行会按 Markdown 渲染：`- ` 列表前缀与 `---` 分隔线不进入 `innerText`
  （本次 UPDATE 实测共少 17 个字符），但正文其余字符与点击前 composer 一致。因此
  SENT 证据应记录「点击前 composer 逐字符一致 + 发送后行渲染差异说明」，不能把
  渲染后文本的 SHA 当成投递内容 SHA；准备文本的 SHA 仍是权威摘要。
- 同一浏览器标签页是真串行资源；多任务只能排队，不能并行写。

## 12 推进循环（progress，v9.27.0）

`scripts/dot_progress.py` 把 Dot 接进任务生命周期。它只读写本地治理元数据与信封，
不联网、不操作浏览器、不调用模型；Chrome 动作仍由主 Agent 执行。

```
PARTIAL → GUIDANCE 草稿 → 独立校验建议 → 本地下一步任务 → ZCode 执行
        → progress-round（结果+证据+UPDATE）→ 重新求值 → 下一轮
PASS    → POST_PASS_REVIEW → 本地裁定必须修复 → progress-delivery（绑定候选的交付指令）
        → progress-deliver（按分别授权执行 commit/push）→ G1–G3 收口
```

- **单一事实来源**：任务阶段、条件与证据始终来自 `governance.evaluate` / `state.json`；
  `progress/<task_id>.json` 只记录轮次、建议、下一步任务与交付计划。`progress-round`
  不写任务状态，条件核销仍走 `copilot_dispatch.py criterion`。
- **幂等与并发**：`round_key` 由 task_id + gap_id + 材料摘要 + stage 派生，请求 id 由
  round_key 派生，`dedupe_key` 覆盖终态请求；认领与建请求在同一 `flock` 临界区内完成。
  崩溃后重入按 `round_key` / bridge `dedupe_key` 对账，不重复外发。
- **咨询闸门**：CLOSED/BLOCKED/PASS、无可行动缺口、已有活跃请求、同缺口族达 3 次、
  建议未处置、行动未完成、材料摘要未变，都不新建请求；连续 2 轮无进展进入
  `REPLAN_REQUIRED`，由用户决定换路径。
- **迟到回复**：回复只对请求时的材料负责。现场材料摘要已变化时，`progress-guidance`
  拒绝直接处置（`DotNeedsUser`），必须先用 `--confirm-stale` 连同理由登记“仍适用于当前
  现场”，不自动套用到新现场、不重启已解决事项。处置前另查缺口是否仍开放：原缺口已关闭
  或已换缺口时（相位不再是 PARTIAL 或缺口族已变），回复只留档
  （`disposition=parked_gap_closed`），不派发、不重启已解决事项，无论是否 `--confirm-stale`。
- **独立校验**：GUIDANCE 10 章节（状态判断/根因/为何未解决/优先级/实施建议/修改范围/
  验收/风险回退/是否需用户决策/更简单方案）必须完整；`accepted|modified` 必须给出
  证据 id 或 ≥20 字现场核查说明；建议中的授权动作只标注、不执行；生成的任务包含
  目标、当前证据、缺口、完成条件、授权范围、禁止事项、测试与报告要求。
- **PASS 后处理**：`POST_PASS_REVIEW` 解析目标完成度/遗漏风险/必须修复/可选优化/Git
  建议；必须修复逐条裁定 `confirmed|out_of_scope|unverified|discharged`，confirmed
  阻止收口并要求回到状态机，unverified 未补证同样阻止交付，discharged 记录“核实后
  不成立”并需证据或 ≥20 字现场说明；可选优化用 `accepted|declined` 处置（不门禁）。
- **交付指令绑定候选**：`progress-delivery` 生成任务确认文件、不提交清单、逐路径暂存
  命令、push 目标与远端核验、分支清理安全判定，并记录候选
  `{verification_digest, git_head, git_branch, files_digest, file_identities}`。
  `file_identities` 是计划时冻结的逐路径 blob+模式，执行提交时按冻结值核对，避免“检查后
  两端一起变化”。候选文件内容、最终验证摘要、分支或 HEAD 实质变化后旧指令失效
  （`STALE`），必须重新生成；`commit/push` 初始恒为 `NOT_AUTHORIZED` 且 `executed=false`。
- **交付执行分别授权**：`progress-deliver` 当且仅当 `--authorized-by user` 且记录
  ≥8 字授权说明时才执行，且 commit 与 push 各自独立校验：commit 只按
  `task_confirmed` 明确路径 `git add -- <path>`，暂存区必须先为空（任何预暂存内容、含本
  任务路径都拒绝，读取失败也拒绝），父提交必须等于计划冻结的候选 HEAD，提交后核对实际
  变更路径集合与逐路径 blob/模式，核对失败如实记录已产生的提交（`COMMIT_BLOCKED`）；
  push 必须同时给出 `--repo/--branch/--scope`，`--scope` 不得是 `*`/`all` 且必须包含
  实际分支名，只把**已验收提交 SHA** 推到精确 `refs/heads/<branch>`（不用可变
  `branch:branch`），HEAD 必须等于该提交，remote 的 fetch/push URL 必须一致且与计划记录
  一致。授权记录写明 `source: caller-declared`（主代理依据用户指令声明，不是凭据或密码学
  证明）。未授权只返回指令；分支保护拒绝推送 → `PUSH_BLOCKED` 并保持停止（`--force`/
  建 PR 均不做，除非用户显式确认保护已变化才重试一次）；push 先落盘意图再执行，命令自身
  超时/中断或推送成功但远端核验失败 → `PUSH_UNVERIFIED`，重入时只 `ls-remote` 对账、
  不重推（同候选已核验推送也不重推；远端分支指向别的提交记 `remote_verify=mismatch`，
  同样只记录分歧、不自动重推）；同一候选重入且 HEAD 就是上次提交时复用该提交、不重复提交；
  commit 授权记录绑定工作区真实路径、候选分支与冻结基线 HEAD。重新生成同一候选的计划不清除
  既有交付事实。交付记录只写推进循环台账（`copilot-dot-delivery-exec/v1`），不改写
  `state.json`、不回退工程 PASS，也不把“生成指令”写成“已推送”。
- **BLOCKED 单次提醒**：阻塞记录原因/证据/已试路径/推荐解法/所需决定；通知事实按**单个
  阻塞**的稳定 key（block_id + 归一化 reason/needs + scope + work_items）记账，整组摘要
  只作兼容字段——一个阻塞退出/加入不会让其余阻塞被重复提醒，展示顺序不影响判定；只有
  新出现的阻塞才打扰，重入返回 `blocked_unchanged`；解除时清空记录。只有缺授权/业务决策/
  资源/真实外部限制且无安全替代才 BLOCKED，局部阻塞不冻结其余已授权工作。
- **审查与材料绑定**：证据/条件变化后旧审查立即失效，`drive` 作废旧请求绑定（清
  `request_id`、`must_fix`、`delivery_plan`）并生成新请求，`progress-post-pass` 拒绝把
  旧回复重新解析到新证据；不存在“解析旧回复即可让过期审查重新生效”的路径。唯一例外是
  标记为 `review_artifact` 的审查自身记录（见下条）。
- **证据要用冻结副本**：`progress/<task_id>.json`、`bridge/requests/*.json` 等治理元数据
  会随每轮推进变化，直接把活文件登记为证据会在下一次推进后触发 `evidence_tampered`
  （G2 失败关闭）。要引用这类现场，先复制到任务 `evidence/` 目录再登记文件证据，或
  登记为一次性文本证据；同一路径的内容一旦变化就重登新 id 并重新核销条件，不改写旧引用。
- **审查产物不参与材料绑定**：`POST_PASS_REVIEW` 自己的请求/回复记录（`review_artifact`）
  是自指证据——它们证明“审查确实发生过”，不是工作进展。登记时用
  `evidence --add --review-artifact`（批次条目同名字段）；它们照常受 G2 校验、出现在证据台账，
  但不进入 `materials_digest` / `progress_digest`，也不出现在下一次审查请求的材料清单里。
  不这样做的话，登记审查证据本身就会把刚完成的审查判成“材料已变化”，交付计划永远生成不了。
- **命令**：`progress-init`、`progress-advance`、`progress-guidance`、`progress-round`、
  `progress-post-pass`、`progress-post-pass-skip`、`progress-adjudicate`、
  `progress-delivery`、`progress-deliver`、`progress-status`、`progress-continuation`。
  `drive` 在启用循环的任务上自动调用 advance（后台只建草稿）。
