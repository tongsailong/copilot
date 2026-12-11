# Copilot Skill 版本与历史（历史记录）

> **术语说明（v9.10.0，2026-11-25）**：本文件保留历史原文。SOL 术语与 `sol_*` 文件名、`sol-*`
> 命令名、`sol_calls`/`sol_reuses`/`sol_schedule` 状态键已统一为“认知 / cognition”，
> `gpt-6.2-sol` 与 `--model` 已移除，认知只剩 `gpt-6.2-astra` 单一模型。历史段落里的
> 旧名只作事实与审计记录，不代表当前角色、模型、命令或默认配置。

> 本文件记录版本沿革与 SOL 通道变化过程，供追溯，**不是当前规则来源**。现行规则见
> `SKILL.md` 与 `references/{consult,final-review,evidence,runtime}.md`。
> **SOL 决策通道已于 v6.0.0（2026-11-12）退役；v7.0.0（2026-11-17）只恢复一次性 REVIEW
> （零工具、单轮、建议性）；v8.0.0（2026-11-17）正式退役 G4 原生只读复核；v8.1.0
> （2026-11-18）升级 `gpt-6.2-sol` 并恢复建议性 CONSULT / PLAN；v8.2.0（2026-11-18）
> 把三模式融合为 Copilot 内部统一按需认知能力；v8.3.0（2026-11-18）把“什么时候调用
> SOL”升级为确定性复杂度判断与主动介入；v8.4.0（2026-11-18）把 CONSULT / PLAN 并入
> THINK；v8.5.0（2026-11-19）把 PARTIAL 改为强制续跑的连续执行状态，并把阻塞收窄到
> 工作项范围；v9.0.0（2026-11-20）把 SOL 恢复为按生命周期的默认认知引擎
> CONSULT / PLAN，THINK 只作读取别名；v9.1.0（2026-11-20）完善 SOL 采纳记录
> （实际决策/理由/证据关联/非阻断提示）与质量指标；v9.2.0（2026-11-20）接入
> SessionStart 恢复注入并给 SKILL 上下文瘦身；v9.3.0（2026-11-21）加固合同修订、
> 续跑绑定与条件包装项同步；v9.4.0（2026-11-21）新增只读 Context Engine，衔接原生
> Memory / Vault / Task Memory / 工程现场；v9.5.0–v9.7.1（调度领取、收口时序、有界执行、
> 可选议程与义务终态处置）的完整记录于 2026-11-24 从 `SKILL.md` 版本段迁入本文件；
> v9.10.0–v9.19.0 的完整变更记录于 2026-12-02 从 `SKILL.md` 版本段迁入本文件**。

<!-- v9.5.0–v9.7.1 条目于 2026-11-24 从 SKILL.md 版本段迁入，正文未改写；SKILL.md 只保留当前版本与跨版本不变量。 -->

## v11.0.0（2026-12-10）去 Dot 化：SOL 直接协作

**这是不兼容的大版本变更**：Copilot 不再是任务治理/协作层，只剩两条能力——SOL 现场
CONSULT 与宣告终态前的 FINAL REVIEW。

### 为什么改

v10.x 的职责是「Dot 主导任务，Copilot 做通信与复核」。这与顶层协作模型冲突：任务生命周期
本应由 ZCode 自主推进、由用户与 ChatGPT 定义目标，Copilot 不应持有第二套任务状态、桥、许可
与收口门禁。v11 按「ZCode 执行 + SOL 独立裁定」重写：

- 删除：Dot 通信与浏览器桥、任务登记/合同/状态机、PARTIAL 派生与续跑、POST_PASS_REVIEW、
  CLOSED/PASS 治理收口、单次发送许可/租约/ACK/上下文同步、跨会话交接、G1–G3 门禁、
  绑定 Hook、认知调度义务与授权闸门、Finding 台账、模型路由表、上下文引擎与提示召回。
- 保留并重构：真实 SOL 调用通道（传输、身份回显核验、单次可归因兜底、脱敏、图片材料、
  零工具与 high effort 契约）、候选身份摘要、记录核验。

### 新结构

| 文件 | 作用 |
|---|---|
| `scripts/sol_call.py` | 唯一调用实现：`run_consult` / `run_review` / `record_problem` |
| `scripts/copilot_sol.py` | CLI：`consult` / `review` / `evidence` / `verify` / `doctor` |
| `scripts/candidate_identity.py` | `copilot-candidate/v1` 候选摘要（Git 树/状态/文件/APK） |
| `scripts/lib_common.py` | 脱敏与摘要 |
| `scripts/copilot_stop_guard.py` | 兼容入口：全局 Hook 仍引用它，行为退场为 exit 0 空操作 |

分发文件从 40+ 降为 5 个脚本 + `SKILL.md` + `references/{consult,final-review,evidence,runtime,design-review,history}.md`。

### 新的确定性护栏

- **候选绑定**：REVIEW 缺 `candidate_sha256` 或条件清单直接拒绝发送；回复必须逐字回显候选摘要，
  不符即作废。非 Git 候选必须显式绑定证据文件；Git 采集失败不降级。
- **条件逐项对账**：回复的 `criteria` 必须与请求清单 1:1——漏项、重复、清单外 id、无依据都会让
  `pass` 降级为 `continue`。
- **裁定硬化**：`pass` 在条件为空、条件有问题、任一条件非 `met`、或存在 `blocking`/`major`
  发现时单向降级为 `continue`；`minor`/`info` 不阻止 PASS；CONTINUE 必须给 `next_actions`，
  BLOCKED 必须有带说明的 `blocking` 发现。
- **主模型专用**：REVIEW 只接受 `gpt-6.2-sol`；显式请求备用模型在发送前拒绝。
- **失败不产生裁定，但保留原文**：失败记录 `ok=false`、不含 `verdict`；已收到的原文与
  `reply_sha256`（原始字节）一并保存。
- **身份与兜底**：`identity_valid`（`requested == actual` 且无 fallback）与 `ruling_valid`
  （仅 REVIEW 且无绑定问题）分开记录；兜底结果不算有效裁定。
- **旧结论不沿用**：`verify` 按记录里的候选重采集（含 APK/显式文件）报 `live:candidate-*`，
  并重新解析原文核对 `verdict`/`criteria` 来源。
- **复用只认完整指纹**：`request_key` 覆盖模式、材料、候选、模型、图片、`context`、`question`
  与条件清单。

### 分发文件与原文档的去向（保留映射）

v11 删除的 6 份 references 与 34 个脚本**没有丢失原文**：删除动作尚未提交，全部内容仍可从
基线提交 `c49b2377`（v10.3.0）读取；提交后仍可从该提交与 `docs/` 追溯。

| 已删除 | 内容去向 |
|---|---|
| `references/agent-bridge.md`、`references/dot.md` | Dot 协议原文仍在 `c49b2377`；`docs/DOT-COLLABORATION.md`、`docs/dot-custom-instructions.md` 只读保留 |
| `references/review.md`、`references/review-ledger.md` | 已由 `references/final-review.md` + `docs/DECISIONS.md` 历史条目取代；旧原文在 `c49b2377` |
| `references/model-inference.md` | 模型身份取证并入 `references/evidence.md` §5 |
| `references/workflow.md` | 阶段工作流随治理层退役；旧原文在 `c49b2377` |
| `docs/CONTEXT-ENGINE.md`、`docs/RETROSPECTIVE-2026-12-01.md` 等 | 保留在 `docs/`，只读，不参与分发 |

### 兼容性

旧命令（`drive`、`start`、`bridge-*`、`cognition-*`、`dot_*`、`status` 等）全部移除，不提供别名。
历史任务数据、`docs/`、本文件保留只读，不迁移、不改写。

## v10.1.0（2026-12-10）连接恢复、SessionStart 索引与 SKILL 减半

在 v10.0.0 轻量通信层上继续奥卡姆：不新增治理层，只补“断了怎么自己回来”和“默认加载多少”。

- **会话身份与标签定位分离（P1-A/P1-B）**：新增 `scripts/dot_link.py`。
  `parse_dot_url` 只从 `chatgpt.com/dots/<dot_id>~<chat_id>` 解析身份（标签 id 不是身份）；
  `reconnect` 唯一匹配才改写 `config.tab_id`，0 个/多个匹配只报告；`bridge-rebind` 把
  在途请求（`PREPARED`/`SENT`/`WAITING`/`SEND_UNKNOWN`）的定位器换成同一会话新标签，
  状态、许可、正文、dot/chat 身份全不变，**不重发、不重签许可**。`dot_bridge.allowed_tab_ids`
  让回执校验接受“经过 URL 身份核验”的历史标签，未核验仍 `wrong_tab`；dot/chat 与首行
  marker 绑定不变。新增 CLI `reconnect`、`bridge-rebind`，`attach` 支持 `--tabs-json`
  附带 `link` 结果。协议见 `references/dot.md` §15。
- **SessionStart 求值索引（P1-C）**：新增 `scripts/task_index.py`。以 `state.json` 与
  收件箱的 `mtime_ns+size` 签名为键缓存**同一 `collect()` 生成的只读投影**
  （`<workspace>/.copilot-tasks/.readonly-index.json`）；命中跳过 `governance.evaluate`，输入变化、索引
  缺失/损坏/版本不符回退全量，写失败不影响注入。实测同一 113 任务 / 53 MB 现场：
  SessionStart P50 520 ms → 112 ms（热）、486 ms（冷，索引已存在但全未命中），
  指针输出逐行一致。v10.0 回退的目录 mtime 方案没有复活：这里校验输入文件自身签名。
- **SKILL.md 奥卡姆（P2-A）**：正文 97,841 B → 44,666 B（−54.4%），默认加载从 1,159 行
  降到约 560 行。治理引擎细节（PARTIAL 派生表、BLOCKED 白名单、PWW、认知义务/统计、
  Context Engine、效能观测）归位 `references/runtime.md` / `workflow.md` / `review.md` /
  `docs/CONTEXT-ENGINE.md`；正文保留入口、硬约束、授权边界、恢复语义与指针。确定性信号
  表迁入 `references/runtime.md` §5，`.cognition.lock` 与三模式共用管线补记在
  `references/review.md`。文档契约测试仍逐条守护规则文本（H1 产品名改为跟随版本演进，
  版本单一来源校验保留）。
- **治理引擎裁剪（P2-B）**：默认路径去重，按 KEEP/SIMPLIFY/REMOVE/DEFER 清点；
  协议级删除（后台派发、队列、Activity 观察）会改变既有通信/治理协议，未获授权一律
  DEFER，Dot 仍是唯一治理主体，历史记录、兼容入口与裁定证据完整保留。

## v10.0.0（2026-12-10）轻量化 Dot 通信层

Dot 仍是唯一任务大脑，Copilot 收窄为消息收发、回执与交付基础设施；不新增治理层，不重建
第二套状态机，历史记录只读保留。

- **连接入口**：新增 `dot_control.py attach`，一次给出身份、会话热缓存、活动请求与可选
  任务事实。身份每次从 `config.json` 重读，`.dot/session.json` 只是“上次连接了什么”的
  缓存（缺失/损坏时 `warm.state=absent|corrupt`，不影响连接），不读 Git/Memory/Vault，
  不物化认知义务，不调用模型。
- **往返命令**：`bridge-open` = 准备信封 + 发送前核对清单（不消耗许可，prepare≠sent）；
  `bridge-close` = `record` + `dispose`（只走 RECEIVED→RECORDED→DISPOSED，非法状态
  拒绝）；`bridge-list` 默认紧凑摘要（`--full` 取完整信封）；`bridge-ingest` 支持多个
  `--result-file` 按序吸收，任一被拒即停，不跨步套用。
- **消息保真**：`dot_store.render_message` 按浏览器规则折叠成对单 `*` / `_` 强调
  （`scripts/*.py` 不再整体丢星号），代码片段、代码块、字面标识符（`dot_bridge.py`、
  `snake_case_name`）原样保留。这是 DRQ-20261209-mrg1 `message_mismatch` 的根因修复：
  修的是渲染投影，不放宽发送证明。
- **串台归属**：`foreign_binding_markers` 只在标记唯一属于另一个请求时判为外来；被多个
  请求共享的任务级 ACK 既不构成串台证据，也不是归属凭证，归属只由本请求自己的首行标识
  与回执摘要决定。
- **收口主体**：`closure --by dot` 必须同时给出 `--dot-request`，且该请求属于同一任务、
  已 `DISPOSED`、`disposition=accepted`、带回执 sha；校验发生在收口门禁之前，只写来源
  字符串会被拒绝。绑定写入 `closure.dot_ruling` 与 `task_closed` 历史。
- **认知默认不变**：`cognition_schedule.DEFAULT_POLICY` 仍为 `advise`；连接入口不触发
  认知，单任务或本次命令可用 `--cognition off` 关闭，不改写共享默认值。
- **未采纳**：任务索引（`.copilot-tasks/.index.json`）实现后实测无墙钟收益（冷缓存下
  甚至多 8–16 ms），仅减少约 66% `openat`，因此回退为 DEFER；Hook 真实成本主要来自
  `SessionStart` 指针路径对所有任务 `state.json` 的求值，不能靠目录 mtime 推断内容不变
  来缓存，也不应让它变成第二套台账。

## v9.30.1（2026-12-09）授权安全与治理准确性

修复“识别即授权”的越权路径，并把偏差收口与调用记录的事实口径统一到可审计终态。

- **根因（C1）**：`review_policy.review_optimization` 只看关键词与结构信号，`禁止 REVIEW 或
  修改配置。` 这类否定句会被当成本轮评审请求；旧实现也没有独立于识别的调用授权判定，
  自动调度、强制义务与续跑都会把“义务存在”当成“用户授权调用”。
- **识别收紧（专项一）**：新增否定/禁止判定与引用帧（总结、回顾、复述、引用、讨论、
  示例、历史……前后文窗口），模式名或对象证据本身不再构成请求；“请求语气”只认明确的
  祈使标记（请/帮我/please/perform 等），`一次` 之类的数量词不再单独成立。否定命中
  返回 `hit=false`，历史回顾返回 `intent-reference`，都不会建立强制评审义务。
- **调用边界（专项二）**：`call_authorization` 只读用户原始意图，给出每模式
  `granted`/`denied`/`unknown`；`authorize_cognition_call` 是唯一写闸门，在任何 Provider
  请求前执行：意图禁止优先，`unknown` 一律拒绝（`not-authorized`），显式授权按模式与次数
  消费、用尽即失效，不跨模式，不被重试/续跑/强制义务/默认策略复位；拒绝只写台账与历史，
  不产生 `cognition_calls`，也不记成成功。`authorize-cognition` 省略 `--mode` 时只读查看
  意图方向与拒绝记录（带 `--mode/--quote` 才登记、`--revoke` 才撤销）。
- **评审优化义务（专项三）**：强制义务以 REVIEW 模式物化（不再借 CONSULT 通道冒充独立
  评审），`cognition-review --obligation` 从义务补齐材料/问题并在同一闸门下结算。
- **偏差收口（专项四）**：`verdict=pass_with_accepted_deviation`，`closure.deviation` 记录
  偏差内容、接受主体（user/dot）、用户原话、范围与“不等同无保留 PASS”的说明；缺字段
  不补 `None`，历史状态不被推定为无偏差；接受偏差/放弃义务都不改写历史授权事实。
