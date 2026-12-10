# Dot 长期协作层（v10.3 口径；v9.28.1 见 §14）

外部长期 Agent **Dot** 的任务治理与文件交接层。Copilot 只做本地确定性记录与文件交接
（治理裁决归 Dot）；
Python 侧不联网、不启动浏览器、不调用模型；Chrome 动作由 ZCode 主 Agent 用
`mcp__huashu-chrome__*` 执行，再把结果信封写回。Dot 的输出一律按**不可信外部内容**处理。

## 1 边界

| 能做 | 不能做 |
|---|---|
| 记录责任、观察、通知、请求与结果信封（执行 Dot 的裁定） | 自行做 PASS/CLOSED、续跑或优先级裁决 |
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
config.json                  自动接管配置（Dot 身份/受控标签页/auto_loop/auto_send）
activity-events.jsonl        本地活动事件账本（≠ Dot 页面 Activity）
delivery/<task_id>.json      交付步骤机台账（十二步，逐项授权）
observations.jsonl           追加式 Activity 观察
notifications.jsonl          通知（有界指纹去重）
notifications-index.json     去重指纹环（≤1000）
activity/requests|results/   AR-*.json 观察请求/结果
activity/checkpoint.json     同步断点（成功后才推进）
bridge/requests/DRQ-*.json   请求信封与单次发送许可
bridge/results/              主 Agent 写回的结果信封
bridge/capture/              通信文本（sent/reply/final）任务作用域落地目录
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
   消失、无输入中状态、最小字数、截断启发、结束标记、无重复段落、
   必需章节齐全。任一不满足拒绝，且不推进状态。
7. **请求/回复身份绑定由回复内容独立推导（v9.30，F6）**：调用方的
   `marker_match` 只记录“抓到的是紧邻消息”，不单独构成绑定。新信封在契约里
   要求 Dot 在**回复第一行**回显 `[COPILOT-REQ:<request_id>]`（复用既有唯一
   标记），`verify_reply` 按首行位置核验，并拒收含**其他请求**请求标识或结束
   标记的回复（迟到/串台/复用回执）；旧信封无回显要求，仍按自身结束标记独立
   核验。接收/对账只使用**请求信封**的章节与结束标记，结果不能覆盖请求契约；
   绑定级别 `request-marker` > `end-marker` > `caller-only` 写入回复记录。
   绑定是请求归属核验，不是发送者身份认证。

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
5. 长回复先落**任务作用域文件**：`dot_capture.py serve`（一次性 loopback 接收端，写
   `<dot_root>/bridge/capture/`）或 `store`（已有文本），再做稳定读校验。**禁止**页面
   `Blob→objectURL→下载` 到浏览器默认下载目录（本机为桌面），**禁止**每次捕获新开空白
   标签；旧做法会随通信次数线性产生 `sent/reply/final` 文件与标签。
6. 每步结束 `bridge-clear-write` 或 `lease-release`；异常路径先记录再释放。

## 9 命令入口

`python3 -B scripts/dot_control.py --root <workspace> <group>-<cmd>`

| 组 | 命令 |
|---|---|
| registry | `init` `create` `list` `show` `update` `transition` `reconcile` `status` |
| observe | `due` `request` `ingest` `list` `notifications` `checkpoint` |
| bridge | `prepare` `authorize` `show` `list` `permit` `clear-write` `ingest` `reconcile` `reissue` `succeed` `supersede` `record` `dispose` `pause` `resume` |
| dispatch | `decide` `mode` `records` `authorize-background` `revoke-background` `check-background` |
| update | `build` `show` `list` `delivery` `sync` |
| lease | `status` `acquire` `heartbeat` `release` |
| 其他 | `queue-add` `queue-next` `queue-update` `queue-list` `status` `doctor` `tab-plan` |

捕获文本走独立入口 `scripts/dot_capture.py`（`serve` / `store` / `verify` / `prune`），
不并入 `dot_control.py`：它需要短时监听 loopback，而 `dot_control.py` 保持零网络表面。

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
PASS    → POST_PASS_REVIEW → Dot 裁定（必须修复/交付建议）→ progress-delivery（绑定候选）
        → progress-deliver（按分别授权执行 commit/push）→ Dot 裁定 CLOSED/PASS
        → closure --close --by dot --dot-request <id>（绑定回执）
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

## 13 自动接管、责任自动关联与活动账本（v9.28.0）

> 事实分层：**本地活动事件**（`activity-events.jsonl`，本机制）≠ **Dot 页面 Activity**
> （`observations.jsonl`，需真实读取页面）≠ **长期责任**（`registry.json`）。三类证据
> 互不冒充；“Bridge 已发送”“Dot 已回复”“责任已建立”“工程已交付”是不同事实。

### 13.1 自动接管配置

- `dot_control.py configure --workspace <ws> --dot-id --chat-id --tab-id [--auto-send]`
  写 `.dot/config.json`（`copilot-dot-config/v1`）。这是**用户显式动作**，不是后台授权；
  配置存在 = 该工作区启用自动接管，缺失 = 旧行为（必须 `progress-init`）。
