# Copilot 最近使用复盘（2026-11-29 ～ 2026-12-01）

> **历史文档（v11.0.0，2026-12-10）**：本文件描述的机制已在 v11.0.0 退役，仅作追溯与审计，
> 不代表当前角色、命令、状态或授权。当前规则见 `SKILL.md` 与 `references/`。

本文件是 v9.18.0 一轮「复盘 + 评审优化能力升级」的交付物：以真实任务状态文件为唯一事实源，
给出问题、根因、实际影响与处理结论。所有任务编号、调用 ID、义务 ID、时间与 token 均取自
各工作区 `.copilot-tasks/<task_id>/state.json` 现场，不做估算；未取证的推断单独标明。

## 1 现场基线

| 项 | 值 |
|---|---|
| 源码仓库 | `/media/vdb/projects/copilot`，`main@6c8159c`（v9.17.0 已交付） |
| 运行时 | `~/.zcode/skills/copilot`，由 `scripts-sync/sync_runtime.py` 单向下发 |
| 本轮版本 | 源码与运行时均为 **v9.18.0**（工作区改动，未提交/未推送） |
| 分发文件 | 28 个，`--check` 缺失 0 / 不同 0 |
| 本轮真实主模型调用 | 1 次 A 窗口（`SC373b8747c9a188d4ccc96acb`）+ 1 次 E 窗口（见 §5） |

## 2 六个案例

### 案例 1｜2026-11-29 图标设计（`lele-app-icon-redesign-2026-11-29`）

- 合同：risk=medium，task_kind=product-design，任务级认知策略 **off**，关闭于 `2026-11-29T09:36:16`。
- 调用：3 次 **manual** CONSULT（`SC21ae29…` 46.7 s、`SC8a7b70…` 5.8 s、`SCd7c83e…` 42.0 s），
  requested=actual=`gpt-6.2-sol`、fallback=False。没有一次由义务驱动。
- 义务：SO1(A)/SO2(B)/SO3(E) 全部 `due` → 关闭时 `disposition=not-executed`。
- 实际情况：G2 因 `evidence_tampered` 失败——证据文件被就地改写，旧 SHA 不再匹配。处理方式是
  用户授权 reopen → `evidence --drop` 旧 ID → 重登记新证据，形成第二个任务
  `lele-app-icon-brand-2026-11-29`（5 次 auto-obligation 调用，SO1–SO5 全部 satisfied，关闭于 21:07:31）。
  该任务的 10 条 E1–E10 dropping 记录写着真实原因「文件内容在 2026-11-29 用户授权重开、资产定稿后
  发生变更；历史登记保留但不作现行证据」。
- 结论：**已解决，但路径昂贵**。问题在于 `evidence_tampered` 的错误文本只说「内容已改动」，
  没有告诉主代理「证据不可替换」的正确处置，导致先尝试原地修复。v9.18.0 已把错误详情改成
  可执行指引（恢复原内容 / 登记新证据并重新核销条件 / 不要用旧引用指向新内容）。

### 案例 2｜2026-11-30 DesignWise 深度协作（`designwise-review-opt-2026-11-30`）

- 合同：risk=high，product-design，任务级策略 auto，关闭于 `2026-11-30T16:08:23`。
- 调用：4 次真实 SOL。A 窗口自动 `SC64a41f…`（54.3 s）满足 SO1；另有 3 次 manual development
  CONSULT（`SC0086dc…` 67.2 s、`SC0220ab…` 52.6 s、`SC3a0e52…` 63.2 s）。
- 义务：SO2(B) `skipped/superseded-by-newer`；**SO3(E) `require_primary_model=true` 却是
  `due → not-executed`，`missed=true`，任务照常 CLOSED**。
- 采纳：`acceptance` 为空——4 次调用里真正进入定稿的意见没有任何采纳记录；第 5 次复审在
  用户决定「先落稿」后**未执行**，而任务状态没有任何字段表达「复审被跳过、结论只覆盖改动前版本」。
- 结论：**未解决 → 本轮修复 D1/D5**。收口前强制主模型义务未兑现（fail-closed），收口后产物
  变化会给出「旧结论不能声称当前版本经过独立复审」的非阻断提示并给出复审命令。

### 案例 3｜2026-11-30 腾讯插屏（`lele-tencent-monetization-audit-2026-11-30`）