- **验证**：新增 `tests/test_v9301_authorization.py`（禁止场景零 Provider 调用、模拟误识别
  仍被边界拦截、一次授权正好一次、授权不跨模式、四态区分、偏差收口与历史事实保全，
  以及识别层：字样/场景枚举/元讨论不构成授权、次数取最严格值）；全量 1965 项 0 失败
  （导出态基线校验在重建 manifest 后同样通过）。运行时同步本轮未执行，`--check` 仍显示
  源码 9.30.1 领先运行时 9.30.0。

## v9.28.1（2026-12-08）Dot 交接可靠性与独立复核闭环

修复“用户已批准 POST_PASS_REVIEW 却执行不下去”的交接链：不再重复索取授权、不再把
“点了发送”当成送达、不再用重发解决 SEND_UNKNOWN，并让复核完成有可审查的证据门。

- **根因（两封真实信封）**：`DRQ-20261208-fb32c0a5` `PAUSED`（许可未消费、无发送/回执，
  摘要与编辑器输入不一致）；`DRQ-20261208-fb32c0a6` 停在 `PREPARED` 但许可已消费、回执
  从未登记（`clear_write` 把“写结束”当“发送结束”）。
- **两层授权**：`business_authorization`（`copilot-dot-business-authorization/v1`，绑定原始
  Task ID）与 `single_send_permit`（冻结 `target`）分开记录、互不替代；`send_ready` 统一
  对外口径，修正 `PREPARED + consumed` 被当待发送。
- **恢复**：`PAUSED` 只能 `prepare_successor`（需 `--no-send-evidence` + 目标重确认）/
  `resume`（消费许可 → `SEND_UNKNOWN`）/ `supersede`；禁止 `PAUSED→PREPARED`。
  `bridge-reconcile` 只读 A/B/C；`bridge-reissue` 需显式接受重复风险。保证级别
  **at-most-once**。
- **复核证据门**：`review_check` 要求回复引用材料内 ≥2 真实路径 + 摘要前缀 + ≥1 测试数字，
  否则失败关闭；事件 detail 明示证据上限为格式核对。
- **发送证明四级**：`strict`/`equivalence`/`rendered`/`claimed`；新增 `rendered`（信封在
  `prepare` 时预算 `rendered_sha256`，折叠 Markdown 渲染差异 + 空白），因为 GUI 回读文本
  必然不含标记。该缺口由真实 GUI 往返实测定性后修复，不是放宽门禁。
- **并发**：`_mutate_loop_locked` 锁内重读-改-写，修掉锁外回写覆盖已发布轮次。
- **实测**：真实 Dot 往返跑通一次（`SENT` rendered 级、`RECEIVED` 三次读一致、`review_check
  =verified`）；`tests/test_dot_v9281.py` 48 项覆盖 18 类可靠性场景。

## v9.28.0（2026-12-08）Dot 目标推进与自动交付闭环

把 Dot 从“被动收消息”升级为“长期责任主体”：不再依赖手工 `progress-init` 或用户复制
粘贴，PASS/PARTIAL/BLOCKED 自动交接、责任按 Task ID 落本地台账、活动有账本、跨会话可
巡检恢复，GitHub 交付按十二步逐项授权。

- **根因**：v9.27.0 及以前的推进循环必须显式 `progress-init`；`dot_registry` v2 从未被
  初始化，没有 task→责任映射；没有本地活动账本；legacy 闭包不写 `dot_loop`，因此 PASS
  只是普通收口，不产生任何 Dot 交接。
- **自动接管**：`dot_progress.configure/config_identity/loop_enabled_for_state` 与 `drive`
  内的自动初始化（`find_progress` 缺失 → `auto_identity`；无配置明确拒绝）。
- **责任 upsert**：`dot_registry.upsert_task` 以原 Task ID 为锚；`RUNNING/PARTIAL→ACTIVE`、
  `PASS→UPDATE_READY`、`BLOCKED→WAITING`、`CLOSED→COMPLETED`；终态不改写，重复调用幂等。
- **活动账本**：`scripts/dot_events.py`（`copilot-dot-activity-event/v1`，12 类事件，稳定
  event_key + 文件锁 + 幂等）；只记录真实发生的事件，`HANDOFF_RECEIVED` 是唯一的“外部
  已确认”类型。
- **完整合同交接**：GUIDANCE 与 POST_PASS_REVIEW 正文携带 Task ID、目标、完成条件、
  已做/未做、项目/仓库、证据索引、逐动作授权、依赖、认知义务、下一步与报告要求。
- **Dispatcher**：`progress-dispatch` 巡检启用任务，返回 `advanced`/`needs_send`/
  `needs_user`；状态只在本地文件，进程重启与新会话可直接再跑。
- **BLOCKED 归因**：`user-decision`/`authorization`/`external-resource`/
  `technical-dead-end`/`insufficient-evidence` 五类，确定性分类。
- **GitHub 十二步交付**：`scripts/dot_delivery.py` 逐动作授权、候选绑定、
  `MAX_ATTEMPTS` 上限、CI/HEAD/Mergeability 校验、只清理本任务临时分支、交付包与
  `chatgpt_return`（默认 `NOT_AVAILABLE`，Dot Activity 不被当作 ChatGPT 收件）。
- **证据**：`tests/test_dot_v928.py` 21 项；全量 `tests` 1832 OK；legacy 853 项
  99F/47E/32S，失败 ID 集合与 `HEAD` 纯净树一致；运行时同步 0/0。

## v9.27.0（2026-12-08）Dot 交付按分别授权执行、BLOCKED 单次提醒与迟到回复复核

在 v9.26.0 推进循环之上，补齐“PASS 后指令可执行但必须按授权边界执行”和“只在
真正需要用户时打扰一次”两条闭环。

- **交付执行**（`progress-deliver`，schema `copilot-dot-delivery-exec/v1`）：commit 与
  push **分别**校验授权，两者都要求 `--authorized-by user` 与 ≥8 字授权说明；commit
  只按交付计划的 `task_confirmed` 明确路径逐条 `git add -- <path>`，暂存区出现任务外
  改动即拒绝（绝不 `git add .`），暂存集合必须与指令完全一致；push 还要求
  `--repo/--branch/--scope`、分支与已验收候选一致、已有可推送的已验收提交，目标仓库
  与计划不一致时拒绝猜测。
- **候选绑定**：计划记录 `{verification_digest, git_head, git_branch, files_digest}`；
  `verification_digest` 取 `closure_verification_digest`（不随工程收口翻转），因此
  收口后仍可执行交付。候选文件内容、最终验证摘要、分支或 HEAD 实质变化 → `STALE`，
  旧指令失效必须重新生成。
- **保护与未知结果**：分支保护拒绝推送 → `PUSH_BLOCKED`，停止该交付步骤，不 `--force`、
  不改走 PR；推送命令成功但远端 `ls-remote` 核验超时 → `PUSH_UNVERIFIED`（待核验，
  不重推、不谎称已确认）。交付记录只写推进循环台账，不改写 `state.json`、不回退工程 PASS；
  `pr/merge/release/deploy/delete_branch` 恒为 `NOT_AUTHORIZED`。
- **BLOCKED 单次提醒**：`block_key` 由未解除阻塞集合（id/reason/needs）摘要派生；首次
  记录 `notified_at`/`first_notified_at` 并给出可决策简报（阻塞点/证据/已试路径/推荐解法/
  所需决定），重入返回 `blocked_unchanged` 且不增计数；新增阻塞或原因变化才再次打扰；
  解除时清空记录。
- **迟到回复复核**：GUIDANCE 回复绑定请求时的 `materials_digest`；材料已变化时
  `progress-guidance` 拒绝直接套用（`DotNeedsUser`），必须 `--confirm-stale` 连同理由
  登记仍适用，不重启已解决事项；原缺口已关闭或已换缺口时只留档
  （`parked_gap_closed`），不派发。
- **独立评审后加固（SOL 两轮 REVIEW）**：第一轮 F1–F6 后加固：授权记录标注
  `source=caller-declared`；push 的 `--scope` 必须含实际分支名；commit 前要求暂存区为空，
  提交后核对父提交、变更路径集合与逐路径 blob 身份；push 超时/中断记 `PUSH_UNVERIFIED`，
  重入只对账不重推；迟到回复先查缺口是否仍开放。第二轮 F1–F8 后再加固：push 只推
  **已验收提交 SHA** 到精确 ref（不用可变 `branch:branch`），HEAD 必须等于该提交，
  remote fetch/push URL 必须一致；commit 按计划冻结的 `file_identities`（blob+模式）核对，
  失败如实记录已产生提交；push 先落盘意图，分支保护拒绝保持停止至用户确认保护变化；
  重新生成同一候选的计划不清除交付事实；BLOCKED 通知事实按单阻塞稳定 key 记账；
  迟到回复要求同一 `gap_id` 仍开放，同一决定重复登记幂等返回；远端分支 SHA 与已验收提交
  不一致记 `remote_verify=mismatch`，只记录分歧不重推；同一候选重入时复用已有提交。
- **drive 输出**：PASS 交付计划就绪后打印候选绑定与交付执行状态（未执行/已提交/已推送/
  待核验/保护拒绝）；`blocked_unverified` 与 `blocked_must_fix` 一样以 `EXIT_EXECUTE`
  阻止收口。
- **测试**：`tests/test_dot_progress.py` 58 项通过，其中 `DeliveryExecutionTests` 18 项
  （未授权/仅 commit/commit+push/保护拒绝及粘滞/候选失效/暂存区他改动/仅 push 拒绝/缺
  scope/scope 不含分支/先 commit 后 push/推送超时后只对账/远端分歧不重推/重入不重复提交/
  HEAD 不等于已验收提交拒绝，使用隔离 bare 仓库与 pre-receive 钩子），以及 BLOCKED 单次
  提醒 2 项、迟到回复适用性/已关闭缺口/同决定幂等 3 项。

## v9.20.0（2026-12-02）通用模型推理 model-inference/v1

- **新增独立能力面**：`copilot model infer` 接收 stdin/文件的版本化 JSON 请求，返回
  单行机器可解析 JSON。协议 `model-inference/v1` 与工程认知（CONSULT / PLAN / REVIEW）
  并行，不创建任务、不写任务状态、不派生认知义务、不复用认知提示词或认知输出契约。
- **协议**：请求含 `protocol_version` / `request_id` / `caller` / `task_type` /
  `requested_model` / `instructions` / `input` / `output_schema` /
  `data_classification` / `require_exact_model` / `timeout`；响应含 `invocation_id` /
  `status` / `provider` / `requested_model` / `actual_model` / `identity_verified` /
  `fallback_used` / `output` / `request_digest` / `response_digest` / `duration_ms` /
  `token_usage` / `error` 与 `phases`。状态覆盖 success / failed / timeout / cancelled /
  identity_mismatch / identity_unverified / fallback_used / invalid_request /
  output_invalid / model_unavailable / caller_not_authorized。
- **模型与身份**：只使用既有本机 CPA 与注册模型（默认 `gpt-6.2-sol`），不新增 Provider、
  账户或密钥；实际模型取上游 `model` 元数据。严格模式身份不匹配返回
  `identity_mismatch`，无法验证返回 `identity_unverified`；默认禁止 fallback，只有
  `require_exact_model=false` 才允许已注册备用模型接管一次，接管成功返回
  `fallback_used`，不冒充主模型成功。
- **结构化输出与安全**：调用方提供版本化 JSON Schema（v1 拒绝任何 `$ref`），本地解析、
  校验必需字段与大小；输出不符返回 `output_invalid`。零工具、`store=false`、单轮；
  请求/指令/输入/Schema/输出均有上限，本机并发槽位限流，调用方需在本机允许列表；
  只记录元数据与摘要，不记录原始 instructions/input/output。
- **修正**：v9.19.1 的收口认知重锚定增加交付物基线校验——排除该调用自身建议行后的
  摘要必须与记录时一致才允许重锚定；先用新证据改动交付物再逐条处置建议，仍失败关闭。
- 协议文档与最小示例：`references/model-inference.md`；实现：`scripts/model_inference.py`。

## v9.26.0（2026-12-07）Dot 驱动持续推进与 PASS 收口

在 v9.25.0 Dot 长期协作层之上，把 Dot 接入任务生命周期的“缺口 → 建议 → 执行 → 证据 →
再求值”闭环，并把首次 PASS 后的独立审查与 Git 交付建议纳入治理。

- **推进循环**（`scripts/dot_progress.py`）：PARTIAL 自动生成 GUIDANCE 草稿（11 个请求字段、
  10 个回复章节 + 结束标记），本地独立校验后才形成有范围的 ZCode 下一步任务；
  `progress-round` 把结果、证据与 7 类事实转成 UPDATE，重算缺口后进入下一轮。
- **幂等与恢复**：`round_key = sha256(task_id, gap_id, materials_digest, stage)`，请求 id
  与 bridge `dedupe_key` 都由它派生；认领与建请求在同一 flock 内完成，崩溃后按业务键
  对账，终态请求也占用去重键。`materials_digest` 由真实 Dot 复核提出补正：迭代未递增
  但材料现场变化的新轮次不能被旧键静默抑制。咨询价值由确定性闸门判断：阶段、可行动
  缺口、活跃请求、同缺口族 3 次上限、建议未处置、材料未变都不重复咨询；连续 2 轮无
  进展进入 `REPLAN_REQUIRED`。
- **PASS 后处理**：首次 PASS 自动进入 `POST_PASS_REVIEW`（目标完成度/遗漏风险/必须修复/
  可选优化/Git 建议）；必须修复逐条
  `confirmed|out_of_scope|unverified|discharged`，confirmed 阻止收口并要求回到状态机，
  unverified 补证后重裁，discharged 表示核实后不成立（需证据或 ≥20 字现场说明），可选
  优化用 `accepted|declined` 记录处置；`progress-delivery` 生成文件归属分类、逐路径
  暂存、push 目标与远端核验、分支安全清理计划，`commit/push` 恒为 `NOT_AUTHORIZED`
  且不执行。
- **真实 GUI 复核驱动的三处修复**：UPDATE 正文未指示结束标记（桥按标记校验，合规回复
  被拒）；章节解析用子串查找会把正文句子里的章节名当标题，导致章节错位与条目乱码
  （改为行锚定标题 + 结束标记剥离 + 兼容“**小节名：**正文”单行写法）；Git 现场解析对
  `status --porcelain -z` 整体 strip，未暂存修改的首行路径被截断（`AGENTS.md` →
  `GENTS.md`），改为原样解析。
- **边界**：后台只写 `send_allowed=false` 的草稿；Dot 输出不可信，不执行命令、不改授权、
  不替代 SOL；历史 CLOSED 任务只读，能力延续另建 continuation task。
- **测试**：`tests/test_dot_progress.py` 33 项（字段/幂等/并发/回复校验/轮次/BLOCKED/
  PASS 审查/四态裁定/可选优化/交付计划/分支清理/历史只读/Git 现场/drive 集成），全量
  1,774 项通过；legacy 99F/47E/32 skip 与基线一致。

## v9.25.0（2026-12-07）Dot 长期协作层

把外部长期 Agent Dot 接入治理，但保持 Copilot 的既有边界：认知仍由 SOL 完成，Dot 不能
替代正式评审；Python 侧不碰浏览器与网络，Chrome 动作经文件交接由主 Agent 执行。

- **六项能力**：Activity 自动观察（12 字段、候选匹配、变化分类、五级通知、断点幂等）、
  长期责任管理（九态 + `observed`/`mirrored`/`dot_state` 三层分离）、进展自动同步
  （追加式观察 + 有界去重）、工程结果反馈（七类验证事实 + 四级投递）、按任务调度
  （OFF/EXPLICIT/AUTO、九字段记录、正式评审拒绝）、Chrome Bridge（单次发送许可、
  SEND_UNKNOWN 只对账、长回复完整性校验、租约人工接管）。