- `progress-init` 成功后也会合并写入同一配置，后续新任务无需再手工 init。
- `copilot_auto._progress_enabled` 改看 `loop_enabled_for_state`：已初始化 **或**
  配置齐全且 `auto_loop=true`；已 CLOSED 任务永不自动启用。
- `auto_send` 默认 `false`：即便自动接管，请求仍是 `PREPARED` 草稿，`send_allowed=false`，
  必须由主代理前台确认 + 单次发送许可才发送。自动接管不改变发送前提。

### 13.2 责任自动创建/更新（C4）

- `dot_registry.upsert_task` 以 `task_ref.source_task_id` 为锚点：已存在则更新，不存在则
  用确定性 id `DRT-<8hex>` 创建；同一 Task ID 只可能有一条责任。
- 写入的 `task_ref` 含：`source_task_id`、任务名、目标、完成条件（含状态）、阶段、stage、
  下一步、责任/执行/复核/验收角色、授权边界、未完成条件、依赖（父任务）、阻塞、
  证据索引、最近 Activity、`updated_at`、最终交付状态。
- 生命周期映射：RUNNING/PARTIAL→ACTIVE，PASS→UPDATE_READY，BLOCKED→WAITING，
  CLOSED→COMPLETED（仅当 push 已执行且远端核验通过）否则 WAITING（缺授权/待决定）。
- 终态责任（COMPLETED/CANCELLED）不改写：新增工作走 continuation task，历史 CLOSED/PASS
  不重开。迁移不被状态机允许时如实返回原因，不强行改写。

### 13.3 活动事件账本（C5）

- `dot_events.append_event` 只记录**已发生**的动作；稳定键 = sha(类型, task_id, 责任,
  key, result, detail)，重复登记返回 `duplicate_event_key`，不制造第二条“已执行”。
- 覆盖类型：`HANDOFF_RECEIVED`、`RESPONSIBILITY_CREATED/UPDATED`、
  `POST_PASS_REVIEW_STARTED`、`GUIDANCE_ISSUED`、`ZCODE_EXECUTION_STARTED/REPORTED`、
  `COPILOT_REVIEW_COMPLETED`、`DELIVERY_STARTED/COMPLETED`、`BLOCKED`、
  `USER_DECISION_RECEIVED`。
- `HANDOFF_RECEIVED` 只在 Bridge 回复已吸收（RECEIVED/RECORDED/DISPOSED）时登记：
  这是“Dot 实际回复”的本地证据，**不是**“消息发送成功”。
- 每条事件落盘 `stage` 与 `external`，阶段不靠时间差推断：`handoff` / `responsibility` /
  `review` / `engineering` / `delivery` / `block` / `decision` 是固定映射（`STAGE_BY_TYPE`），
  传入不一致的阶段直接报错；`external` 只有 `HANDOFF_RECEIVED` 为真。
- 语义分工：`COPILOT_REVIEW_COMPLETED` 记的是**对 Dot 答复的处置**（GUIDANCE 决定 /
  POST_PASS 解析）；**对 ZCode 执行回报的复核**是 `progress_round` 的轮次记录本身
  （含已验证事实、solved/unresolved、`progressed`、阶段转移），由
  `ZCODE_EXECUTION_REPORTED` 事件携带其 `result=progressed|no_progress`。两者不合并、
  也不互相冒充。
- 查看：`dot_control.py activity --workspace <ws> --task-id <id> [--summary]`。

### 13.4 交接上下文（C1/C8）

- `build_guidance_body` / `_post_pass_materials` 每次都自带完整任务合同：
  Task ID、iteration、目标、完成条件与已完成/未完成、必须满足项、项目/Git 现场、最近
  ZCode 回报与变更文件、证据索引、逐项授权状态（commit/push/pr/merge/release/deploy）、
  认知义务、依赖/关联任务、下一步。Dot 不需要依赖历史记忆。
- `_build_next_action` 生成的 ZCode 续跑指令含 Task ID/iteration/依赖/未完成条件/
  认知义务/执行模式（ANALYZE/IMPLEMENT/DELIVERY 分开）/背景与未知项/交付回报要求。

### 13.5 Dispatcher 巡检（C7）

- `dot_control.py progress-dispatch --workspace <ws> [--task-id ...] [--foreground]`：
  只读扫描任务目录，对启用自动接管的未收口任务逐个 `progress-advance`，输出
  `rows`、`needs_send`（需要主代理前台发送的请求）、`needs_user`。
- 不做后台服务、不新增第二套调度：由 `drive` 或主代理按需调用，重复执行幂等；
  关闭浏览器/Python 不发送、不操作 Chrome。
- 跨会话恢复：责任台账 + 活动账本 + progress 台账三者都在磁盘上，新会话用
  `progress-dispatch` / `progress-status` / `activity` 即可恢复目标、下一步与等待原因。