- 合同：risk=medium，research，策略 auto，关闭于 `2026-11-30T16:50:31`。
- 调用：`SCaaa0bf…` A 自动（6,340 tok / 59.2 s）、`SC17d7b7…` B **manual-obligation**（7,395 tok / 71.9 s）。
- 义务：SO3(E) `due → not-executed`，`missed=true`，关闭时无任何提示。
- 结论：**未解决 → 本轮修复 D2/D3**。E 窗口在 `closure` 命令中被静默关闭，主代理完全看不到
  「有一条收口义务没执行」；若当次命令带 `--cognition off`，还会被记成不带归因的
  `not-executed`。v9.18.0 起 off 会打印待执行义务与强制义务提示，关闭时的 disposition 记录
  「本次关闭命令的有效策略为 off（来源 …）」。

### 案例 4｜2026-11-30 Copilot v9.17.0 加固（`v917-review-opt-hardening-2026-11-30`）

- 合同：risk=medium，governance，策略 off，关闭于 `2026-12-01T12:37:20`；`review_opt=false`。
- 调用：**0 次**；SO1(A)/SO2(E) 均 `not-executed`。
- 背景：该任务正是 v9.17.0 强制义务的加固任务，暴露了 `--cognition advise` 把强制义务静默
  降级、以及 GUI 侧自动派发未真正打通的接线问题（v9.17.1 修复，见 `docs/DECISIONS.md` 88）。
- 结论：**已解决（v9.17.1）+ 本轮补完（v9.18.0）**。检测口径不因「机制任务」而豁免；
  义务未兑现时现在会在收口处失败关闭，而不是留 0 调用 CLOSED。

### 案例 5｜2026-12-01 腾讯插屏提交（`lele-tencent-interstitial-commit-20261201`）

- 合同：risk=high，release，策略 auto，关闭于 `2026-12-01T08:58:23`。
- 调用：`SCb4edfa…` A auto（9,371 tok）、`SC299166…` B auto（10,401 tok）、`SC7654eb…` dev manual
  （19,148 tok）、`SC837b9f…` E auto（12,393 tok）；SO1–SO3 全部 satisfied，全部
  requested=actual=`gpt-6.2-sol`、fallback=False。
- 结论：**此链路本身正确**，是 v9.17 强制义务在真实高任务上生效的正面样本，也是本轮
  「不得把手工 CLI 当 GUI 自动触发」的反例边界：这 3 条 `auto-obligation` 由 dispatch 命令在
  任务内真实发出，与人工 `cognition-consult` 的记录字段（`dispatch`）可区分。

### 案例 6｜2026-12-01 买量生产预检（`lele-prod-deploy-precheck-20261201`）

- 合同：risk=high，release，策略 auto，**未关闭**（等用户决定的真实阻塞）。
- 调用：`SC81c40a…` A auto、`SC17d07e…` dev manual、`SCc532b5…` B auto、`SC81e05f…` dev
  manual-obligation；4 次全部 requested=actual=`gpt-6.2-sol`、fallback=False，SO1–SO3 satisfied。
- 结论：**无缺陷**。单项阻塞没有冻结任务，符合「阻塞按工作项成立」；同时说明
  `manual-obligation`（人工认领义务）与 `auto-obligation`（调度器自动发出）在账本里可区分。

### 跨案例聚合（扫描全部工作区 126 次认知调用）

| 口径 | 数值 |
|---|---|
| 调用总数 / token | 126 / 1,094,092 |
| dispatch=auto-obligation / manual-obligation / manual | 83 / 19 / 18 |
| 历史被静默关闭的 E 窗口（`disposition=not-executed`） | **29** |

29 条 E 窗口静默关闭是本轮最硬的量化依据：它不是个别任务疏忽，而是调度器的可见性缺陷。

## 3 根因与处理