- **关键不变量**：许可点击前消耗且失败不复位；`PAUSED` 不可回 `PREPARED`；`SEND_UNKNOWN`
  永不重发；`intent_hash` 只用规范化正文（不含随机 marker）防换 ID 绕过去重；心跳新鲜度按
  租约自身 TTL 判断，过期写租约必须显式 `break_stale_write`；`CONTEXT_UPDATED` 必须有
  独立原生变化，Dot 自述只能到 `ACKNOWLEDGED`。
- **测试**：`tests/test_dot_{store,registry,observer,bridge,dispatch,update,control}.py`
  共 113 项，CLI 并发用真实子进程抢同一请求/租约（许可恰好一个赢家），断连与
  SEND_UNKNOWN 用本地故障注入，不发业务消息。真实 GUI 验收独立执行并留证。
- **否决/限制**：不引入第二套模型通道；不做后台自动发送（AUTO 只出建议，后台授权
  需责任 + 身份 + 载荷 SHA + 到期）；浏览器不识别本地租约，接管前仍须人工核实旧执行者。

## v9.24.0（2026-12-06）能力评测三态独立复核、已收口会话收件箱隔离

两项都来自本轮“真实能力 + 性能”专项的实测：一项修评测口径，一项修用户输入归属兼每回合开销。

- **能力评测三态**：`recheck` 归一为 `verified`/`plausible`/`failed` 并分别计数；`plausible`
  单列，只有 `verified` 计入通过，覆盖率分子只算三态可识别的案例、分母为清单全部案例
  （无法识别的单列 `success_recheck_invalid`）。旧口径把“非 pass”一律算失败、
  又把自报 PASS 当成功率来源；修正后 16 例为 1 通过 / 14 存疑 / 1 未通过（C13 缺少原始
  推送/CI/父链输出）。旧清单与 v1/v2 基线不改写，`metrics_version` 升到 `2026-12-06.1`
  后与旧基线不可比，不输出“提升”。新清单/结果/报告：
  `docs/capability-eval/cases-recheck-2026-12-06.json`、`results-2026-12-06.json`、
  `report-2026-12-06.md`。
- **已收口会话收件箱隔离**：UserPromptSubmit 在“本会话有绑定任务、全部已收口、无损坏绑定”
  时不再回退全量扫描。修复前该场景会把用户原话写进无关未绑定任务的
  `.user-inputs.jsonl`（沙箱 before/after 复现）；修复后不写，归属不明不猜。无绑定任务、
  读取失败、禁用、守卫关闭与损坏绑定仍回退；归属在守卫关闭/缺失状态跳过之前读取，
  异常回退时 `has_binding` 阻止写未绑定候选（两场景有 before/after 行为复现）。
  同一 `.copilot-tasks` 现场（86 个条目 / 82 个任务目录）p50 两次独立取样 227.5 → 114.0、213.5 → 104.6 ms（−113.5 / −108.8 ms，
  n=9 交替）。两轮独立只读复核共 9 项问题（第二轮发现守卫关闭/缺失状态的归属计数顺序）
  全部整改并补测试。三态覆盖率的分子只算
  可识别的 verified/plausible/failed，分母为清单全部案例。
- **否决**：召回、评审动词两个导入前置判断实测 0–3 ms，无可测收益，已回退。

## v9.23.0（2026-12-04）Occam 专项：UserPromptSubmit 作用域、单次读取、按需解析、死代码

全部改动先测量后修改；只有第一项产生可测墙钟收益，其余不声称性能。测量口径与全部数值见
`.copilot-tasks/copilot-occam-2026-12-04/measure.md`（任务目录，不入库）。

- **UserPromptSubmit 作用域求值**：钩子原来每回合 `collect(session="")` 全量解析工作区所有
  任务（当前现场 78 任务 / 8.01 MB `state.json`，进程内 105.6 ms），再在内存里筛本会话行。
  改为先按 `session.json` 绑定过滤、只读本会话任务的状态（7.5 ms），存在其它会话/未绑定
  任务时注入一行**无计数**披露；本会话无绑定任务时退回全量路径，保留未绑定候选选择、
  歧义退出码与记录语义。实测 UserPromptSubmit 218.3 → 130.5 ms（−40.2%，n=21 交替；
  首轮 215.2 → 120.0 为同量级）。生产入口差分回放（绑定会话/无会话/损坏绑定/无绑定正例）
  证明退出码、用户输入登记与 `save_seq` 与 v9.22.0 逐项相同；已知诊断差异是本会话有
  绑定时不再播报其它会话的读取异常，该告警仍在该任务所属会话恢复时与 `status` 中保留。
- **状态写入单次读取**：`save_state` 的并发校验与内容比较共用同一次盘上读取（`_read_current_state`），
  不再为 `_same_content` 再解析一遍；实测在 17 KB–81 KB 状态上低于噪声，收益是少一次全量解析。
- **按需主模型解析**：`cognition_advice_summary` 原来无条件 `cognition_required_model()`
  （首调用 `import cognition_call` 12.2–12.5 ms）。改为只有评审优化命中才解析并注入；
  普通任务首调用降到 0.4 ms。CLI 侧无收益（`build_parser` 已引用该模块常量），收益只在
  不导入 dispatch 的钩子进程。
- **调度历史摘要化**：`_history` 的 `cognition_schedule_sync` 条目改记摘要（总数/待办/漏调/
  周期/待决义务）而非整段调度快照；样例状态 17,221 → 16,178 B（−6.1%）。
- **死代码清理**：`cognition_schedule.dispatch_path`/`runnable_command`、
  `copilot_dispatch.TASK_POLICY_COMMANDS`、`copilot_stop_guard.CAPTURE_MAX_TARGETS`、
  `efficiency_report.HOST_DB_DEFAULT`、`governance.ADVICE_KINDS`、
  `model_inference._allowed_callers`、`native_agent._PAYLOAD_PATH_KEYS`、
  `code_scope._snapshot_known_paths`、`prompt_recall.MAX_SNIPPETS`；`agent_policy` 改为
  命令内导入。均零引用，不声称性能收益。
- **未做（记录理由）**：`cognition_call`/`model_inference` 顶层导入无法惰性化
  （`build_parser` 用其常量作 argparse 默认值）；认知调用时序、`_context_lines` 去重、
  SKILL.md 再瘦身、sha256/now_iso 合并、`persist_next_step` 内存复用均因改变语义或
  并发正确性未做。

## v9.22.0（2026-12-04）建议-验证强绑定、Finding 来源追踪、评测基线逐文件完整性

- **建议与验证分离（R1）**：逐条建议的处置（accepted / partially_accepted / rejected /
  deferred）回答“是否采纳”，独立的 `verification` 回答“效果是否被证实”
  （`pending`/`passed`/`failed`/`partial`）。ACCEPTED 默认 `pending`，不再把“已采纳”
  当成“已验证”；`passed/partial/failed` 必须有验证证据，`failed/partial` 必须写结果，
  `partial` 还必须写未覆盖部分。收口准入新增：启用 `advice_verification` 的任务上，
  已采纳/部分采纳仍是 `pending`、`failed`、缺字段或非法状态时失败关闭；`partial` 的
  覆盖说明与未覆盖部分进入摘要，不能靠“部分验证”隐藏关键验收项未测。验证状态与证据
  绑定进入 `closure_verification_digest`，状态改变会使旧收口认知失效。历史任务无该标记
  时条目按 `legacy_unknown` 只读展示，不重算摘要、不追溯改判。
- **Finding 来源追踪（R2）**：`copilot-finding-ledger/v1` 增加六类来源
  （`user`/`zcode`/`copilot_sol`/`tool`/`external`/`unknown`），并把发现（`discovered_by`）、
  登记（`recorded_by`）、修复（`fixed_by`/`fixed_by_source`）三者分离；来源只补不覆：
  首次可证来源保留，后续复核只追加 `source_history`。旧条目没有来源时读作 `unknown`，
  只有显式 `finding --source` 才升级——不从历史记录推断或伪造来源。`ledger_summary`
  增加 by_source / by_discovered_by / by_recorded_by / by_fixed_by 与逐条归因视图。
- **评测基线逐文件完整性（R3）**：新增 `copilot-capability-baseline/v2`
  （规则版本 `2026-12-04.1`），逐案例、逐文件记录相对路径、sha256、字节数、
  角色/范围与（Git 跟踪时的）版本，并绑定 Git commit 与 tree；`--verify-baseline-v2`
  区分 `unchanged`/`evolved`（生命周期推进且内容不变）/`modified`/`missing`/`added`，
  有漂移返回 3。v1 聚合基线只读保留、不改写。`baseline.json` 的 175/4 与报告 173/6
  的差异已逐项归因为 `SKILL.md` 与 `references/history.md` 的修改（同一快照的口径差，
  不是样本缺失）；无法重建的历史基线如实记为不可重建，不补造。同日口径修正（规则版本
  不变）：删除的文件按“基线登记过 sha256、当前读不到内容”记 `missing`，不因路径仍能从
  `state.json` 枚举出来就降级成 `modified`；`scope=external` 的文件（如 `/tmp` 下的命令
  输出）缺失时单列 `external.missing` 如实报出、不计 corpus 身份失败，外部内容变化仍按
  `modified` 失败关闭，工作区内文件口径不放松。当前 16 例核对为
  `unchanged=362 / missing=2`（两项均为 C12 的 `/tmp` 外部证据被系统清理）。
- **验证边界**：v9.22 三项均以单元/回归测试与真实产物校验；A/B 实验与宿主中断调查的
  结论与限制见任务记录，不并入版本承诺。

### v9.22.x 可靠性专项（2026-12-04，仍记在 v9.22 基线下、未单独提升版本号）

- **模型调用崩溃窗口（工作包 A）**：发送前于同一幂等锁内**写前意图落盘**——先 `prepared`
  （`call_sent=false`）再 `dispatched`（`call_sent=true`）后才 `poster()`；进程在“已发送、
  终态未落盘”之间被 `SIGKILL` 时磁盘留 `dispatched`，重放返回 `unknown_outcome`（不静默
  重发）。恢复区分“确无历史/未发送”与“历史不可读”：后者 `error.code=audit_unreadable`
  保护性停止、不放行新请求；非终态但已有成功回放缓存时回放缓存；审计不可写或请求锁无法
  建立时**不发送**（`audit_write_failed` / `lock_unavailable`，`failed`），不再存在“降级后
  仍发送”的路径；已发送调用的终态审计在释放请求锁前落盘，避免 `allow_retry` 并发再发一次。
  真实取证：`SIGKILL` 后 CPA 无第二次计费、并发同键
  第二进程 `in_flight` 仅一次调用。因传输层无幂等键，仍**不承诺绝对 exactly-once**，只保证
  “不静默重发、未知默认不重发”。
- **R1 失败终态（工作包 B）**：有据 `failed`（`--outcome` + 验证证据）从“未完成验证缺口”
  移出、成为合法验证终态：放行收口但进 `closure_verification_digest` 并在收口摘要
  `cognition_acceptance.advice_verification_failed` 显式列出，**绝不改判 `passed`**；仅残缺
  `failed` 仍为缺口；`pending`/`legacy_unknown` 拦截不变（E78 保护不退化）。真实默认 legacy
  入口实测：pending → `closure --close` 失败关闭；同一条改为有据 `failed` → 收口通过且失败被列出。
- **文档勘误（工作包 C）**：核实历史报告 E75/E76 编号笔误与既有 `final-report-addendum.md`
  正确；不改原报告、不改 CLOSED 历史任务，仅在本任务建立引用指针。

## v9.21.0（2026-12-03）可靠性加固、真实能力评测与长期运行

- **幂等与未知结果**：`model-inference/v1` 增加幂等键 `caller + request_id + 规范化请求
  摘要`（`allow_retry` 不进摘要）。同一键：已完成且有原输出 → `duplicate`（`replayed=true`，
  从 `0600` 本机结果缓存回放）；另一个进程正在执行 → `in_flight`（不发起第二次调用）；
  上一次记录无法证明完成 → `unknown_outcome`，默认不重发，只有调用方显式
  `allow_retry=true` 才允许一次新的真实请求。超时/中断不再被当作“未发出”。
- **caller 边界**：白名单仍可来自环境变量或 `0600` 同属主文件，但响应/审计如实写
  `caller_trust=declared` 与来源；文档明确它不是身份认证，不虚构安全保证。
- **义务与证据一致性**：重开义务记 `reopened_at`，Stop 机械提醒按“本轮重开之后”的答复
  判断；`cognition-audit` 输出 `calls_without_audit` / `audit_gap_call_ids`（状态写成功、
  审计日志失败），不补写；G2 新增工作项与执行结果引用证据的复核，回填后证据归档/改动/
  摘要过期即失败关闭。
- **能力评测**：新增只读 `scripts/capability_eval.py`（`copilot-capability-eval/v1`），
  16 例冻结历史任务样本、五维指标（任务成功/认知增益/执行效率/人工介入/证据质量，
  各带 measured/proxy/unavailable 口径）、历史基线、可重复 Markdown/JSON 渲染；冻结判据，
  基线只在同 `case_ids` + 同 `metrics_version` 时可比，缺测单列不记零。首份报告：
  `docs/capability-eval/report-2026-12-03.md`。
- **召回与沉淀质量**：`recall` 命中带 `freshness.state`（verified/unverified/stale）与
  原因，项目记忆片段引用不存在的仓库路径记 `conflicts`（“可能过期”），结果带 `quality`
  计数与 `precedence`（历史不覆盖现场/最新用户决定）；缓存保留质量字段。`capture` 增加
  「沉淀质量检查」章节与 `quality.durable_ready`/`draft_only`。
- **连续性**：`start` 写入 `state.next_step`；真实宿主新会话已验证任务指针与跨会话同任务
  续读，原会话 `resume` / compact 无法用现有宿主 API 触发，未验证如实记录。
- 文档：`references/model-inference.md`、`references/workflow.md`、`references/runtime.md`、
  `docs/CONTEXT-ENGINE.md`、`docs/capability-eval/README.md`。

## v9.19.1（2026-12-02）收口认知重锚定

- **缺陷**：`closure_verification_digest` 包含全部已完成 CONSULT/PLAN 调用的
  `strategy/priority[]/decisions[]` 派生行（含 `call_id` 与当前处置），而收口调用的
  `final_verification_digest` 在 `cmd_cognition_consult` 里是**调用前**算的。回答一落盘就多出
  建议行 → 记录摘要立刻过期；逐条处置又改一次 → `stale_closure_cognition` 恒不相等，
  `close_task` 对 `advice_tracking` 任务失败关闭。实测同一任务三次摘要：记录值 `be57336c1423`
  → 处置后 `eaaa7a117c71`；按提示「补做」只换一组数字，收口不可能成功。
- **修复**：`record_advice_disposition` 在该调用自身建议**全部**处置完之后调用
  `_reanchor_closure_call_after_advice`，把 `final_verification_digest` 更新为当前值并写
  `closure_cognition_reanchored` 历史（旧值/新值/原因）。交付物（条件、证据、工作项、测试）
  之后若再变，摘要仍会移动，过期检查仍失败关闭；只让「判断自身的账本行」不再使判断失效。