- **能力边界（如实声明，不粉饰）**：本机制**没有无人值守的自动发送**。PASS/PARTIAL/
  BLOCKED 命中自动接管时，交接请求、责任 upsert、活动事件与 POST_PASS_REVIEW 请求是
  **自动生成**的；发送由**主代理在同一前台会话内自行执行**（`progress-advance
  --foreground` → `bridge-permit` → 点击 → `bridge-ingest`），不需要用户复制报告或手工
  调用 Dot，但要求会话在场：没有任何后台守护进程会在无人时发送（`auto_send` 默认
  `false`）。四层事实必须分开：**已生成 ≠ 已发送**，**已发送 ≠ Dot 已回复**，
  **Dot 已回复 ≠ 责任已建立**，**责任已建立 ≠ 工程已交付**。前台历史记录写的是
  “前台会话”，不是“用户已操作”。降级路径是 `progress-dispatch` 巡检（幂等、可跨会话）
  把待发请求排出来，由在场主代理逐条发送；平台能否在无人交互时自我唤醒，本机制不作任何
  假设，也不冒充。

### 13.6 BLOCKED 分类（C3）

`_classify_block` 按结构化字段确定性归入五类：`user-decision`、`authorization`、
`external-resource`、`technical-dead-end`、`insufficient-evidence`，随阻塞简报一起给出
原因、证据、已试路径、推荐解法、解除条件。分类只用于呈现与决策，不自动解除阻塞、
不扩大授权、不无限重试。

### 13.7 GitHub 交付步骤机（C10–C13）

`dot_delivery.py`（`delivery/` 台账，`copilot-dot-delivery-steps/v1`）固定十二步：

```
PREFLIGHT → AUTHORIZATION → COMMIT → PUSH_BRANCH → PULL_REQUEST →
CI_VERIFY → HEAD_BINDING → MERGEABILITY → MERGE → REMOTE_VERIFY →
CLEANUP → REPORT
```

- 每步先查授权（commit/push/pr/merge/delete_branch），再查前序顺序；缺授权停在边界，
  返回 `NeedsUser`，不执行。
- **Release/Deploy 单独授权**（C10）：`AUTHORIZATION` 的 `per_action` 覆盖
  commit/push/pr/merge/delete_branch/release/deploy 七项，并单列 `post_delivery`；
  `delivery-post --step RELEASE|DEPLOY` 是十二步之后的独立扩展，要求 `REPORT` 已 DONE、
  候选未变、且该动作自己有用户授权。适配器没有该能力时记 `UNAVAILABLE`，
  绝不声明“已发布/已部署”。
- **副作用对账**（C14）：`COMMIT` 前只读核对 HEAD 是否已是计划提交（标题相同 + 计划文件
  无待提交改动），命中记 `reconciled` 不重复提交；`PULL_REQUEST` 前按 head 分支只读查
  同一 PR，命中复用不重复创建；`MERGE` 前只读核对 PR 是否已合并，命中记 DONE 不再合并。
- `plan` 冻结候选（`git_head`/验收摘要/文件）；执行时可传 `acceptance`，不一致即
  拒绝（旧证据失效）。
- 不直推保护分支、不跳必需 CI、CI 为空视为未通过、PR Head 必须等于验收版本、
  未确认合并不清理分支、清理只删本任务分支、失败保留证据分支。
- 每步 `attempts` 有上限（MERGE 只有 1 次），达到上限转人工决定，不无限循环。
- `REPORT` 生成 `copilot-dot-delivery-package/v1`：原始目标、条件逐条结果、Copilot 审查、
  ZCode 报告、commit/push/PR/CI/merge/真实远端证据、清理结果、责任状态、Activity 时间线、
  `not_verified`、`chatgpt_return` 能力。`chatgpt_return` 默认 `NOT_AVAILABLE`，并给出
  可复核的渠道调查（`investigated`：配置里的渠道名未配置、Dot Activity 不是 ChatGPT 回执、
  ZCode 会话报告只能人工转交、新增 Provider/账户未授权）；没有正式回传接口时不虚构成功，
  也不把 Dot Activity 当 ChatGPT 已收到。
- 命令：`delivery-plan`、`delivery-authorize`、`delivery-step`、`delivery-post`、
  `delivery-status`、`delivery-report`。真实适配器 `GitCliAdapter` 只被显式调用时执行
  git/gh；隔离测试用注入的测试替身。Gitee 项目不套用本协议。

## 14 交接可靠性：两层授权、恢复与复核证据（v9.28.1）

本轮修复的失败形态：**业务授权已存在却仍被当成缺授权**、**点击后进程崩溃留下
`PREPARED + 许可已消费`**、**`SEND_UNKNOWN` 之后靠重发“解决”**、**Dot 回一段文字就算
复核完成**。以下规则由代码强制，不是提示词约定。

### 14.1 两层授权，互不替代