| 编号 | 根因 | 真实影响 | 处理（v9.18.0） |
|---|---|---|---|
| D1 | `close_task` 只检查 G1–G3，不检查强制主模型义务 | 案例 2 SO3(E) 未兑现仍 CLOSED；案例 4 零调用 CLOSED | 收口同步之后、写 closure 之前检查 `forced_cognition_gaps`，未兑现即失败关闭，并给补做/放弃两条可执行命令 |
| D2 | E 窗口在 `closure` 命令里被静默关闭 | 29 条 not-executed，无任何提示 | `--cognition off` 打印待执行义务与强制义务；收口后打印调度告警 |
| D3 | `disposition` 不记录「因命令级 off 而未调度」 | 审计看到 not-executed，无法判断是疏忽还是策略 | `closing_policy`/`closing_source` 进入 `_stamp_disposition` |
| D4 | `capture_cmd` 存储时 `[:500]` 静默截断 | 与合同 `test_policy.commands` 词元匹配失败 → `required_tests_missing`，且无任何提示 | 全文保存；超 4000 字符显式报错并给出「长脚本放进脚本文件」的指引 |
| D5 | 收口认知结论不绑定最终验证摘要 | 案例 2 第 5 次复审未执行，但状态上看不出结论只覆盖改动前版本 | `stale_closure_cognition` 提示；**评审优化任务上失败关闭**（义务「已核销」不代表答复对应当前版本），见 D7 |
| D8 | 证据采集单命令超时 120 s 写死在 bridge 默认值 | 全量 1352 项约 105–115 s，负载稍高就超时，产出 **空 capture 证据**（E9 实测 886 字节、无测试结果），收口表现为莫名其妙的验证缺失 | `_capture_evidence` 显式传 `--timeout`（默认 600 s，`COPILOT_EVIDENCE_TIMEOUT` 可覆盖，非法值回落默认）；超时仍显式失败并列进「未纳入证据」 |
| D6 | 采纳只在 `cognition-accept` 时才存在，无任何提醒 | 案例 2 的 4 次调用 0 条采纳记录 | 不新增门禁；由 D5 的提示与 `cognition-accept` 的独立语义承担，文档写明「采纳不等于 PASS」 |
| D7 | 「义务已核销」被当成「答复覆盖当前交付物」 | 强制义务核销后若最终验证再变（补采证据、重核销条件），过期结论仍可被当成交付证据收口 | 本轮由真实 SOL PLAN 反例发现：`close_task` 在摘要不一致且当前合同存在强制义务时失败关闭，并给重做/放弃命令；普通任务仍只提示 |
| D9 | 手动认知（无义务）必须自带 `--materials` | D7 打印的补救命令是 `--stage closure` 手动调用，照抄会报「需要 --materials」——**提示说可执行，实际不可执行**（本轮补做收口时实测） | 手动调用给了 `--stage` 时材料由状态确定性生成（收口窗口带完整最终验证准入），与调度义务同一模板；无 `--stage` 的手动调用仍要求 `--materials`。新增 5 项回归 |

## 4 本轮改动

| 文件 | 改动 |
|---|---|
| `scripts/governance.py` | `forced_cognition_gaps` / `forced_gap_remedy` / `stale_closure_cognition` / `forced_primary_task`；`close_task` 收口前失败关闭；`CAPTURE_CMD_MAX=4000` 显式报错；`evidence_tampered` 可执行指引 |
| `scripts/cognition_schedule.py` | `PRIMARY_SKIP_SOURCES` 与 `obligation_satisfied_by_primary` 公开；disposition 记录关闭命令策略归因；合法终态 skip 不被重开 |
| `scripts/copilot_dispatch.py` | off 分支打印待执行/强制义务；收口陈旧结论提示与复审命令；`close_task` 传入命令级策略；证据采集超时可配置（`capture_timeout`，默认 600 s）；手动 `--stage` 认知按阶段生成材料（D9）；`__version__=9.18.0` |
| `scripts/copilot_auto.py` | PASS 路径同样提示陈旧结论；收口 `GovernanceError` 转为「暂不能收口」并继续执行（退出码 10） |
| `tests/test_v918_closure_forced_cognition.py` | 29 项回归：缺口识别、收口阻断、豁免、off 归因、drive 退出码、capture 边界、陈旧摘要、补救命令可执行性、手动阶段材料 |
| `SKILL.md` / `references/workflow.md` / `references/runtime.md` | 「强制义务与收口时序」一节；capture 上限与不截断；off 的作用域与归因 |
| `docs/DECISIONS.md` / `docs/STATUS.md` / `README.md` / `AGENTS.md` | 决策 89、现场状态、版本表 |

修复过程中实测发现：D7 打印的补救命令把调度事件名 `material-evidence-change` 当成
`--trigger` 值，照抄会被 CLI 拒绝（`invalid choice`）。已统一改为 CLI 接受的 `new-evidence`，
并新增一项「补救命令里的 trigger 必须真的在 CLI choices 里」的回归测试——这正是本轮
想避免的失败模式：错误提示看起来可执行，实际照抄就失败。

同一失败模式在**执行**这条补救命令时又出现一次（D9）：命令本身能过 argparse，却因为手动
调用没有 `--materials` 被拒绝。也就是说，「打印出命令」和「命令能跑通」是两件事，必须各测
一次——现在手动给了 `--stage` 就走与调度义务相同的材料生成路径，并有 5 项回归覆盖。