- **不改**：`MATERIALS_SCHEMA`（改了会让所有历史任务的记录摘要失效）、判定口径与 fail-closed 语义。
- 首次复现与修复现场：`pedometer-dark-redesign-2026-12-02`（2026-12-02）。

## v9.19.0（2026-12-02）视觉认知交付证据与逐条建议处置

- **图片交付三态**：`path_registered`（文件读取、可解码、SHA-256）、`payload_attached`
  （出站请求体逐块解码，数量/顺序/字节摘要与登记一致；不一致抛
  `cognition_image_payload_mismatch`，请求不发送）、`received_by_model`（同一次尝试带图请求 +
  上游 2xx 成功响应；只证明送达，不宣称模型解析像素）。状态/审计继续只写指纹。
- **视觉准入**：问题/目标中的视觉对象 + 判断动作，或 `task_kind=product-design` → 无图拒绝
  （`cognition_visual_images_required`）；`--image-auto` 解析材料中真实存在的 PNG/JPEG/WebP
  （≤6 张），`--allow-text-visual --reason` 显式降级并记录 `satisfied=false`；取图失败在
  HTTP 前登记 `send_observed=not_attempted` 的失败记录。
- **逐条建议处置**：`strategy` / `priority[]` / `decisions[]` 派生稳定 `ADV-*`；四态
  accepted / partially_accepted / rejected / deferred，ACCEPTED 必须同时有已登记修改证据与验证
  证据；处置追加历史、不删除建议。处置与证据绑定进入 `closure_verification_digest`；评审优化
  任务（默认启用）有未处置建议或摘要过期时收口失败关闭，必须按新摘要重做收口认知，无 `--force`
  绕过。升级前任务用 `advice-tracking --enable --reason` 启用；未标记状态保持原语义。
- **证据路径统一**：相对路径以工作区为基准（`task:` / `ws:` 前缀；无工作区回落任务目录/CWD），
  realpath 校验拒绝 `..` 逃逸，记录 `path_input` / `path_base` / `path_key`，同名不同字节记录
  `name_collision_with`，不强制把外部文件迁入仓库。
- **测试**：新增 `tests/test_v919_image_delivery.py`（11 项）与
  `tests/test_v919_advice_ledger.py`（15 项）；v9.18 强制义务回归补齐逐条处置夹具。

## v9.18.1（2026-12-02）收口后采纳提示可执行

v9.18.1 修收口后采纳提示：采纳命令只在**当前状态可执行**时给出——任务已 CLOSED 时必须走
`--historical` 历史回填（普通登记会被拒绝），未收口时用普通登记；提示只在收口成功
（或 `drive` PASS）之后打印，收口被拒绝时不打印，采纳仍是 advisory。

## v9.18.0（2026-12-02）强制义务收口 fail-closed 与证据采集加固

- **强制义务收口 fail-closed**：`require_primary_model` 义务未由真实主模型答复时，
  `closure --close` 与 `drive` 的 PASS 路径都失败关闭——检查发生在收口同步之后，因此收口时
  补建的义务同样阻断；`user-waived` / `external-block` / `superseded-by-newer` /
  `contract-amended` 四种合法终态不算缺口，也不会被收口同步或普通刷新重新打开。
- **命令级 `--cognition off` 不再静默**：调度打印未执行义务数量并单独提示强制义务不因 `off`
  免除，收口后打印未执行提醒；处置依据记录**本次关闭命令**的有效策略与来源，不用任务策略
  倒推。收口阶段认知绑定的最终验证摘要变化后打印“旧判断不覆盖当前交付物”的提醒（不阻断，
  重判必须再发真实调用）。
- **证据采集加固**：`capture_cmd` 完整保存（上限 4000 字符），超限显式报错而不是静默截断到
  500 字符导致 `required_tests_missing`；`evidence_tampered` 补救文案明确“恢复原内容或登记
  新证据并重新核销”。识别、T0–T3、A–C–E 窗口、默认模型与单次兜底、G1–G3 语义均不变。

## v9.17.0（2026-11-30）评审优化强制真实 SOL 认知

新增一条核心行为规则——**用户明确的评审优化任务，无论认知等级（T0–T3）都强制一次由请求
主模型真实答复的 CONSULT**。识别是确定性的，且**只读用户原始意图**（`start --intent` /
`intent --text|--file`），不读目标、合同、文档正文或模型自述：机制名（`评审优化`/`review-opt`/
`认知能力升级` 等）先中性化，只有在“实现/修复/介绍/讨论/更新该机制”之外出现评审动作语义
（`评审|审查|审阅|审核|检视|检查|review` + 评审对象或请求语气，或 `评审并优化`/
`review and optimize` 这类执行性短语）才命中，`source` 取 `explicit-on`/`explicit-off`/
`intent-executional`/`intent-request`/`none`，不使用关键词计数阈值；`--review-opt` /
`--no-review-opt` 可显式覆盖，普通“优化启动速度”“实现评审优化功能”“介绍评审优化能力”
不会被误判。

命中后强制打开 A 窗口（T0 也打开），义务带 `require_primary_model=true`：只有
`requested_model == actual_model`、`fallback_used=false` 的已完成调用才算满足；`gpt-6.2-astra`
兜底成功也如实标记降级（`degraded`、`primary_model_confirmed=false`、
`review_optimization_degraded`），义务结算为 `failed`（`source=degraded-fallback`），
**兜底结论不能冒充真实 SOL 评审、也不核销义务**；失败与普通调用一样不核销。复用只在同任务、
同一认知对象且既有结论是真实主模型答复时成立（`reuse_primary_ok`），兜底结论不跨请求复用、
不跨任务共享。

**强制是单向升级**：既有义务（已打开、已关闭、已满足但仍缺主模型身份证明的）由调度器
`_refresh`/`sync` 就地升级为 `require_primary_model=true` 并记 `upgraded_at`/`upgrade_reason`，
普通刷新永不降级、重复刷新幂等、同一窗口不新建第二个义务；已关闭窗口若既有答复不能证明
主模型身份，按事实重新打开（`reopen_history`/`reopen_count` 留档、`cycle` 递增），
`failed`/`closed` 义务不得被核销成 `satisfied`。识别不做语义推断，也不改变普通任务的 T0–T3
判定；评审优化确认仍是 advisory，不进入 Finding 台账、不改 G1–G3、不派生 `authorize-review`，
正式 REVIEW 的准入与 fail-closed 契约完全不变。中途才登记评审优化意图时，下一次调度评估即按
同一规则打开义务，主代理应在下一次重大决定前补这次真实认知。

## v9.16.0（2026-11-29）现场认知：确定性工程现场事实 + 方案挑战

认知不再只收到任务状态与主代理声明，还自动获得一块**只读、确定性、有界**的工程现场事实
（`copilot-site-digest/v1`，由 `context_engine.py site` 采集）：

- **采集范围**：Git 基线（HEAD/branch）、改动清单（有界、截断标记）、工作树**内容摘要**
  （`git diff HEAD` + 未跟踪文件**内容** sha256，用于判断工作是否变化；同尺寸或 mtime 不变的
  改写同样会改变摘要）、文件型证据复核（`consistent`/`drift`/`missing`/`too-large`/
  `unreadable`/`archived`/`sensitive-skip`，只读 sha 不读正文）与有限历史召回（Native Memory /
  Vault 正式区，最多 3 条，失败不阻塞）。
- **不完整即声明**：未跟踪文件按策略跳过敏感/过大/目录/符号链接/非普通文件，读取失败、读取
  中变化、超预算或超 50 项时明确标“现场采集不完整”并降级为 `partial`，不得读作“文件未变”。
- **零模型、零写入、可复现**：凭据类文件不读，任务账本（`state.json`、`SC*.raw.txt`、审计日志
  等 Copilot 自身产物）不计入现场摘要；文本不含时间戳与计数，同一现场逐字节相同，因此复用键
  （`review_subject_sha256`）仍然有效，不会因现场块引入重复付费。
- **口径分层**：明确区分**采集事实**、主代理**声明**与 SOL **推断**；推断必须写入
  `assumptions` / `unverified` / `challenges`，不得当作已核实证据。认知输出新增可选
  `challenges`（未验证前提、更简单替代、边界条件、回归面、测试缺口、过度设计），只作
  advisory、不是门禁、不派生工作项；阶段重点与 `cognition-prompt-v7` 同步要求“只在确有价值
  时挑战”。
- **衔接**：SessionStart 只读简报补充**最近一次已完成 CONSULT/PLAN 判断**（截断）与最多 2 条
  认知议程，并标注可能已过时、须按现场核对。T0–T3 / A–C–E 窗口、默认 `gpt-6.2-sol` + Astra
  单次兜底、零工具单轮、复用/退避与 G1–G3 语义全部不变；手动 `cognition-consult` /
  `cognition-plan` / `cognition-review` 默认也带现场块（`--site off` 关闭；本任务没有绑定
  工作区时自动降级为“无法采集现场”）。

## v9.15.0（2026-11-28）SOL 主导认知 + Astra 单次兜底

默认模型仍是 `gpt-6.2-sol`；这一次请求发生可明确归因的模型级/传输级故障（上游过载、
流中断/408、5xx、客户端超时、网络错误、响应不完整或模型身份不符、模型级 429）时，
`gpt-6.2-astra` 接管**同一次**认知调用（同一材料、问题、模式、`reasoning.effort="high"`、
零工具），结果标记 `requested_model` / `actual_model` / `fallback_used` / `fallback_reason` /
`primary_error` / `fallback_error` / `attempt_count` 并保留两次 trace 与用量。

认证（401/403）、凭据冷却、账户额度、请求构造 4xx、回答质量问题一律不回退；最多两次尝试，
不重试主模型、不找第三个模型、不切 Provider、不写默认模型；显式选择 Astra 时不反向回退，
退避窗口仍按 `provider + model + error_class` 隔离（主模型失败窗口在兜底成功时也登记），复用
只认实际产出模型且**兜底结论不复用**（保留审计/追踪/采纳/统计，下一次请求仍先试主模型，缺
`actual_model` 的旧记录按未命中）；T0–T3 / A–E 调度、零工具单轮与 G1–G3 语义不变。收口问题
模板补强为“目标/条件逐条满足/改动与目标一致/证据支持/假 PASS 风险/下一次验证”。

## v9.14.0（2026-11-28）默认认知模型回切 SOL

一次真实诊断调用验证 `gpt-6.2-sol` 可用（HTTP 200、上游模型回显一致、`effort=high`、零工具、
`SOL_CALL_OK`）后，默认认知模型由 `gpt-6.2-astra` 回切为 `gpt-6.2-sol`；Astra 保留为显式
可选（`COPILOT_COGNITION_MODEL`）。认知窗口、调度策略、零工具单轮与 G1–G3 语义不变。

## v9.13.1（2026-11-26）认知策略作用域分离

命令级 `--cognition` 只影响当次调用，任务级策略只能经 `start` / `cognition-policy` 持久化，
单次 `off` 不再静默后续 C/E 窗口。

## v9.13.0（2026-11-26）自主执行闭环与生命周期可靠性

- **用户回合成为可跟踪事实**：Stop 与 UserPromptSubmit 把原文写入任务目录
  `.user-inputs.jsonl`（`U<n>`，只记录不推断授权），`input --consume <U> --block-id <B>` 把
  真实授权落成 decision 并解除**对应**阻塞，`--dismiss` 记录不构成任务事实的原因；
  `unblock --from-input` 直接以该事件原文作为授权引用；`start` 对同 `task_id` 拒绝建立重复
  任务。`drive` 在存在可处置输入时返回续跑码 10，Stop 守卫优先要求处置输入
  （`[COPILOT 用户输入待处置]`）而不是直接续跑。
- **工作项领取按父会话归属**（`effective_owner`，子代理会话不参与绑定）统一，避免会话错位
  导致同一工作项被隐藏或重复派发；`drive` 把下一步写入 `state.next_step`
  （`copilot-next-step/v1`），跨回合与 xmc=3 上限后可由状态恢复，而不是依赖对话上下文。
- **认知义务补齐终态审计**：`finished_at`、`responsible`、`resolution_condition`、
  `disposition_basis` 与 `not-executed → missed` 事实，新增只读 `cognition-audit` 与
  `cognition-skip`（用户放弃／外部阻塞／被新计划取代），`_policy_suffix` 不再把 `off` 渲染成
  “允许自动执行”；`drive` 收口路径补传认知策略。G1–G3、认知 advisory、G4 退役与授权边界
  不变。

## v9.12.0（2026-11-26）认知分级与自动执行

认知调度改为 **T0–T3 分级**，等级由**用户原始意图**、目标、合同文字与状态事实确定性判定，
文件类型、工作项数量与默认 `risk=medium` 不能单独把任务降为 T0；`docs`/`mechanical` 若内容
涉及治理/架构/协作规则仍升级。窗口固定为 T0 无、T1 `A`、T2/T3 `A/B/E`，C 仍由事件触发。
`start --intent` / `intent --text|--file` 登记原始意图（`intent_sha256`，默认不可覆盖），材料
按阶段组织（A 原始意图与边界、B 调查事实与候选方案、C 新增事实与决策问题、E 最终结果与剩余
风险）。`auto` 策略下生命周期命令**自动发出真实请求**，每条命令至多 1 条义务，调用记录带
`tier` / `dispatch` / `cognition_family`，`cognition-stats` 重建为 expected / triggered /
invoked / succeeded / failed / reused / deferred / skipped / missed ＋ auto/manual ＋
等级/窗口/覆盖/采纳维度。义务、复用、失败、退避与门禁语义不变。

## v9.11.0（2026-11-25）认知自动调度与调用率优化

复杂度按**合同内容**判定——新增 `high-impact-scope` 信号（治理/规则/架构/协作/门禁类文字），
与任务类型解耦，`docs` / `mechanical` 任务不会因为文件类型被静默跳过；策略**随任务生效**
（命令行显式 > 环境变量 > 任务策略 > 命令默认，`start` 记录的默认 `auto` 对后续命令持续
有效，任务级 `off` 对 `drive` 也生效）；调度点收敛为生命周期命令，纯记录命令不隐式付费；
义务记录 `opened_by`，`cognition-stats` 输出 `lifecycle` 生命周期口径（含跳过原因与漏调
归因）。窗口关闭动作计入 `changes` 并落盘，漏调事实不会随内存副本丢失。

## v9.10.0（2026-11-25）认知命名收敛与 SOL 退役

命令与文件统一为 `cognition-*`（`cognition-consult` / `cognition-plan` / `cognition-review` /
`cognition-accept` / `cognition-schedule` / `cognition-stats`），旧 `sol-*` 命令与 `--sol`
别名已移除（解析阶段即拒绝，不保留跳转表）；状态里的 `sol_calls` / `sol_reviews` /
`sol_advisories` / `sol_backoff` / `sol_schedule` 只读兼容：不迁移、不回写。
v9.10.0–v9.13.1 期间认知通道只有 `gpt-6.2-astra`（`reasoning.effort="high"`、`standard`、零
工具单轮），没有 `--model` 开关，也没有失败回退；v9.14.0 起默认回切 `gpt-6.2-sol`，Astra
作为显式可选保留（v9.15.0 起同时是唯一单次兜底目标），退避窗口仍按 `provider + model +
error_class` 隔离，成功只清本模型。`evaluate` 的认知建议键为 `cognition`，知识交接用
`--target cognition`（旧 `sol` 归一）。

## v9.9.0（Astra 默认认知引擎迁移与调用效率优化，2026-11-25）