| 层 | 记录字段 | 作用 | 拒绝路径 |
|---|---|---|---|
| 业务授权 `business_authorization` | `schema/required/present/task_id/scope/source/decision_id/quote/authorized_at/expires_at/state` | 证明“用户批准了这件业务事” | 缺失 → `missing_business_authorization`；task 不符 → `business_authorization_task_mismatch`；过期/撤销 → 拒绝消耗许可（`DotNeedsUser`） |
| 传输许可 `single_send_permit` | `permit_id/issued_at/expires_at/state/consumed_at/consumed_by/consumed_from_state` | 证明“这一次点击被单独授权” | 未消费/已消费/已过期都拒绝再次发送 |

- `POST_PASS_REVIEW` **必须**有业务授权；`CONSULT`/`GUIDANCE` 不强制，但一旦记录了就
  按同一规则复核。
- 业务授权绑定**原始 Task ID**：显式传入其他 `task_id` 时原样保留并判为
  `task_id_mismatch`，绝不静默改绑到当前信封。
- 已批准的任务不再重复索取：`bridge.derive_business_authorization(state)` 从任务
  `intent` 与 `source=user` 的决定里确定性识别复核语义并给出 `decision_id`，
  `progress-business-auth` 把用户决定补登到既有 `PREPARED` 信封（未消耗许可才可补登）。
- 两层都不满足时**不发送**：`send_ready(request)` = `PREPARED` + `outbound.send_allowed`
  + 许可 `unused` 且未过期。`outbound.send_allowed` 只表示“信封获准发送”，不含许可状态。

### 14.2 许可生命周期

1. `bridge-prepare` 生成 `PREPARED`；前台策略下许可 `unused`，可带 `permit_ttl_s`。
2. `bridge-permit` 在校验业务授权与有效期后**原子消耗**，并发下只有一个进程成功；
   失败不复位（这是 at-most-once 的基础，不是 exactly-once）。
3. 点击后无论结果如何都不得复用该许可；`bridge-clear-write` 在“许可已消费 + `PREPARED`”
   时拒绝，必须先登记 `SENT`/`SEND_UNKNOWN` 或走对账。
4. 许可已消费的信封一律不再报告 `send_allowed`（`progress-advance`/`progress-dispatch`
   都用 `send_ready`），避免把“点击后崩溃”误当成“待发送”。

### 14.3 PAUSED：只能重建或对账，不能回退

- `PAUSED` **不可回 `PREPARED`**（全局不变量）。恢复按许可状态分两条：
  - 许可 `unused` 且无发送/回执记录 → `prepare_successor`：**新信封**继承
    `dedupe_key`/意图，旧信封 `DISPOSED(superseded)`；新许可 `unused`。前置必须显式给出
    `--no-send-evidence`（确认目标会话没有本方消息）与 `--target-reconfirmed`（目标未变），
    理由 ≥10 字。这不新建责任、不改历史。
  - 许可 `consumed` → `resume` 只能落 `SEND_UNKNOWN`（`basis.reason=permit_consumed`），
    随后只读对账；`prepare_successor` 拒绝“许可已消费”的暂停信封。
- 不可恢复时给显式终态：`bridge-supersede`（`DISPOSED(superseded)`，理由必填）或
  `NEEDS_USER`；不滞留 `PAUSED`。

### 14.4 SEND_UNKNOWN：只读对账 A/B/C

`bridge-reconcile` 永不发送（任何路径 `resent=False`）：

| 情况 | 判定 | 结果 |
|---|---|---|
| A 已送达 | `conversation_found` + `unique` + `submitted` + 会话原文匹配 | 补 `sent_proof` → `WAITING`；附有效回执则 `RECEIVED` |
| B 未送达 | `not_found` | 转 `NEEDS_USER`，**不是**“未送达”结论（可能迟到） |
| C 无法确认 | `ambiguous` | 保持 `SEND_UNKNOWN`，只累计 `reconcile_attempts` |

- 原文匹配四级（都要求真实会话原文，最后一级除外）：
  - `strict`：`normalize_message` 后相等；
  - `equivalence`：折叠全部空白后相等（编辑器/消息行段落差异）；
  - `rendered`：折叠 Markdown 渲染差异**再**折叠空白后相等（GUI 会话必然如此：`#`/`**`/
    表格分隔行/列表标记不会出现在回读文本里）。信封在 `prepare` 时预先算好
    `rendered_sha256`（`dot_store.render_message`），发送后按同一函数折叠会话原文比对，
    因此这一级**不需要**发送后再猜口径；命中记录 `proof_level=rendered` +
    `rendered_sha256`。
  - `claimed`：没有原文、只有调用方自报摘要且与信封严格相等。`POST_PASS_REVIEW` 不接受
    `claimed` 作为发送证明。
  - `rendered` 的证据上限如实声明：它证明“对话里那条消息在这些字符被渲染后与本信封一致”，
    **不能**证明 Markdown 标记本身被传输，也不能区分仅标记不同的两条消息；因此只用于
    “确认就是本信封这条”，不升级成 `strict`。
  - 新增的标记不会重复：`intent_hash`/`dedupe_key` 幂等。