设计取舍：
- 只在**收口**处 fail-closed，不在每条命令上加门禁——避免把治理变成日常摩擦；
- 放弃义务必须走 `cognition-skip` 的四种合法来源（`user-waived` / `external-block` /
  `superseded-by-newer` / `contract-amended`），不允许「静悄悄地不执行」；
- 非强制义务（`require_primary_model=false`）未执行只提醒不阻断，保持「认知不挡工程」；
- 不新增第二套状态/证据/调度机制，全部复用既有 obligations、evidence、digest。

## 5 本轮真实主模型调用（可核验身份）

| 调用 | 阶段 | 触发 | requested / actual | fallback | 结果 |
|---|---|---|---|---|---|
| `SC373b8747c9a188d4ccc96acb` | A/understanding | `start` auto-obligation（SO1，强制） | `gpt-6.2-sol` / `gpt-6.2-sol` | False | completed，9,421 tok / 97.4 s |
| `SC31c1d6b0443f7a51ce42fc5e` | B/planning | `cognition-plan --obligation SO2`（人工认领义务） | `gpt-6.2-sol` / `gpt-6.2-sol` | False | completed；给出反例「义务已完成但最终验证失效后仍能 CLOSED」→ 采纳，见 D7 |
| E 窗口收口调用 | E/closure | `cognition-consult --stage closure` | 见任务状态 | — | 见任务状态 |

trace：`20261201220839-06382ea5e66fe2f7-01a231ef-a6f9-7b3f-a5ad-c84c4be7ccf3`；`reasoning_effort=high`、
`reasoning_mode=standard`、`zero_tool=true`；`primary_model_confirmed=true`。

## 6 测试与同步

- 全量（最终代码）：`python3 -B -m unittest discover -s tests -p 'test_*.py'` → **1358 tests OK**
  （144.5 s，采集为证据 E13；D7/D8/D9 修复与基线重建之后的同一棵树）。
- 本轮新增回归：`tests/test_v918_closure_forced_cognition.py` **29 项**全绿（含补救命令
  可执行性、手动阶段材料、capture 边界与超时）；PWW 相关 45 项全绿。
- 历史回归 `legacy/tests`：`853` 项 → `failures=99, errors=47, skipped=32`，失败集合与
  `HEAD 6c8159c` **逐条相同**（`SET-IDENTICAL`，146 项）。
- 运行时：`--apply` 后 `--check` 缺失 0 / 不同 0；`--baseline` 28 文件，`--verify-baseline` 通过。
- 新会话验证：新开会话注入的 copilot Skill 描述即 v9.18.0（见 §7 未验证项口径）。

## 7 未验证与残余风险

- **未验证**：GUI 中「用户自然语言评审优化请求 → 钩子标记 → 下一次调度命令自动真实调用」的
  端到端链路本轮只验证了前半段（钩子写标记、`start` 自动发出真实 SOL A 调用），未在 GUI 内
  连续走完 A→B→E。
- **未验证**：`drive` 在真实宿主里遇到强制义务缺口的退出码路径，只有单测覆盖。
- **残余风险**：`forced_cognition_gaps` 只检查当前合同的义务；合同修订后旧合同义务按
  `contract_sha256` 跳过，若用户在收口中途修订合同，需重新核对一次。
- **残余风险**：`stale_closure_cognition` 在普通任务上仍只是提示（认知不是门禁）；只有强制
  主模型任务失败关闭。没有任何自动复审轮次，是否复审仍由主代理按风险判断。
- **残余风险**：摘要口径只覆盖 capture 证据、条件引用、动作、报告与材料结构；纯源码改动若
  未进入代码范围或证据，不会被判为过期（本任务 kind=governance，无代码范围绑定）。

## 8 结论

本轮不以调用次数衡量：126 次历史调用里有 29 条收口窗口被静默跳过、2 个强制义务未兑现仍
CLOSED、1 次证据替换走了昂贵的 drop/re-register 路径。v9.18.0 的改动全部对准这些已复现的
缺陷，并用真实主模型调用与回归测试验证；B 窗口的真实 PLAN 调用还独立给出了一个本轮原先
漏掉的失效路径（D7），修完之后才收口。剩余未验证项已在 §7 列明。

状态：工程交付与验证完成（全量 1358 项 OK、legacy 与 HEAD 146 项失败集合一致、运行时 0/0、
基线 28 文件校验通过）；收口按 G1–G3 由任务状态机判定，未提交、未推送，符合本轮授权边界。