- **默认模型迁移**：所有认知入口（CONSULT / PLAN / 事件再咨询 / 收口判断 / THINK 别名）默认
  `gpt-6.2-astra`（`codex`、high、standard、Responses API、零工具单轮）。`gpt-6.2-sol` 只作
  显式兼容（`--model gpt-6.2-sol`），不自动回退、不在失败后切换；历史 SOL 记录、审计与历史
  文档只读保留。模型 ID 仍只存在于 `sol_review.py`。
- **模型身份入账与复用门**：记录/失败/审计/请求摘要带 `provider`、`model_key`
  （`codex:<model>`）；复用只命中同模型记录，缺模型归属的历史记录不被当成新模型响应。
- **退避按模型隔离**：`state["model_backoff"]`（`copilot-model-backoff/v2`），键
  `provider + model + error_class`；服务端 `Retry-After` 逐模型独立遵守，成功只清本模型。
  旧 `state["sol_backoff"]` 单例只读兼容，不继承给 Astra：SOL 过载不冻结 Astra，Astra 过载
  也不阻塞显式 SOL 调用。
- **调用语义分离**：纯登记/报告/合同命令默认 `advise`，自动执行只认命令行显式
  `--cognition auto` / `--sol auto`；修掉 `judgment` 无 `--sol` 时默认真发 CONSULT 的路径。
  `start` / `closure` / `drive` 保持默认 `auto`。
- **复用与指标**：复用键含 `task_id` + 归一化上下文 + 模型 + 提示词版本；命中写
  `sol_reuses`；`sol-stats` 增加 `by_model`（Token、耗时、重复调用）与 `reuse`。
- **完整性**：`incomplete` / `max_output_tokens` / 空文本仍记为失败；24000 输出预算与 300 s
  超时不变。未改 CPA 配置、OAuth、Provider 或模型路由。

## v9.7.1（认知记录与义务处置的终态闭环）

- **历史采纳只补可证明的结论**：`sol-accept --historical` 只为**已收口**任务开放，`pending`
  必须写明原因（`--reason` + 可选 `--reason-code`：`no-attribution` /
  `superseded-within-cycle` / `later-cycle-superseded` / `insufficient-record`），
  `accepted/modified/rejected` 也必须有任务内依据。重复执行完全相同的登记判 `duplicate`
  幂等返回（不追加历史、不改登记次数）；既有已决结论不被覆盖、不被降级为 `pending`；
  正常入口对 CLOSED 任务的拒绝不变。**不因代码已改、测试通过或任务 PASS 推断采纳**——
  无法归因的一律保留 `pending` 并写明理由，不以 pending 数量下降为目标。
- **义务终态处置**：窗口关闭时写 `disposition`（`completed` / `covered` / `skipped` /
  `failed` / `not-executed` / `unsettled`）+ `disposition_reason` + `disposition_at`，
  已有处置不覆盖。`not-executed` 的理由引用该周期的策略快照
  （`schedule.policy_snapshots[<cycle>]`，来自 `--sol` / `COPILOT_SOL_AUTO`）；**没有快照
  的历史义务记 `unknown`**，不用当前配置倒推。`due` 不等于强制调用：策略 `off`/`advise`
  下义务保持 due，但快照让事后能分清“策略关闭”与“漏调”。
- **未能调度留痕**：条件成立但本次没执行（SOL 锁被占用等）只累加 `deferrals` 与
  `last_deferral_reason`，义务仍 `due`，窗口关闭时进入处置理由；不静默清除、不冒充失败。
- **收口周期隔离**：义务带 `cycle`（1 + `reopen_history` 条数），窗口比较只在同周期内；
  授权重开后的收口判断不追溯覆盖上一周期的窗口，旧周期义务保持原周期与原事实。
- **不阻断**：处置与周期只进 `summary`（`dispositions` / `by_cycle` / `policy` /
  `cycle`）与 `sol-stats`（`dispositions`、`by_cycle`、`reopened_tasks`）观测值，不改
  `pending` / `missed`、不改 coverage 分母、不影响 G1–G3 与收口。历史义务可只读推导处置，
  不回写历史状态。
- **不变量**：G1–G3、`closure_readiness` 收口准入、E 前 `sol-accept`、PARTIAL 续跑、
  SOL advisory、REVIEW 仅用户明确要求、G4 退役、零工具单轮、Provider/模型/凭据与授权
  边界全部不变；本轮未获推送、发布或系统配置修改授权。

## v9.7.0（SOL 主动认知与实战决策闭环）

- **复盘依据**：对 2026-11-22–11-23 的 40 个任务、68 次 SOL 调用（447k tokens、累计 4,618.6 s）
  做了逐条核对。问题不是“SOL 判断质量差”，而是四个确定性缺陷：材料不带历史判断（同一问题
  重复付费）、收口后仍追加 B/D 窗口（7 次非收口调用发生在收口判断之后）、
  `blockage-change`/`repeated-work-failure` 没有事件身份与专属问题、34 次已完成调用
  的采纳结果不可见。
- **可选议程**：CONSULT / PLAN 的输出契约新增可选 `agenda`（1–6 条，固定类型：核心问题、
  错误前提、遗漏风险、完成条件补充、取舍、最值得验证的事实、关键反例），SOL 只给一句话级
  认知提示；`governance.evaluate` / `status` 只读呈现 `sol_agenda`，不派生工作项、不进计划
  SHA、不影响 G1–G3。议程缺失时输出契约与旧调用方完全兼容。
- **认知连续性**：调度材料新增“上次 SOL 判断与采纳”（最近三次的判断、采纳状态、决策与
  实际差异）与“未处理议程”；`build_prompt` 也注入同样的事实段。差异行补充新增决策与
  未解除阻塞变化，避免同一事实被反复提问。材料口径升为
  `copilot-sol-schedule-materials/v3`（参与收口验证摘要，旧 E 结论按既有规则失效）。
- **收口顺序**：同一收口周期（合同 + 重开次数）已有收口判断后，不再推荐 B 规划或 D 里程碑；
  被收口覆盖而仍未执行的 B/D 义务按 `skipped/closure-covered` 结算，不再误记为漏调。升级型
  事件（重规划、风险升级、合同修订、重开等）仍可打开新的 C 窗口。
- **事件质量**：`blockage-change` 只由“新的或实质变化的未解除阻塞”触发，单纯解除阻塞不再
  制造事件；`repeated-work-failure` 保持每阶段一次（第 2、3+ 次失败），两者都有专属问题，
  普通测试失败与常规进展不触发。
- **采纳可见**：`evaluate` 输出 `sol_pending_acceptance`，`status` 提示未回填的已完成认知
  调用并给出 `sol-accept` 入口（只提示、不阻断）；E 收口的采纳门语义不变。
- **可观测值**：`sol-stats` 新增 `agenda`（有议程的调用数/条数/未处理条数）、
  `pending_acceptance`、`post_closure_calls`（收口后仍发生的非收口认知调用，应为 0）；
  schema 升为 `copilot-sol-stats/v2`，明确这些观察值不证明判断价值。
- **经验闭环**：`context_engine.py capture` 的候选草稿包含任务内 SOL 判断与采纳痕迹
  （含议程与证据溯源），并注明“任务内事实，不是可复用结论”；不写 Vault、不替代知识写入授权。
- **不变量**：G1–G3、`closure_readiness` 收口准入、PARTIAL 续跑、SOL advisory、REVIEW 仅用户
  明确要求、G4 退役、零工具单轮、Provider/模型/凭据配置与授权边界全部不变。

## v9.6.2（统计口径修正、SOL 锁等待有界、文档与死代码收敛）

- **覆盖率口径修正（P1 缺陷）**：任务级窗口（A 启动 / B 规划 / E 收口）的分母是“本任务是否
  适用”（0/1），分子过去却取满足义务的条数——多轮 reopen 的多次收口判断会得出
  `rate=3.0`（3 次收口 ÷ 1 个任务）。现按任务计 1 次（满足＝真实执行或复用），义务条数与
  执行/复用/跳过/漏调的分项仍完整保留在 `by_family`；`totals` 新增 `closure_eligible_tasks`。
- **事件分母**：C 事件窗口按“每出现一次事件 → 一个适用窗口”计数，合理跳过（合同修订、
  被新窗口取代、任务已关闭）不再进入分母，与 `_expire_superseded` / `sync` 的口径一致。
- **自动调度锁等待有界**：此前文档承诺“有界执行”，但自动路径从不传 `--lock-timeout`，
  实际会无限等待另一进程的 SOL 请求。现在自动路径固定带上限
  （`AUTO_LOCK_WAIT_S` 默认 120 s，`COPILOT_SOL_LOCK_TIMEOUT` 覆盖）；拿不到锁时义务保持
  `due`、不付费、不阻断工程命令。`sol-review` 也接受同一参数。
- **文档/帮助与实现对齐**：生命周期命令在 `--sol auto` 下会顺带执行 1 条义务，不再宣称
  “所有命令都不调用模型”；收口顺序统一写成 最终验证 → E → `sol-accept` → G1–G3；D 里程碑
  级别为 `recommended`（不是 `optional`）；风险只影响认知准入、REVIEW 仅用户明确要求；
  钩子的 `0/2`（Stop，fail-closed）与 `exit 0`（SessionStart/UserPromptSubmit）分开描述。
- **死代码收敛**：删除零引用且无动态访问的常量/别名/助手（`DEFAULT_BUDGET_S`、
  `TERMINAL_OBLIGATION_STATUSES`、`EVENT_SCHEMA`、`open_obligations`、`describe`、
  `SOL_EVENT_ORDER`、`SOL_DYNAMIC_EVENTS`、`SOL_EVENT_FAMILY`/`event_family`、
  `COMPLEXITY_LEVELS`、`NON_SIMPLE_TASK_KINDS`、`LEGACY_ASSIGNEES`、
  `QUALITY_ACCEPTANCE_STATUSES`、`REVIEW_ATTEMPT_RE`、`TERMINAL_PHASES`、`_bool`、
  `add_admission_triggers`、`list_sol_think_calls`、`ACCEPTANCE_EVIDENCE_STATES`、
  `record_sol_advisory*`、`SCHEMAS`、`_optional_text`、`_action_fingerprint`、
  `LEGACY_THINK_SCHEMAS`、`_brief`）；`legacy/` 与历史审计/状态读取兼容不动。
- **性能**：SOL 网络栈（`urllib.request`/`ssl`/`http.client`/`email`）改为请求路径内惰性导入；
  同机交替 A/B 中位数（先 `compileall`，每条命令 `-B`）：`import copilot_dispatch`
  98.2 → 80.0 ms，`status` 155 → 127 ms、`closure-check` 133 → 110 ms、`sol-stats`
  129 → 112 ms、`handoff` 149 → 132 ms。
- **不变量**：G1–G3、收口顺序与 `closure_readiness` 准入、PARTIAL 续跑、SOL advisory、
  REVIEW 仅用户明确要求、G4 退役、Provider/模型/账户配置全部不变。

## v9.6.1（收口时序：最终验证完成才执行收口 CONSULT）

- **为什么改**：v9.6.0 的 E 准入只看“工作项是否耗尽”（`all_done`），`_sol_schedule_step`
  又固定传 `gates_passed=False`，于是最后一个工作项一关闭就可能立刻执行收口 CONSULT——
  而合同要求的测试、最终证据、条件核销甚至 G1–G3 还没完成，SOL 拿到的是不完整的收口材料。
- **统一准入**：`governance.closure_readiness()` 是 E 与收口的唯一准入，先查便宜事实
  （工作项终态、条件核销、证据、合同必要测试的执行痕迹、重开后无进展、开放 finding），
  再算确定性门禁（不含质量报告的用户接受，它属于 ZCode 验收之后的用户一步）。
- **验证摘要**：`closure_verification_digest()` 只取验证事实的 `sha256[:16]`，作为 E 义务的
  instance。义务与当前摘要不符时拒绝付费；同一摘要再到达判 `reuse`；重跑测试或新增/修订
  证据后摘要变化，旧 E 结论不再覆盖新结果。
- **入口一致**：`drive` 在缺口时返回 `EXIT_EXECUTE` 且不执行 E；`closure --close`、手动
  `sol-consult --stage closure`、`close_task` 都拒绝绕过；回填命令只更新义务。`evaluate`
  的 `continuation` 在缺口时给出 `verify` 动作与阻塞原因。
- **验收顺序强制**：E 执行后必须先有 ZCode 的 `sol-accept`（accepted/modified/rejected 任一）
  才能收口——`closure_acceptance_pending()` 让 `close_task` 失败关闭、`drive` / `closure
  --close` 停在 `EXIT_EXECUTE` / `EXIT_CONTINUE` 并打印命令。裁决不是 SOL 批准权，也不替代
  用户对质量报告的接受。
- **材料口径进摘要**：`MATERIALS_SCHEMA` 参与 `closure_verification_digest()`，材料生成口径
  变化（例如合同正文来源修正）即可让旧 E 结论停止覆盖新结果；材料内自报口径版本。
- **测试证据可核对**：`evidence --capture-cmd` 现在真的把命令写进证据记录（此前该字段是死的），
  合同声明命令按词元顺序匹配（允许 `-B` 等运行器参数），自述“测试已通过”不算执行痕迹。
- **不变量**：五阶段架构、G1–G3、PARTIAL 续跑、SOL advisory（E 不是门禁、不需 SOL PASS）、
  REVIEW 仅用户明确要求、G4 退役、模型/Provider 配置全部不变。

## v9.6.0（SOL 生命周期主动调度：义务化、有界执行、覆盖率统计）

- **为什么改**：v9.0–v9.5 的 SOL 建议是纯函数输出，只在 `start`/`status`/`drive`/
  `review-admission` 打印；建议命令带 3 处占位符，`_run_sol_channel` 又要求
  `--materials`/`--question`，于是“应当调用”从未进入任何状态，事后也无法区分“没建议”
  与“建议了没执行”。`drive` 在 PASS 分支直接收口，收口 CONSULT 结构上不可达。
- **调度义务**：新增 `scripts/sol_schedule.py`（纯函数、零网络、零状态写入）。每次生命周期
  判断物化为义务（family A–E / event / instance / 合同指纹 / level），写入
  `state.sol_schedule`；窗口只按已持久化事实关闭，漏调由关闭时的事实派生。
- **有界自动执行**：`start`/`plan`/`record`/`rerun`/`criterion`/`judgment`/`evidence`/
  `report`/`accept`/`decide`/`block`/`unblock`/`finding`/`contract`/`reopen`/`closure` 与
  `drive` 在回填后做一次有界调度步：最多 1 条义务、1 次请求，并由
  `AUTO_LOCK_WAIT_S`（默认 120 s，`COPILOT_SOL_LOCK_TIMEOUT` 覆盖）限制锁等待；拿不到
  锁时义务保持 `due`、不付费、不阻断。`--sol auto|advise|off` 控制策略，非 recommended
  义务只提示，读命令永不执行。
- **PLAN 准入唯一口径**：`plan_admission()` 不再由工作项数量单独决定（方案类类型、声明
  触发、中/高复杂、≥2 工作项任一），并默认读取任务自己声明的触发因素。
- **六类动态事件可归因**：`material-evidence-change`（finding 复现 / 条件回退）、
  `decision-point`（新登记的显式决策，`add_decision` 写入 `decision_id`）、
  `risk-escalation`、`replan-history`、`scope-changed`（合同指纹变化）、`reopened`。
  调用记录持久化 `sol_event_snapshot` 与 `closure_key`，事件比较与收口周期去重以真实
  记录为基线（合同修订后仍与旧基线比较，才能判为 scope-changed）。