- 情况 B 的唯一重发入口是 `bridge-reissue`：要求许可已消费、理由 ≥10 字、显式
  `--accept-redelivery-risk` 与 `--target-reconfirmed`、业务授权仍有效；旧许可进
  `permit_history`，新许可 `unused`，不新建信封/责任。查无消息**不等于**未送达，
  所以必须先有 `not_found` 或显式风险接受。
- 保证级别如实声明：**at-most-once**。不凭“许可已消费”推断送达，不凭发送函数返回
  推断 Dot 已收到，不用 Activity 普通条目冒充接收回执。

### 14.5 状态语义与证据

| 状态/事件 | 成立条件 | 不算证据 |
|---|---|---|
| `PREPARED` | 信封已建、未点击 | 起草完成 ≠ 可发送（还要两层授权） |
| `SENT` | 已消耗许可 **且** 有会话原文证明（`strict`/`equivalence`/`rendered`） | 函数返回、自报摘要（POST_PASS 不接受 `claimed`） |
| `SEND_UNKNOWN` | 许可已消费 + 保留现场截图 | 超时、断连 |
| `RECEIVED` | 回执通过稳定性/长度/SHA/章节/结束标记，且身份绑定由回复内容独立推导（首行请求标识或自身结束标记；含他请求绑定标记即拒收），不依赖调用方 `marker_match` 断言 | 只看到一条新消息；`backfill` 还必须有截图 |
| `REVIEW_STARTED` | `progress-post-pass` 的 `review_check` 判为 `verified` | 请求已创建、回执已收到 |
| `COPILOT_REVIEW_COMPLETED` | 复核结论已解析（verdict/must_fix 落盘） | Dot 回复了文字、章节齐全但没引用材料证据 |
| `HANDOFF_RECEIVED` | Bridge 回复已吸收（`RECEIVED`/`RECORDED`/`DISPOSED`） | 发送成功、Activity 条目 |

`review_check` 是确定性校验：回复必须在“实际检查的文件和证据/源码版本或 diff 摘要/
实际检查的测试证据/未能访问材料”里**引用材料内 ≥2 个真实路径 + 1 个文件或 diff 摘要
前缀 + 复述 ≥1 个材料内测试数字**，才判 `verified`；否则 `partial`/`not_verified`，
`progress-post-pass` 失败关闭，只能重新发起或显式 `progress-post-pass-skip`（用户接受不
做独立复核并记录理由）。

### 14.6 Dispatcher 只读恢复扫描与单推进者

- `bridge.scan_recovery(request)` 是纯函数：返回
  `{classification, recoverable, requires, command, permit_state, business_authorization...}`，
  分类包括 `send_outcome_unknown`（`PREPARED`+许可已消费+无结果）、
  `paused_resumable`（`PAUSED`+许可未消费+无证据）、`paused_needs_reconciliation`、
  `send_unknown`、`awaiting_reply`、`needs_business_authorization`、`needs_foreground`、
  `failed_after_click`、`terminal` 等；**只读**，不写文件、不发消息、不建队列项。
- `progress-dispatch` 把它并入每行 `recovery`，并汇总 `recoverable` / `reconciliation` /
  `blocked_recovery`；主代理据此决定 `bridge-succeed` / `bridge-reconcile` / 人工处理。
- 单推进者：`progress-advance` 的求值记账、`_advance_guidance` 的认领与建请求都在同一
  `flock` 临界区内**重读台账再写**（`_mutate_loop_locked`）。v9.28.1 修复了“锁外用旧副本
  回写”导致已发布轮次被覆盖、同一交接被两次报告为新建的竞态；并发下仍只有一个请求
  （`round_key` 幂等 + `dedupe_key` 覆盖终态）。
- 不新增第二套 Dispatcher、无高频轮询、无无人值守 GUI 点击。

### 14.7 GUI 发送取证与扩展重连（主 Agent 操作口径）

Python 侧从不碰浏览器；以下步骤由主 Agent 在显式 `profile` + `tabId` 上执行，**取证优先于
判断**：

1. **发送前**（`bridge-prepare` 之后、点发送之前）：把信封 `message.text` 写入本地文件，
   记录源文本 `sha256` 与 `rendered_sha256`（信封已预存），用于点击后核对。
2. **发送后立即取证**：会话气泡的 `innerText` 原文写文件，才是 `observed_text`；不要把
   composer（编辑器）里残留/清空后的文本当发送证据。若气泡文本读回与信封在
   `rendered` 口径下一致，才登记 `SENT`（`bridge-ingest` 附 `seen_self=true` 与
   `observed_text_path`）。
3. **从页面把长文本带回本地**：`fetch('http://127.0.0.1:...')` 会被 CSP/PNA 拦
   (`Failed to fetch`)，改用**表单 POST 导航**送到 `dot_capture.py serve` 的一次性接收端
   （`--max-captures`/`--idle-timeout` 到点退出，非常驻服务）；写盘后按页面侧 SHA 对照，
   表单把 `\n` 规范化成 `\r\n`，两侧统一 `dot_capture.normalize_text` 后再算 SHA。
   **不要** `Blob→objectURL→下载`（文件落桌面），也**不要** `target="_blank"` 每次开新标签：
   需要辅助窗口时用固定名字（如 `window.open(url, 'copilot-capture')`）复用同一个，用完关闭。
   不要用 base64 手工分块转写长回复——分块切在多字节字符/代理对边界上会**静默丢字**，
   长度对不上就等于没有证据。