- **里程碑与收口接线**：D 从“仅 high”扩到 medium/high（完成后 ≥2 项或 ≥1 项且条件已核销），
  级别 `recommended`（`auto` 下自动执行 1 次）；`drive` 的 PASS 分支与 `closure --close`
  先消费 E 窗口、再要求 `sol-accept`，然后收口
  （`closure.sol_entry` 区分 `drive` / `closure-command` / `zcode-native`）。
- **去重、并发与降级**：同一 (合同, family, event, instance) 只有一个义务；同一 subject
  复用不重复付费；`task_lock(timeout)` 拿不到锁即放弃本次执行（义务保持待执行）；失败记录
  真实原因并继续，前置条件连续失败 3 次后终止该义务。
- **统计**：`sol-stats` 输出显式分母的覆盖率、事件分布、采纳分布、tokens 与延迟；建议、
  执行、复用、跳过、失败、漏调、未登记分开统计。覆盖率不是门禁。
- **不变量**：SOL 零工具单轮、advisory、G1–G3、ZCode 唯一工程执行与技术决策主体、REVIEW
  仅用户明确要求、授权边界、模型与 Provider 配置、G4 退役状态全部不变。

## v9.5.1（宿主集成修正：startup 恢复、钩子可发现性、工作单条件归属）

- **SessionStart matcher 含 startup**：宿主只在全新会话发 `source=startup`；匹配器为
  `startup|resume|compact`。startup 只给只读指针（不注入任务正文、不自动绑定、不强制
  续跑），resume/compact 且绑定本会话时仍给完整快照。
- **状态文件位置是硬条件**：任务必须位于 `<workspace>/.copilot-tasks/<task>/state.json`，
  三个钩子只扫描该目录；`start` 对目录外路径给出提示。
- **工作单条件归属**：`work_order` 优先使用本工作项 `target_criteria`（`AUTO-C<n>` 次之），
  多条件工作项提示“还对应 Cx、Cy”，不再一律写 C1。
- **交办次数跨过期租约累计**：中断后被其它会话接管仍记第 2 次；主动释放/完成后重新领取
  从 1 计数。
- **不变量**：G1–G3、PARTIAL 强制续跑、SOL-first advisory、授权边界与 G4 退役状态不变。

## v9.5.0（持续推进：调度领取、恢复提示与阻塞边界）

- **调度领取（claims）**：`drive` 在 RUNNING 阶段把工作项领取落盘（`claims`：owner 会话、
  `claim_id`、`expires_at`、`handoff_count`；默认 TTL 1800s，`COPILOT_CLAIM_TTL` 可调）。
  同一工作项不会被两个会话同时领取；其它会话的有效租约不抢占，到期自动回收；`record` /
  `rerun` / 条件 `met` / `block` 自动释放。**领取是交办事实，不是执行证明**，工作项终态
  仍以 `status` / `result` / 证据为准。只剩通用 `AUTO-NEXT` 兜底且具体缺口已被其它会话
  领取时，`continuation.action=wait`（`required=false`）且 `drive` 返回 11，不重复规划。
- **计划目标条件**：`plan` 工作项可声明 `target_criteria`（必须真实存在于合同），用于领取
  去重、阻塞自动归属；该字段不进入计划摘要，native dispatch 的计划指纹保持不变。
- **UserPromptSubmit 逐回合提示**：`install` 写入 Stop / SessionStart / UserPromptSubmit
  三个事件；`user-prompt` 只读列出**本会话负责**的未闭合任务（含 BLOCKED 的 reason/needs）
  与授权判断规则；其它会话/未绑定的旧任务不逐回合展开、也不重复披露（现场与阻塞原因由
  SessionStart 指针披露一次），本会话另有任务时它们只占一行计数。归属无法确认
  （`session.json` 损坏，Stop 会 fail-closed 拦截）的任务仍逐回合提示；宿主未给会话标识时
  只有**恰好一个**候选任务才当作本会话的展开，多个候选只报数量、让先 `status --json`
  核对归属（与 Stop 同一口径：不按“最近更新”替会话选任务）。
  用户本回合补齐授权/决策时，先用其原话登记 `unblock --by user --quote "<原话>"`，再
  `drive` 继续；提示本身不是用户新指令，也不构成授权。没有本会话任务时不注入。
- **恢复可发现性**：SessionStart(startup|resume|compact) 对本会话绑定任务注入完整快照，startup 只给指针；
  或重启后会话标识变化时只注入只读指针（任务阶段、可执行项、阻塞原因/需要、归属标注），
  不绑定、不接管、不强制续跑。快照与 status 均显示阻塞原因与所需条件。
- **阻塞边界与解除来源**：仍有可执行工作项时，`block --scope task` 被拒绝，必须显式
  `--force` 并记录 `ready_at_creation` / `forced_scope`；单项授权缺口走 `--work-item`。
  `unblock --by user` 必须同时给出 `--quote`，状态记录 `resolved_by`、
  `authorization_source=caller-declared` 与原话，供审计核对。
- **不变量**：G1–G3、PARTIAL 强制续跑、SOL-first advisory、证据完整性、授权边界、ZCode
  唯一工程执行主体与 G4 退役状态全部不变。

## v9.4.0（2026-11-21）项目上下文与长期记忆衔接

- **背景**：Copilot 已有合同/条件/证据/状态，但“这是哪个项目、以前确认过什么、压缩恢复
  后丢了什么、子 Agent 需要知道什么、这次经验该不该沉淀”仍靠模型自觉：原生 Memory 只在
  主会话每轮注入，子 Agent 实测不继承 Memory/AGENTS，`knowledge_handoff.py` 只校验渲染，
  SessionStart 快照不含项目身份与工程基线。
- **新增**：`scripts/context_engine.py` 的 `resolve` / `recall` / `pack` / `capture`——
  `sha256[:16]` 项目记忆定位、白名单有界召回（零命中/失败/截断可区分，文件集摘要 + TTL
  缓存）、三档字符上限上下文包（self 12k / sol 8k / subagent 5k）、带任务与证据溯源的
  候选草稿；零模型调用、无网络、不建记忆库。
- **接线**：SessionStart(resume|compact) 快照追加项目现场/Memory 可用性/召回与交接命令，
  只读且失败省略；`status` 人工输出加非阻断提示，JSON 契约不变；`docs/CONTEXT-ENGINE.md`
  记录四层职责、数据流与 C1–C10 验收映射。
- **边界**：不接管宿主记忆抽取、不改知识库写入规则、不自动在 `start` 强制召回、不新增
  Provider；G1–G3、PARTIAL 续跑、SOL-first advisory 与 G4 退役状态不变。

## v9.3.0（2026-11-21）治理一致性与续跑绑定加固

- **背景**：v9.2.0 之后对治理主链路做了一次自审：合同可被“改写成更弱表述”绕过完成条件，
  条件核销后包装项仍 pending 导致永不 PASS，重开后旧 PASS 可立即复用，多阻塞共用一个
  `blocked_by` 字段，Hooks 在命令失败/只读命令后也绑定会话，SOL 单轮复用键对材料空白与
  模板变化不敏感。
- **合同修订授权门**：`amend_contract` 改为净未核销条件计数（不含 PWW 接受条件），净减少
  或 `test_policy.required` 由真变假视为破坏性修订，必须 `authorized_by="user"`；历史记录
  新增 `authorized_by`、`previous_criteria_sha256`、`removed_criteria`、
  `test_policy_weakened`。改写措辞仍留审计痕迹但不要求授权。
- **条件-包装项同步**：`_sync_criterion_work_items` 在条件 met 时把无可执行结果的
  `AUTO-C<n>`（或 `targets` 含该条件的自动项）置为 `dropped` 并记 `auto_closed_for`；
  条件回退时重开。计划内业务工作项与已开工包装项不受影响。
- **重开进展基线**：`reopen` 记录 `_progress_snapshot`（证据数、终态工作项、条件状态）；
  `_reopened_without_progress` 在 `evaluate` 与 `close_task` 两处 fail-closed，无实质进展
  时返回 PARTIAL / 拒绝收口；旧记录无基线时退回严格时间戳比较。
- **多阻塞与恢复家族**：`resolve_block` 只在没有其它未解除 block 引用该工作项时恢复，
  否则更新 `blocked_by`；`derive_work` 对 `AUTO-R-*` 逐层剥前缀并归一到
  `AUTO-R-<base>-R<n>`，避免重启后嵌套膨胀。
- **Hooks 绑定加固**：`copilot_dispatch.py` / `copilot_auto.py` 只在命令成功（0/10）且非
  只读后 `touch_session`；只读集合新增 `quality`，`evidence` 无 `--add/--drop`、`contract`
  无 `--amend` 视为只读；`find_tasks_root` 遇 `.git` 停止，不再继承祖先工作区任务；
  `session-start` 只处理 `bound` 与 `corrupt` 绑定，未绑定异常不注入；摘要按行截断；
  `check` 捕获任何异常后按 fail-closed 退出 2 并记录 `internal-error`。
- **SOL 与 CLI**：`review_subject_sha256` 对材料 `strip()` 后哈希并把
  `prompt_template_sha256()` 纳入 subject；`--force` 优先于复用判定；`_is_local_cpa_url`
  拒绝 query/fragment 与 `/v1` 之外路径；`plan`、`finding`、`accept`、`reopen`、
  `contract --amend` 统一返回 `EXIT_CONTINUE`。
- **不变量**：G1–G3、PARTIAL 强制续跑语义、SOL-first 生命周期与 advisory 边界、零工具
  单轮、G4 退役状态与授权边界均未改变。

## v9.2.0（2026-11-20）ZCode 原生恢复衔接与上下文瘦身

- **SessionStart 恢复注入**：`copilot_stop_guard.py session-start` 只处理
  `source=resume|compact`，对绑定本会话且 `continuation.required=true` 的任务注入一段只读
  快照（阶段、未闭合条件、续接命令）；不写状态、不消费 Stop 次数，异常退出 0；`install` /
  `uninstall` 同时维护 `Stop` 与 `SessionStart`。
- **SKILL 瘦身**：版本沿革外移到本文件，SKILL.md 84,291 → 56,707 B（−32.7%），规则与命令面
  未删减。
- **宿主实测**：headless `--resume` 确认宿主拼接恢复快照并继续由 Stop 守卫续跑（共 44 次
  请求、3.33M input tokens，不宜无预算复跑）；`compact` 与 GUI 新会话未单独复现。

## v9.1.0（2026-11-20）SOL 采纳记录与证据关联

- **背景**：v9.0.0 的 `sol-accept` 只记录 status/note/reason，实际任务中出现“建议已记录、
  决策已发生、但采纳记录没有关联 E1/E2 等证据”的追溯缺口。
- **记录 v2**：`copilot-sol-acceptance/v2` 新增 `decision`、`rationale`、`delta`、
  `evidence_refs`、`source_refs`、`evidence_note` 与 `advice_ref`；原建议沿 `call_id`
  引用，不复制正文；旧字段与旧 CLI 参数保持可用。
- **证据解析**：登记时逐条判定 `linked` / `unresolved` / `archived`，未登记或归档引用
  只作待核引用，不自动补登记、不进入正式证据链；来源定位只记录，不冒充已核验证据。
- **非阻断提示**：缺实际决策、缺理由、modified 缺差异、暂无证据、引用未登记/已归档时
  输出 warnings 与中文提示，登记成功、退出码 0，不改变阶段与 G1–G3。
- **统计**：`sol_cognitive.acceptance_quality` 分开报告完整率与证据关联率，并披露
  source-only、无证据、待核、归档与排除的旧版记录数；原四态与 `adopted` 不变。
- **历史兼容**：旧采纳记录只读可读、不计入质量分母、不迁移、不重写、不重放已 CLOSED 任务。
- **不变量**：SOL-first 生命周期、零工具、单轮、advisory、G1–G3、授权边界均不变。

## v9.0.0（2026-11-20）SOL-first 默认认知引擎

- **模式**：`SOL_MODES=("CONSULT","PLAN","REVIEW")`；`THINK` 只作读取别名归一到 CONSULT；
  CONSULT / PLAN 与 REVIEW 共享单轮零工具管线、`sol_calls` 记录与审计。
- **生命周期**：起点 CONSULT（understanding）→ 调查后 PLAN（planning）→ 新证据/方案失败时
  动态 CONSULT（development）→ 高复杂阶段复盘（stage）→ 收口综合判断（closure）。
- **路由**：`--task-kind` 16 类；简单/机械类型（trivial/mechanical/docs/format）0 调用，
  未声明按 `standard` 非简单处理；没有硬性次数或 Token 上限，重复调用需说明决策价值。
- **采纳与统计**：`sol-accept` 记录 accepted/modified/rejected；`review-metrics` 的
  `sol_cognitive` 输出覆盖率、重复率、采纳、usage/latency（缺失标 `unavailable`）。
- **降级**：CONSULT / PLAN 失败登记后退出码 0，不阻断工程推进；REVIEW 失败仍非零。
- **不变量**：零工具、单轮、`gpt-6.2-sol` + `high` + `standard`、CPA `127` 出口；
  G1–G3、授权边界与 G4 退役状态不变。

## v8.5.0（2026-11-19）PARTIAL 强制续跑与按工作项阻塞

- **背景**：`ad-opt-sdk-2026-11-19` 未建立状态机，以自由文本阶段报告收束；机制上任何
  未解除 block 都会冻结全部工作，`report` 恒返回 0。
- **续跑判定**：`evaluate` 输出 `continuation`；`record`/`rerun`/`criterion`/`report`/
  `block`/`unblock` 以 `EXIT_CONTINUE=10` 提示仍有下一步；`drive` 只在真实等待时退出 11。
- **按工作项阻塞**：`block --work-item` / `--criterion` / `--scope task`；单项缺授权不再
  冻结整个任务；`unblock` 自动恢复冻结项；整体 BLOCKED 需全部剩余工作受阻。
- **派生收敛**：阻塞条件不派生 `AUTO-C<n>`；已有 `AUTO-REPLAN` 时不再重试同一路径。
- **不变量**：G1–G3、SOL 语义、授权边界、G4 退役状态不变。

## v8.4.0（2026-11-18）SOL 默认认知引擎 THINK

- **模式收敛**：`SOL_MODES=("THINK","REVIEW")`；CONSULT / PLAN 只作为历史别名读取并归一
  到 THINK；`sol-advisory` 命令移除，新入口 `sol-think`。
- **触发**：简单任务 0 调用；中高复杂任务形成初步理解后建议一次 THINK；只有升级型信号
  （`risk-high` / `replan-history` / `reopened`）或合同修订才追加。
- **REVIEW**：只在 `review-admission --review-request`（用户明确要求）时建议；不再由风险
  或收口阶段自动派生。
- **输出与降级**：`copilot-sol-think/v1` 九段结构化判断；THINK 失败只登记并返回
  `status=unavailable`（退出码 0），REVIEW 失败仍非零。
- **不变量**：零工具、单轮、`gpt-6.2-sol` + `high`、CPA `127` 出口；G1–G3、授权边界与
  G4 退役状态不变。

## v8.3.0（2026-11-18）SOL 主动介入策略

- **问题**：v8.2 的准入只有“风险标签 + 门禁是否全绿”，门禁一旦有缺口就一律
  `not_needed`，导致多模块、跨层、高风险任务在整个开发期都不会调用 SOL；`evaluate` 只在
  PASS 且 `risk=high` 时给一句可选提示。没有复杂度判断，也没有“已咨询过”的覆盖判断。
- **复杂度**：新增 `review_policy.task_complexity`，只用状态事实：`risk-high`、
  `declared-trigger`、`multi-module`（证据跨 ≥2 目录）、`multi-action`（计划 ≥4）、
  `interdependent`（依赖边 ≥2）、`replan-history`、`reopened`。0 信号 low，1 个 medium，
  ≥2 个 high；只统计计划内工作项，治理派生的 `AUTO-*` 不计入。
- **主动介入**：`review_policy.sol_advice` 给出 `none` / `reuse` / `consult` / `plan` /
  `review`，绑定建议模式与阶段；`review-admission`、`evaluate`（`sol` 字段）与
  `drive`/`status` 展示，不派生工作项、不改变阶段。
- **覆盖与追加**：按合同指纹判定覆盖；升级型信号（`risk-high` / `replan-history` /
  `reopened`）新出现或合同修订才允许追加一次；结构变化不诱发重复调用。调用记录新增
  `risk` / `complexity` / `complexity_signals` 快照。
- **不变量**：G1–G3 与 fail-closed 不变；SOL advisory、零工具、单轮、不自动重试；G4 不存在；
  ZCode 唯一工程执行与技术决策主体。

## v8.2.0（2026-11-18）SOL 与 G1–G3 融合

- **单一记录流**：三模式成功/失败记录统一写入状态 `sol_calls`（`call_id` / `mode` /
  `prompt_version` / `evidence_digest`）；历史 `sol_reviews` / `sol_advisories` 只读兼容，
  不迁移、不改写、不重复计数。审计统一 `sol-audit.jsonl`，互斥统一 `.sol.lock`，记录 ID
  统一 `SC`。
- **管线收敛**：`build_prompt` 取代 `build_materials` / `build_advisory_prompt`；
  `record_sol_call` / `record_sol_call_failure` 取代四套按模式复制的登记函数（历史函数名
  保留为薄封装）；`_sol_channel_config` 只保留原始输出目录、文案与预检 schema。
- **共享上下文**：提示词自动注入目标、完整合同正文（`done_criteria_text` 与边界）、条件、
  工作项与证据登记摘要。旧实现误读不存在的 `contract["text"]`，合同正文实际从未提供给 SOL；
  本版修正并把该事实进入复用键。
- **确定性优先**：`review-admission` 增加门禁感知的 `recommended_action`；门禁有缺口时
  `not_needed`，全绿后按风险给出建议；`decision` 保留风险策略原义以兼容旧输出。
- **复用键**：`PROMPT_VERSION` + 模型/推理强度 + 目标 + 合同正文/边界 + 条件描述 +
  证据集合摘要 + 材料（辅助分析另加模式与问题）。条件状态变化不失效。
- **不变**：G1–G3 语义与 fail-closed；SOL advisory、零工具、单轮、不自动重试；ZCode 唯一
  工程执行与技术决策主体；G4 不恢复。

## v8.1.0（2026-11-18）GPT-6.2 SOL Edition

- **模型升级**：SOL 统一 `gpt-6.2-sol`（Responses API `/v1/responses`，本机 CPA `127`
  出口），不再使用 `gpt-6.1-sol`，不静默回退其他模型或别名。
- **推理强度**：CONSULT / PLAN / REVIEW 统一 `reasoning.effort="high"`、
  `reasoning.mode="standard"`；`validate_effort` 只接受 high，拒绝 low/medium/xhigh/max。
  上游回显 `model` / `reasoning.effort` / `reasoning.mode` 不一致即拒绝消费（退出码 9）；
  回显缺失时记录 `reasoning_verified=false`，不推测成功。
- **恢复建议性 CONSULT / PLAN**：新增 `copilot_dispatch.py sol-advisory --mode
  CONSULT|PLAN`；输出 `copilot-sol-advisory/v1`，写入状态 `sol_advisories` 与
  `sol-advisories/`，审计 `sol-advisory-audit.jsonl`。不进入 Finding 台账、不影响 G1–G3、
  不阻断任务；DECIDE 不恢复。
- **Responses API 兼容**：不发送 `temperature`/`top_p`/`top_logprobs`/`logprobs`，不请求
  logprobs include；保持单请求（`store=false`，无 `previous_response_id`）。响应中的
  `tools`/`tool_usage` 回显非空按安全事件拒绝。
- **可追溯性**：审计与任务记录新增 `request_id` / `trace_id`（CPA）/ `response_id`、
  `reasoning_resolved` 与 `reasoning_verified`。
- **不变**：零工具、单轮、不自动重试/换 Provider/二审；G1–G3、证据完整性、PWW 接受、
  授权边界与 ZCode 唯一工程执行/技术决策主体均不变。

## v8.0.0（2026-11-17）G4 Retirement Edition

- **G4 正式退役**：删除 `g4_attest.py`、`g4_shadow.py`、`test_execution.py`、
  `review_output.py` 与 `native_bridge` 复核校验、`native_agent.py review/review-context/
  capability`、`copilot_auto` 复核 ingest、`AUTO-G4*` 派生与宿主能力拒绝码。不再产生
  `g4_eligible`、G4 PASS、G4 BLOCKED 或 `host_capability_missing`。
- **门禁收敛**：`closure_check` 只返回 G1/G2/G3；Finding 台账门禁对所有风险等级生效
  （保留原 G4 的“未闭合 blocking/major 阻断收口”职责）；高风险任务不再要求 native 后端。
- **SOL 统一承接**：高风险建议执行一次 SOL 零工具单轮复核（advisory，不构成门禁）；
  `review_policy.admission` 与 `sol_review.admission` 的 high 分支返回
  `recommended` + `scope=sol`。
- **历史只读**：`native_reviews` / `review_attempts` / `g4_attestations` 与
  `authority=authoritative` 字段原样保留；历史 G4 BLOCKED 不改写为 PASS。
- **未放宽**：G1–G3、fail-closed、证据完整性、PWW 接受、授权与安全边界不变。

## v8.0.1（2026-11-17）SOL 安全与可靠性加固（历史）

v8.0.1 只收紧 SOL 安全与可靠性（错误详情脱敏、base_url 绕过、advisory 提级、重复付费
防护、台账幂等、ID 唯一、dry-run 校验），不改变任务合同、G1–G3 与授权边界。
细节见 `legacy/` 与 Git 历史（f62f375 / c44c13a / 20db0ba）。

## v7.0.0（2026-11-17）SOL Review Edition（历史）

- **原生多轮 Reviewer 退役**：普通复核不再派发只读子代理、不再创建 review attempt、
  不做多轮重入；`native_agent.py review`、`review-context` 与原生复核 ingest 只接受
  `risk=high`（G4），其他风险返回 `native_review_retired`。
- **SOL 零工具单轮复核恢复**：新增 `scripts/sol_review.py` 与
  `copilot_dispatch.py sol-review`。复用既有本机 CPA `127` 出口与 `gpt-6.1-sol`
  （`reasoning.effort=high`），不新增 Provider/账户/密钥/付费方案；请求体不含工具定义，
  `tool_choice="none"`；一次调用只发一次请求，失败不重试、不换 Provider、不自动二审。
- **建议性 findings**：SOL findings 以 `advisory` 进入 Finding 台账；主代理修复并定向
  验证，误报可用 `finding --status dropped --note` 驳回；G4 的 `authoritative` findings
  仍不可被驳回。`sol_reviews` 与 `native_reviews` 严格分开，SOL 不会产生 `g4_eligible`。
- **`review-admission` 改为 SOL 建议**（not_needed/optional/recommended）；普通任务的
  `review_stops`/多轮重入不再参与。G4 链路与 fail-closed 条件不变。
- **G4 仍 BLOCKED**：当前 ZCode 3.18.2 没有内置精确只读载体，正式 G4 结论不变。

## v6.0.0（2026-11-12）ZCode Autonomous Development Edition

- **SOL 退役**：活动执行路径不再有 `gpt-6.1-sol` 调用、SOL 决策节点、等待 SOL 返回的状态
  门禁、仅为 SOL 服务的调度/重试/配额代码。`call_gpt.py`、`review_ledger.py`、
  `reply_protocol.py` 移入仓库 `legacy/`，不再分发；历史调用记录、REVIEW 裁决、任务台账、
  证据与 SHA-256 原样保留，经 `legacy-status` 只读查看。
- **ZCode 原生 Agent 成为唯一工程执行与技术决策主体**：计划、拆分、实施、调试、测试、
  验证与复核组织都由 ZCode 决定；Copilot 只做本地治理。
- **状态机收敛**为 RUNNING / PARTIAL / PASS / BLOCKED / CLOSED，移除 `pending_call`、
  `quota`、`round_seq`、`budget`、`pass_pending` 等远程判定字段；v1/v2 状态只读。
- **PARTIAL 持续推进**：本地派生 `AUTO-C<n>` / `AUTO-R-<id>` / `AUTO-G4` / `AUTO-REPLAN` /
  `AUTO-NEXT`，禁止因轮次、预算、费用、等待模型、重复评审、子 Agent PARTIAL 或普通失败停止。
- **CONSULT / PLAN / REVIEW 重新定位**：本地工作模式；PLAN 由 ZCode 决定并只被记录；正式
  REVIEW 仅在用户明确授权时进行，不是普通开发门禁。
- **G1–G4 保留**：G4 仍要求原生独立只读复核、宿主记录重核、目标摘要绑定与 fail-closed。
- **证据/审计保留**：先登记后引用、SHA-256、文件重读校验、脱敏采集、只增不改的 history、
  收口不可改、reopen 保留旧 closure 快照。

## v6.3–v6.12.0（2026-11-13～11-17）复核收敛与宿主能力沿革（历史）

v6.12.0 是 G4 宿主能力校验与调度收敛专项：

- **宿主现场复核（ZCode 3.18.2）**：工作区只读 Profile 真实加载并生效——`profileSnapshot`
  记录 `tools=[Read,Grep,Glob]`、`disallowedTools` 含 `Write/Edit/Bash`，44 个真实
  `independent-readonly` 子会话只出现 `Read/Grep/Glob`；普通模式请求 Bash 返回
  `tool_not_found`。但该 Profile 是 **project 级自定义 Agent**（宿主 `rCi` 把
  `<cwd>/.zcode/agents` 标为 `source:"project"`），不是内置子代理。
- **G4 架构合规（BLOCKED）**：原定架构只允许 ZCode 内置子代理。宿主内置只有
  `Explore`（含 Bash）与 `general-purpose`（全工具），没有精确只读载体；`Agent` 工具
  没有派发期 `tools` 参数。项目自定义 Profile 即使工具集精确，也不作为正式 G4 方案；
  `profileSnapshot.source` 必须是 `built-in`，否则 `profile_source_not_builtin`。
  因此当前宿主的正式 G4 只能是 **BLOCKED**，不能用自定义 Agent 或放宽权限制造 PASS。
- **plan 模式 Bash 注入（新发现）**：父会话 `planEnabled=true` 时子会话继承 plan 模式，
  宿主会给子代理注入 Bash 并可真实执行（真实记录：`independent-readonly` 子会话执行了
  `git status --short`）。因此“精确只读”不能只看 `profileSnapshot`：`g4_attest`、
  `native_agent review` 与 `capability` 都读取子会话 `runtime/execution_state`，要求
  `planEnabled=false`；缺失/未知一律 fail-closed（`host_session_state_missing` /
  `host_session_state_unknown` / `host_session_plan_mode`）。
- **控制平面工具**：宿主对所有子代理无条件注入 `RespondToCoordinator`
  （`agent.message.respond`、`sideEffectScope=session`，只向父运行时队列发消息，不能读写
  文件或执行命令）；它不在声明白名单内，`x3n` 即使 Profile 禁用也会重新加入。按“工具集
  字面精确等于 Read/Grep/Glob”的口径，它使任何子代理都无法满足字面精确；按“无额外
  文件/命令能力”的口径不影响只读性。代码不把它加入白名单，G4 仍按声明策略与内置来源判定。
- **能力探测可复验**：`capability` 的 `host_version` 是本次真实探测值（读
  `app.asar package.json`，每次重新探测、不缓存；探测失败才回退常量并标
  `source=unavailable`），`host_baseline` 固定为代码基线版本；同时输出
  `session_execution`（mode/planEnabled）、`classification.carrier` /
  `architecture_compliant`，并保留 `host_evidence` 逐调用统计。
  `agent-policy --g4-required --plan-mode` 在 plan 模式下直接给出“不可派发”。
- **能力缺口不反复派发**：最近一次 G4 取证的拒绝码属于宿主/Profile 能力缺口时，
  `drive` 派生 `AUTO-G4-CAPABILITY`（诊断/修正/如实 block），而不是再派一个相同的
  只读会话；环境修复后新取证会正常回到 `AUTO-G4`。
- **未放宽**：G1–G4、fail-closed、attempt/宿主记录/证据绑定、PWW 接受与工具白名单不变；
  plan 模式与来源约束只会让更多场景 fail-closed，不会放行。

v6.11.0 是效率与性能专项，只减少重复开销，不改判定规则：

- **字节码预编译**：文档命令统一用 `python3 -B`，`-B` 只禁止写 `.pyc`、不禁止读取。
  `sync_runtime.py --apply` 在同步后编译运行时字节码，单次命令不再重复编译约
  17k 行源码。行为不变；解释器版本或源码变化时 Python 自行重编译。
- **一次命令一次快照**：`capture_code_snapshot` 新增可选 `cache`，由命令入口
  （`drive`/`status`/`closure-check`）在单次进程内复用同一工作区快照；`close_task`、
  `_evaluate_core`、`_gate_quality`、`derive_work` 共用一份，不再对同一工作区反复
  扫描 git。库调用与测试默认 `cache=None`，漂移检测仍逐次重算。
- **更少的 git 子进程**：工作区根与 HEAD 合并为一次 `rev-parse`（失败才分开重试）；
  `git_root()` 单进程按目录缓存（一个任务的多个证据路径不再各跑一次 git）。
- **未放宽**：G1–G4、fail-closed、代码范围/证据绑定、漂移检测与 PWW 接受规则不变；
  缓存只复用同一命令内的只读结果，不跨进程。畸形仓库（index 有 gitlink 但缺
  `.gitmodules`）仍按 `submodule_status_failed` 让快照不可用。

v6.10.0 收敛复核频率与工具执行判定：

- **三级复核策略**：`risk=low`（文档/文案/样式/简单修复）与 `risk=medium`（普通开发/
  多页面 UI/常规重构，历史 `normal` 等价）默认不派 Reviewer；只有声明实质触发因素且独立
  视角确有收益时才派一次定向复核。`risk=high` 恒走 G4，门禁不变。正式 REVIEW 仍要求用户
  明确授权。`start --risk` 接受 `low|medium|high`（`normal` 兼容映射到 `medium`），
  `review-admission` 输出 `tier` 与风险准入/重入结论。
- **工具请求不等于执行**：`host_records.tool_execution_state()` 把宿主记录分为
  `completed`/`denied_not_executed`/`executed_failed`/`execution_unknown`；只有策略拒绝
  错误码且零时长/零输出/无退出码才认定未执行。`g4_attest`、`native_agent review` 与
  `capability` 统一使用该判定。
- **Bash 拒绝不再使复核失效**：plan 模式拒绝 Bash 等“请求但未执行”的记录不计入 G4 工具
  白名单违规、不触发只读检查、不消耗 attempt；原会话继续用 `Read/Grep/Glob`。实际执行
  Bash/Write/Edit 仍不合格；状态未知 fail-closed；重复拒绝记录
  `repeated_denied_calls`。