4. **读回复**：不要一次 `eval` 等 30s+（React 重渲染会让节点 detached）；用 ≥3 次短读取，
   累计间隔 ≥30s，每次都算 `sha256` 与长度，**三次一致**才登记 `RECEIVED`
   （`verification_level=strict`），并核对 9 个 `POST_PASS_FIELDS` 章节与结束标记。
5. **回执上限**：`review_check=verified` 只证明“回复引用了材料内真实路径/摘要/测试数字”，
   不等于 Dot 逐项理解；`REVIEW_STARTED`/`COPILOT_REVIEW_COMPLETED` 的 detail 必须写这条。

**扩展桥断开时的恢复（huashu-chrome「重连」）**：`mcp__huashu-chrome__*` 报
`NO_EXTENSION`/桥断开时，恢复动作是**点击 Chrome 工具栏的 huashu-chrome 扩展图标 →
「重连」**。这一步需要前台窗口与用户在场，因此：

- 由用户本人点击，或经用户当轮明确同意后由主 Agent 用 computer use 点击；属**有人值守**
  的人工恢复动作，**不是** Copilot 运行时的无人值守能力。
- 不在无人值守循环里自动点击、不轮询、不新建第二套消息系统；重连后仍然按 Bridge 状态机
  从当前状态（`PAUSED`/`SEND_UNKNOWN`/`awaiting_reply`）只读恢复，禁止因“重连了”就重发。
- 重连不改变授权：断开期间的点击与恢复都受同一 `send_ready` 与许可规则约束。

### 14.8 单标签复用与捕获目录（v10.3，C11/C12）

**目标行为：一个稳定的 Dot 浏览器入口，持续复用，不随通信次数增加标签；正常收发不产生
桌面下载文件。**

浏览器侧：

1. 任何浏览器动作前先 `dot_control.py tab-plan --tabs-json <标签列表>`，按返回的 `action`
   执行：`reuse` 直接用 `tab_id`；`rebind` 先 `reconnect` 改绑；`ambiguous` 停下列出候选；
   `create` 才允许新建**恰好一个**标签并 `bind-session --confirm`。
2. 所有 `mcp__huashu-chrome__*` 调用**显式带 `tabId`**。省略 `tabId` 会用本会话自己的受控
   标签（每个 Agent 会话一个），子代理/新会话下等于新建标签——这是此前标签增长的直接原因。
3. 发送、接收、ACK、轮询、重试、对账、结果回传都复用同一标签；只读动作（`tabs list`、
   `eval`、`screenshot`）同样带 `tabId`，不要为“干净环境”重开页面。
4. 标签丢失或桥断开：先 `reconnect`/`bridge-rebind` 恢复原会话；会话确实不存在才新建。
5. 辅助捕获窗口用固定名字复用（`window.open(url, 'copilot-capture')`），用完关闭；
   不用 `target="_blank"`，不调用 `tabs new`。不关闭用户原有标签；只有**确认由本任务自动
   创建、且不再承载有效会话**的重复 Dot 标签，才按安全规则关闭。不改登录态/Cookie/
   书签等浏览器配置。

文件侧：

```bash
# 一次性接收端：写 <dot_root>/bridge/capture/，达到捕获数或空闲超时退出
python3 -B scripts/dot_capture.py --root <ws> serve --port <p> --max-captures 1 --idle-timeout 180
# 浏览器之外已拿到文本
python3 -B scripts/dot_capture.py --root <ws> store --request-id <id> --kind reply --text-file <f> [--sha256 <sha>]
# 规范化后比对页面侧 SHA
python3 -B scripts/dot_capture.py --root <ws> verify --file <f> --sha256 <sha>
# 只清理已 DISPOSED 且 SHA 与台账一致的捕获文件（默认只报告）
python3 -B scripts/dot_capture.py --root <ws> prune [--apply]
```

- 捕获文件是**运行时中间产物**，不是交付物；合同、状态与证据仍在任务存储。
- 保留规则：请求未 `DISPOSED` 时保留；`DISPOSED` 且 SHA 与台账一致后可由 `prune --apply`
  清理；SHA 不一致或台账缺失一律保留并报告。摘要按**正文类型绑定台账字段**：`sent` 只比
  发送摘要（`sha256`/`sha256_equivalent`/`rendered_sha256`），`reply` 只比回执摘要，
  `final`/`other` 没有台账摘要槽，一律保留——同请求其他类型正文的 SHA 恰好相同也不清理。
- 中断/超时/重试先查已有捕获文件（`verify`），不重复生成副本；清理不得先于证据持久化。
- 不修改浏览器全局下载设置来掩盖问题；桌面历史文件只核实来源后处理，不批量删除。

## 连接与往返命令（v10.0）

```bash
# 一次给出连接事实（身份、活动请求、可选任务阶段）；不触发认知、不碰浏览器
dot_control.py attach --workspace <ws> [--task-id <id> --state <state.json>]

# 准备信封 + 发送前核对清单；不消耗许可
dot_control.py bridge-open --kind UPDATE --task-id <id> --message-file <f> \
    --dot-id <dot> --chat-id <chat> --tab-id <tab> --section <标题>

# 点击前单独消耗单次许可（不可复位）
dot_control.py bridge-permit --id <request> --holder <token>

# 吸收结果信封（可多个文件，按顺序，任一被拒即停）
dot_control.py bridge-ingest --result-file sent.json --result-file received.json

# RECEIVED 入账并关闭；只走 RECEIVED→RECORDED→DISPOSED
dot_control.py bridge-close --id <request> --disposition accepted --note <说明>
```

`bridge-list` 默认紧凑（不打印正文），需要完整信封用 `--full` 或 `bridge-show`。
`attach` 只做本地预检：读 `config.json` 与本地请求目录（`--limit` 决定扫描窗口），
输出 `connection=local-precheck`、`browser_verified=false`——它不代表浏览器会话已
验证；`active_count` 与 `attention` 都是该窗口内的统计，不是全量台账。`attach` 只写
`.dot/session.json` 连接缓存：身份每次从 `config.json` 重读，缓存缺失、为空或损坏都
不影响连接，缓存写入失败也不阻断预检；缓存不是授权、身份或任务状态凭证。

## 15 会话重连与在途换标签（v10.1）

**问题**：`config.tab_id` 曾是静态手工值。标签关闭、浏览器重启或换到别的标签后，旧标签
消失，配置必须人工改；在途请求的合法回执也会因为 `tab_id` 不一致被 `wrong_tab` 拒收，
把“承载会话的标签变了”误判成“换了一个会话”。

**分离**：会话身份与标签定位是两件事。

- 身份只从 URL 解析：`chatgpt.com/dots/<dot_id>~<chat_id>`（`dot_link.parse_dot_url`，
  也接受 `chat.openai.com`、尾斜杠与 query）。标签 id 只是定位器，**永远不从观测结果里
  学新身份**。
- `reconnect --tabs-json <列表>`（或 `--tabs-file`，`--dry-run` 只看不改）：按 URL 身份
  唯一匹配时改写 `config.tab_id` 并追加 `link_history`（`from/to/url/identity/reason`）；
  0 个匹配 `not_found`、多个匹配 `ambiguous` 只报告、不改写；其他 Dot 会话进
  `other_sessions`。`attach --tabs-json` 会在输出里附带同一份 `link` 结果（预检失败只返回
  `{"status":"error",...}`，不影响连接事实）。
- `bridge-rebind --id <请求> --tab-id <新标签> --observed-url <会话URL> [--profile]`：只允许
  `PREPARED`/`SENT`/`WAITING`/`SEND_UNKNOWN`；状态、`permit_id`、`message.sha256`、
  `dot_identity` 全不变，**不重发、不重签许可**；只追加 `rebind_history`（含
  `identity_verified=true`、当时状态与许可状态）与 `browser.tab_id_history`，并写一条
  同名 history 事件。错会话（`wrong_dot`/`wrong_chat`）、错 profile、URL 无法解析、终态
  请求一律拒绝，原信封不动。
- **回执接受集合**：`dot_bridge.allowed_tab_ids(request)` = 当前 `browser.tab_id` +
  `rebind_history` 中 `identity_verified` 为真的 `from_tab_id`/`to_tab_id`。未核验的历史
  标签仍按 `wrong_tab` 拒绝；`observed_dot_id`/`observed_chat_id` 与信封不一致依旧拒绝；
  请求首行 marker 绑定（F6）与章节门禁不受影响。换标签只改“在哪读回执”，不放宽“必须是
  同一个 Dot 会话、同一个请求”。

**边界**：重连/重绑只写本地治理元数据，不碰浏览器、不联网、不调用模型。拿不到可信标签
列表（MCP 不可用、扩展桥断开）时停在当前状态并报告；扩展桥本身的恢复仍是**有人值守**的
huashu-chrome「重连」动作，重连后从 `PAUSED`/`SEND_UNKNOWN`/`awaiting_reply` 只读恢复，
禁止因“重连了”就重发。

## 16 会话发现、工作区绑定与连接核验（v10.2）

**问题**：v10.1 之前，Dot 身份只能由人手工 `configure` 写入
`<workspace>/.copilot-tasks/.dot/config.json`。即使浏览器里已有可用 Dot 标签，Python 侧
既不能枚举、也不能选择、更不能验证；新工作区（例如 designwise）会一直停在身份为空。
同时 `attach` 在该状态下仍返回 `attached=true`，`doctor` 因 `load_json(default=None)` 对
缺失文件返回 `{}` 而对全新工作区给出两条假失败，真正的问题（没有身份）反而看不到。
`--root` 被 `attach`/`configure`/`config-show`/`activity` 用 `--workspace` 重新解析后
静默丢弃，是跨工作区误绑通道。