- **未放宽**：G1–G4、fail-closed、attempt/宿主记录绑定、证据与 PWW 接受规则不变。

v6.9.0 优化 Agent 调度与原生子代理集成：

- **调度策略落地**：主代理直接执行为默认；`Explore` 只做独立只读调查；`general-purpose`
  只承担边界清晰、可独立交付且并行收益明显的工作。新增五问决策清单与
  `copilot_dispatch.py agent-policy`（只读建议，不是门禁）；不设调用比例、预算或强制协作。
- **内置能力基线（ZCode 3.18.2）**：`Explore` 工具集含 `Bash`（`read_only=0`）、
  `injectAgentsMd=false`；`general-purpose` 为 `tools=["*"]` 并继承 MCP。宿主没有按派发
  覆盖工具的参数，也没有 OS 级只读沙箱。
- **G4 不放宽**：仍要求宿主精确 `Read/Grep/Glob` + 禁用 `Write/Edit/Bash`；内置 Explore 与
  general-purpose 都不合格。新增
  `native_agent.py capability --metadata ...` 只读诊断实际权限与 G4 资格；无法满足时
  fail-closed 并如实报告能力缺口，不伪造 PASS。
- **Profile 根因收敛**：宿主在会话启动时从 user/project 目录加载 Profile 并在会话内缓存；
  旧 user `reviewer`（含 Bash）或内置 Explore/general-purpose 会产生
  `profile_tools_not_exact`；未知类型返回 `UNKNOWN_AGENT_TYPE`，不会静默回退。
- **失败与持续推进**：子代理不可用/返回 PARTIAL 时主代理继续；不原样重复失败派发；普通任务
  不因 Profile 加载失败而 BLOCKED；G4 能力缺口与业务源码缺陷分开报告。
- **未放宽**：G1–G4、fail-closed、attempt/宿主记录绑定、证据与 PWW 接受规则不变。

v6.8.0 收敛独立复核效率：

- **风险准入**：新增 `review-admission`；高风险恒需 G4，普通风险默认不派 Reviewer，声明
  `security`/`core-logic`/`data-integrity` 等触发因素才建议复核；纯文档/格式调整不复核。
- **一次完整复核 + 定向复验**：PASS 写入 `review_stops`；同一目标/代码范围拒绝重复
  attempt；文档级变化返回 `review_not_needed_docs_only`；代码/目标变化必须声明
  `blocking-fix`/`major-fix`/`code-changed` 等重入触发并记录 `review_admissions`。
- **Finding 台账**：稳定 `F1..Fn`、跨轮去重、`open→fixed→verified→closed` 生命周期与
  证据要求；未闭合 blocking/major 阻断 G4/G2，minor/info 不阻断；已修复未验证派生
  `AUTO-VERIFY-<F>` 做定向测试，不重跑完整复核。
- **调度幂等与失败恢复**：同一快照的未消费 attempt 直接复用；`derive_work` 不复制
  `pending`/`running` 的同一缺口；派发失败不无限重试；上下文恢复沿用现有 attempt。
- **度量**：`review-metrics` 新增 `full_reviews`、`incremental_reviews`、
  `review_admissions_total`、`review_stops_total`、`rereported_findings`、
  `incremental_new_blocking/major`、`no_information_reviews`、首次完整复核与总耗时。
- **未放宽**：G1–G4、fail-closed、attempt 绑定、宿主记录、证据与 PWW 接受规则不变。

v6.7.1 修复报告替代与代码范围绑定：

- **替代关系**：新增 `supersedes_report_id`、`resolved_warning_ids`、
  `resolved_residual_risk_ids`；新报告必须明确替代当前报告，旧未解决 W/R 必须继承或
  在 subject 一致时声明解决，否则拒绝；未解决项沿替代链保留，PASS 不能携带未解决警告。
- **代码范围**：`code_scope_capture.py` 在 verify 时先于报告生成 `commit`/`dirty`/
  `code_scope_sha256`；声明摘要进入 `report_sha256`，接入时重算并绑定，G2 收口前再次
  重算，代码漂移拒绝收口。Copilot 保存的 `code_scope` 标注为 ingest 重算，不冒充生成
  时刻；纯文档报告不要求快照。
- **工作区身份**：`start --workspace` 绑定任务工作区，未绑定时从证据/合同/派发上下文
  唯一派生；`report --workspace` 必须一致，未绑定或指向其他仓库失败关闭；工作区进入
  接受绑定。提供 `--workspace` 时报告必须声明代码字段，纯文档报告省略工作区。
- **历史兼容**：v6.7.0 报告按旧载荷重算摘要（缺少 `generated_at` 时不写空串），兼容旧/
  过渡绑定口径与缺少 `acceptance_history` 的历史接受记录；真实 v6.7.0 状态已验证。
- **G2**：替代链、覆盖完整性、代码快照与接受记录一致性全部纳入检查；PASS 绑定变化报
  `quality_binding_stale`，G4 仅排除未跟踪证据产物，原有 PWW 接受与原始结论保留规则不变。

v6.7.0 建立 PWW 自动治理：

- **报告接入即识别**：verify 结构化质量报告（`copilot-verify-result/v1`）经
  `report --verify-report` 接入；只认标记 + JSON 结构，缺字段、正文关键词、校验失败一律
  fail-closed。
- **自动接受条件**：PWW 自动创建用户接受完成条件并绑定报告摘要、W/R 集合、目标快照与合同；
  重复接入幂等，新报告替代旧报告时原接受不继承。
- **G2 强制与用户边界**：未接受/部分接受/绑定失效/最新结论非 PASS 时拒绝收口；只有
  `accept --by user` 能登记接受，部分接受保持 pending；执行方不得代替用户。
- **原始结论分离**：`closure.verdict` 保留 `pass_with_warnings`，`closure.quality` 与
  `quality` 命令记录原始 verdict、接受范围与时间，不改写为 PASS。

v6.6.1 把工作区里最后一个
Reviewer 专用文件改为通用只读权限载体：

- **Profile 通用化**：`.zcode/agents/reviewer.md` → `.zcode/agents/independent-readonly.md`，
  只声明宿主只读权限（`tools=[Read,Grep,Glob]`、禁用 `Write/Edit/Bash`、无 skills/MCP），
  不再包含 Reviewer 身份、复核流程、输出契约或生命周期；同一个子代理既可用于普通只读
  调查，也可用于独立复核。
- **输出契约随派发走**：`review-json/v2` 的格式要求写在主 Agent 的派发 prompt 里，不再由
  Profile 承担；G4 判定、Session/attempt/证据绑定与 fail-closed 不变。
- **调用策略归主 Agent**：是否派生子代理、派几个、是否需要复核由 ZCode 主 Agent 按风险
  自主决定；Copilot 只做状态治理与取证，不维护 Reviewer 生命周期。

v6.6 把复核方身份与权限证据解耦：

- **有效权限取代 Profile 身份**：复核资格只看宿主 `profileSnapshot` 派生的有效工具策略
  （`tools=[Read,Grep,Glob]`、禁用 `Write/Edit/Bash`、无 skills/MCP）；Profile 名称、来源
  与路径只作记录事实，不再参与 G4 判定。缺少策略证据时失败关闭。
- **范围**：`native_bridge`/`native_agent`/`governance`/`test_execution`/`g4_attest`/
  `g4_shadow` 同步改为策略判定；执行方只读 Profile 一律拒绝（`executor_profile_readonly`）。
- **保留**：宿主 `tools` 白名单仍是唯一可证明的只读约束；工作区通用只读 Profile
  （v6.6.1 起为 `independent-readonly.md`）在原生接口支持按派发指定工具前仍保留。

v6.5 完成正式 G4 切换与旧 Reviewer 体系退役：

- **正式 G4 切换**：`copilot_auto._ingest_review` 只在 `risk=high`、`g4_shadow` 状态
  `attested` 且新链 eligible 时写入正式 `g4_eligible=true`/`g4_source="candidate"`；
  `governance` 拒绝没有 candidate 来源的旧记录。信封自报 `g4_eligible` 不再生效。
- **旧机制退役**：删除旧全局 `agents/reviewer.md` 与运行时副本，复核只使用工作区级
  只读 Profile（Read/Grep/Glob，无 Bash）；删除 Bash 白名单、rollout 强依赖、旧会话/
  宿主记录重复校验入口与重复证据计算；`sync_runtime` 不再分发任何 Profile。
- **合同测试策略**：高风险任务必须显式声明 `test_policy`；合同命令/报告/产物进入合同
  指纹与 binding，调用方只能加严；测试证据按四层判定，只有当前合同显式不要求测试时
  才接受 N/A。
- **保留**：G1–G4 标准、fail-closed、attempt 绑定、原始输出持久化与一次性消费均不降低；
  历史 attestation 与旧台账只读保留。

v6.4 基于《测试体系与独立复核机制过度设计专项审计报告》的真实任务证据，只做三项 P1 收敛：

- **BLOCKED 受控写入**：允许在阻塞期间登记证据、工作项结果、条件核销、报告、判断、额外
  阻塞与已授权正式 REVIEW；不自动解除阻塞，不改变合同/授权，`close` 仍拒绝；`plan`、
  `decide`、`evidence --drop` 继续拒绝。
- **复核顺序与 PASS 收口**：最终 G4 复核前先稳定条件、证据与摘要，派发前读取
  `review-context` warnings；PASS 后 minor/info 记录为 findings/residual_risks，不修改已
  通过证据重开完整复核；后续实质变化必须重新判断原 PASS 是否仍覆盖新快照。
- **正式 REVIEW amendment**：原始结论只登记一次；非实质修订用 `--amend` 追加，目标摘要
  变化时拒绝并必须用 `--supersedes` 登记新结论；原始记录、授权快照与结论不被覆盖，
  `review-metrics` 分别统计有效/已 superseded/amendment。
- **G2 完整代码范围与真实宿主绑定**：`review-context --create-attempt` 同时冻结 git 工作区
  的代码范围（tracked/untracked/新增/删除/重命名）；G2、`review --attempt`、ingest 与 G4
  都重算代码快照，未登记源码变化按 fail-closed 拒绝。真实宿主 metadata 的
  `createdAt`/`prompt`/`workspaceRoot` 与 attempt 绑定，旧会话/旧工作区不能复用。

v6.3 基于 10 个真实任务的复核复盘（某广告策略项目 7 轮复核、某广告项目 7 次 G4 尝试、某复核专项
4 次正式 REVIEW、gromore / 腾讯 / 某投放链路 等）收敛“无效评审多、重复取证”的机制问题：补齐
真实只读命令白名单（`git rev-list` / `git cat-file` / `git ls-tree` / `paste` 等）与危险
长选项缩写拒绝，`&&` 与 `;`/`|` 同等串联只读命令；放宽围栏 JSON 解析的真实变体；finding
增加稳定 ID/根因/状态/去重；新增 `review-context`、`review-metrics` 与无效信封审计；
执行证据漂移进入收口提醒。**v6.5 起 Reviewer 无 Bash，上述命令白名单与 `preflight-commands`
已随旧机制一并退役；本节只作版本沿革。**
G1–G4、证据完整性、宿主记录与 fail-closed 语义未放宽；新增能力不扩大任何授权。
v5.x 及以前的 SOL 决策通道、轮次/预算状态机与远程 REVIEW 裁决已退役；历史文档保留但明确
标注为历史，不再作为当前规则。协作语义基线是 ChatGPT 自定义指令（唯一权威）与用户级
`AGENTS.md`；本 Skill 只维护轻量治理规则，不保存其副本、不维护版本映射，按规则变化做
增量同步。

## 2026-11-11：SOL 指令拆分与 REVIEW 历史证据投影（已退役实现）

- `references/role.md` 拆为核心 + `role-consult.md` / `role-plan.md` / `role-review.md`，
  `call_gpt.py` 按模式组装，`role-map.md` 只作 v5.0 映射。指令 Token 14,102 → 9,146 / 9,359 /
  12,265（CONSULT / PLAN / REVIEW）。
- `review_ledger.py` 把历史背景证据投影为“编号 + 位置 + SHA-256 + 恢复条件”，全量包
  254,663 → 87,731 input tokens（−65.6%）；原始台账与证据包字节不变。
- 该批实现随 v6 一并归档到 `legacy/`；历史台账与证据文件保留。

## 2026-11-09：v5.3.3 对齐

- 本 Skill、`references/role.md`、项目 `AGENTS.md`、`docs/PROJECT-CHARTER.md` 统一到
  ChatGPT 自定义指令 v5.3.3：ZCode 原生 Agent 为工程执行主体，SOL 为 Copilot 按判据进入的
  决策通道，简单任务不强制经过 Copilot / SOL / 正式 REVIEW。
- 默认不设轮次、请求数或累计 Token 上限；只保留用户显式限额、服务商配额/限流与授权边界。
- 独立复核由“最多 2 轮、到顶即停”改为证据驱动的无固定次数上限。

## 2026-11-04～11-08：调用门槛与预算口径调整（历史）

- 2026-11-04：SOL 决策通道不再要求用户显式点名，由 Copilot 按“何时调用”判据自主进入；
  REVIEW 三态裁决仍须用户显式要求。
- 2026-11-08：全局门槛对齐，仅正式 REVIEW 保留显式点名要求；当时的“仍受次数、预算、配额
  约束”表述已被 2026-11-09 的无上限口径取代。
- 旧“默认 2/3 轮 + 弹性追加”预算方案只作历史追溯，不再是任何停止条件。

## 更早沿革

- **v5.1.1**（2026-11-04 逐字落盘）为上一版协作基线；v4.3 / v4.5 / v4.2 / v4.0 / v3.4 等
  历史指令文件的本地副本已于 2026-11-17 随 `~/.zcode/references/` 清理删除，原文只在
  ChatGPT 设置维护。
- **模型基线（历史）**：v5 时代使用 `gpt-6.1-sol` + `reasoning.effort=high`，2026-11-01 单次
  真实调用验证过模型名与响应一致、零工具、无回退；High 相对低档的实际增益**从未验证**。
  v6 起该通道退役，本段只说明历史事实。
- 本技能原名 `gpt-assist`（2026-10-19 更名 `copilot`）；`gpt-cpa`、`gpt-director` 已于
  2026-10-18 并入并从技能目录删除，保持退役，不重新引入；历史审计归档在
  `~/.reasonix/archive/removed-skills-20261018/`。
- ChatGPT 自定义指令是唯一权威治理基线，但**不是权限来源**，不高于宿主系统指令、用户授权或
  全局工作规范；本仓库不保存其副本与版本映射，按规则变化做增量同步。

## 历史材料位置

| 材料 | 位置 | 状态 |
|---|---|---|
| v5 SOL 实现（`call_gpt.py`、`review_ledger.py`、`reply_protocol.py`） | 仓库 `legacy/` | 已退役，不分发 |
| v5 历史测试（853 项） | 仓库 `legacy/tests/` | 仅回归历史行为 |
| 历史审计 JSONL / REVIEW 台账 / 旧任务状态 | 原路径保留 | 只读，`legacy-status` 查看 |
| 历史 REVIEW 台账说明（`review-ledger.md`） | `references/` | 带历史横幅，只读 |
| 旧角色与协议文档（`role.md`、`role-*.md`、`role-map.md`） | 仓库 Git 历史（2026-11-17 删除） | 已退役，不再分发或对照 |