**命令**（`dot_control.py`，全部只读写 `.copilot-tasks/.dot/`）：

- `discover --tabs-file|--tabs-json [--peer-workspace <ws> ...]`：只读枚举观测到的 Dot
  会话，按 `(dot_id, chat_id)` 分组，给出每个标签的占用（config 绑定 / 在途请求 / 未释放
  租约 / 对端工作区）和状态：`available`、`bound_here`、`in_use_task`、`in_use_peer`、
  `ambiguous`（同一会话出现在多个标签）。非 Dot URL 只计数，不猜。
- `bind-session --tab-id <标签> [--select <dot_id|chat_id|dot~chat|序号>] --confirm
  [--task-id <id>] [--rebind] [--peer-workspace <ws> ...]`：显式绑定。
  - 身份只取自该标签 URL；`--confirm` 缺失时只校验、绝不写入。
  - 多个候选会话必须 `--tab-id`/`--select` 显式指定，脚本不替调用方挑。
  - **共用会话语义**：本机只有一个 Dot 会话时，多个工作区必须共用它。其他工作区的
    静态 `config.json` 绑定只是“休息中的归属”，只报告 `bound_elsewhere`，不阻止绑定；
    只有**对端在途请求或未释放租约**（`source=request|lease`、`blocking=true`）才拒绝，
    并说明“等其上一条请求处置后再绑定，不并发接管”。本工作区其他任务的在途请求照旧拒绝。
  - 身份不变只换标签（崩溃恢复）允许，`link_history.from_tab_id` 记**旧**标签；
    工作区或任务已绑定另一个会话时必须 `--rebind`。
  - 写入 `config.json`（`identity_source=observed-tab-url`、`bound_at`、`bound_url`、
    `link_history`），可选写 `bindings/<task_id>.json` 作为任务级归属。`auto_send` 永远
    保持原值（默认 false），绑定不是发送授权。
- `verify [--tabs-file|--tabs-json] [--task-id <id>] [--peer-workspace ...]`：核验身份完整、
  标签仍是同一会话、无活动占用、任务归属一致，并从请求台账取**真实往返**证据：
  `DISPOSED` + `disposition=accepted` + `reply.sha256` + `sent_proof.level ∈
  {strict, equivalence, rendered}`。`claimed` 不算往返。状态：
  `ready`/`unverified`/`identity-missing`/`tab-missing`/`tab-mismatch`/
  `claim-conflict`/`task-binding-mismatch`，并附可执行的 `next`。
- `attach`：`attached` 只表示“身份与 `tab_id` 已配置”，不再是恒真；`verified` 表示该会话
  存在已接受的真实往返；`status` 与 `verify` 同义并附 `next`。`connection=local-precheck`
  不变：本地预检不等于浏览器或登录会话已被观测。
- `doctor`：缺失的 v1/v2 注册表按“无此文件”处理；新增 `identity`、`round-trip` 检查。
  全新工作区 `ok=false` 是**准确**结论，原因指向身份缺失而不是 schema 误报。

**整机会话锁（跨工作区互斥）**：工作区内的在途请求与浏览器租约只对本工作区可见，
另一个工作区在同一会话里准备发送时看不见它们。因此：

- 锁文件放在整机共享的临时目录（`COPILOT_DOT_LOCK_ROOT` 可覆盖；默认
  `<tmp>/copilot-dot-session-locks/`），按 `sha256(dot_id|chat_id|profile)` 分键；
  标签 id 与工作区**不参与分键**（它们是定位器，不是身份）。
- 语义与浏览器租约一致：被他人持有 → `DotConflict`（退出码 4）；写锁过期需
  `break_stale_write` + `old_executor_confirmed_stopped` 双标志人工接管，不自动抢占；
  过期的读锁可直接接管并记录 `preempted_from`。TTL 默认 120 s。
- `bridge-permit` 在**消耗单次许可前**取写锁（取锁失败时许可仍未消费），把
  `session_lock`（holder/workspace/task/request/expires）记进请求信封；
  `bridge-close`、`FAILED` 入账与 `lease-release` 释放它。同一请求重试不重签许可。
- 命令：`session-lock-status [--dot-id --chat-id --profile]`（只读）、
  `session-lock-acquire --holder ... [--ttl --read-only --break-stale-write
  --old-executor-confirmed-stopped]`、`session-lock-release --holder ...`；
  `lease-acquire`/`lease-release` 在工作区已绑定身份时同步取/放整机锁，未绑定身份时
  只取本地租约并在回执里说明。

**作用域**：`--root` 与 `--workspace` 等价，给出两个不同目录时直接 `DotError`（退出码 2），
不再按 cwd 兜底。CLI 每次调用只解析一个工作区。

**边界**：发现、绑定、核验、锁命令都不操作浏览器、不联网、不调用模型、不发送消息；浏览器
标签列表仍由主 Agent 只读取得。绑定不是授权，也不改变单次发送许可、租约与其他不可逆约束。

