# 原始验收合同（C1–C10）与历史事件登记

本文件是 v11 任务的**原始完成条件**与相关历史事件的唯一文档出处。条件正文的机器唯一来源是
`scripts/sol_call.py` 的 `ORIGINAL_CONDITIONS`；两者必须逐字一致，由
`tests/test_contract_preflight.py` 做漂移测试。

- `CONTRACT-SHA256: 1c64ffacf812774805c949c6471776a6398793878cd052d808b08d5d9ef9edf7`
- 即 `sha256(canonical_json([[id, text], ...]))`，可用
  `python3 scripts/copilot_sol.py criteria --json` 复算并核对。
- 编号 `C1`–`C10` 为**保留编号**：顺序、标题、正文都不得改写、缩写、重排，也不得用历史事件
  替代其中任何一条。

## 1. 条件正文（逐字，不可改写）

### C1 三方架构

三方职责清晰且代码不越界：ChatGPT 定目标/条件/授权；ZCode 唯一工程执行与技术决策；Copilot+SOL 仅提供 CONSULT 建议与 FINAL REVIEW 裁定，不接管执行、技术决策、任务计划或进度管理

### C2 完全解除 Dot 运行依赖

Dot 运行时依赖已被完整移除：路由/浏览器通信、任务登记与 Task ID、合同、PLAN/CONSULT/PARTIAL 接管、POST_PASS_REVIEW、CLOSED/PASS 治理闭环、发送许可/租约/ACK/上下文同步、跨会话交接、G1–G3 与 Hook 状态机；CONSULT 与 FINAL REVIEW 无需任何 Dot 状态即可完成

### C3 直接 SOL CONSULT

Copilot 支持任意阶段可发起 SOL 现场 CONSULT，材料包含目标与条件、当前状态/候选、尝试与结果、代码/日志/测试证据、问题与分歧、具体问题；SOL 输出问题本质、根因与依据、当前方案问题、可选路线与优先级、风险取舍、明确下一步；CONSULT 是建议而非审批，ZCode 核实后自主决定

### C4 FINAL REVIEW 独立裁定

宣告 PASS/BLOCKED 前必须 FINAL REVIEW，绑定最终候选身份、评审范围、强制条件、测试/构建证据、SHA-256、未验证项与剩余风险；只能输出 CONTINUE（含缺口与修复方向）、PASS（全部强制条件 met、证据适用于该候选、无实质缺陷且非阻塞建议不阻止 PASS）、BLOCKED（真实阻塞、无安全替代、含原因/证据/影响/解除条件）

### C5 主模型身份与可靠性

使用当前配置的指定 SOL 主模型且不替换模型/不新增 Provider；每次正式调用核验 requested_model、actual_model、fallback 与原始结果；有效主模型调用要求 requested==actual 且 fallback=false，以运行期回显而非配置名或模型自述为证；失败如实报告、兜底标记为无效裁定、原文完整保留、解析失败不伪造裁定、不重复相同请求冒充成功

### C6 候选与证据绑定

候选/证据绑定：旧 PASS 不沿用到新 commit/APK 或实质变化代码；执行报告不得被描述为独立验证；未验证条件不得标记为已通过；候选变化时须判断既有评审是否仍适用

### C7 不建立替代治理

未新建治理系统：无任务台账/Task ID/状态机、无默认 PLAN、无固定 Reviewer 或审批角色、无任务调度/进度管理、无浏览器桥、无自动提醒/Hook/Dot 替代代理、无 POST_PASS_REVIEW、无重复状态同步；仅保留 SOL CONSULT、FINAL REVIEW 与必要的调用可靠性

### C8 测试与回归

测试覆盖：直接 CONSULT；真实指定 SOL 调用；requested==actual；fallback=false；原始结果完整；CONSULT 输出有效分析与下一步；FINAL REVIEW 正确返回 CONTINUE/PASS/BLOCKED；候选变化使旧评审失效；调用失败不产生假 PASS；兜底不被当作有效裁定；非阻塞建议不阻止 PASS；SOL PASS 不产生额外授权；所有正常调用不含 Dot 依赖；历史文档与其它能力未被破坏

### C9 运行时安全同步

经受管的现有同步机制下发到官方运行时：只动 Copilot 受管文件、不改其它 Skill/全局配置/凭据；下发前核对目标与差异；下发后逐文件 SHA-256 复核并做运行时一致性检查；运行时版本等于源码版本

### C10 真实 SOL 最终裁定

Copilot 实际调用指定 SOL 主模型对最终候选做独立 FINAL REVIEW，提供候选身份/版本/改动文件/条件逐项结果/测试与运行证据/requested_model/actual_model/fallback/原始结果/裁定；可修缺口回 CONTINUE 而非提前结束；只有全部强制条件满足且真实 SOL PASS 才可结束

## 2. 条件范围与判定口径（依据原始任务原文）

原始任务原文（2026-12-10 18:19，「二、完成条件」）是 C1–C10 的最终依据。本文件的条件正文
是它的**逐条压缩**，压缩不得改变验收对象。为消除 v11.1 引入的一处压缩漂移，明确两条口径：

| 条件 | 验收对象 | 不属于该条件的内容 |
|---|---|---|
| C2 | Dot 运行时依赖已完整移除；正常 CONSULT 与 FINAL REVIEW 不需要 Dot、Dot Task、Dot 浏览器桥或任何 Dot 状态 | 原文 C2「处理原则」第 4 条「历史文档、历史任务记录和历史证据不擅自删除」是**行为约束**，不是原文「最终必须证明」的内容。迁移前历史完整性独立登记为 H2，不并入 C2 |
| C10 | Copilot 实际调用指定 SOL 主模型，对**最终候选**做独立 FINAL REVIEW，并完整提供候选身份/版本/改动范围/逐项条件结果/测试与运行证据/requested_model/actual_model/fallback/原始结果/裁定 | 「只有全部强制条件满足、真实 SOL 裁定 PASS，才能报告完成」是**任务终态门**，由 C1–C9 与真实 PASS 共同承载。C10 的**执行完成**不等于整体工程 PASS；反之，整体尚未 PASS 也不能把已完成的真实独立裁定记成「未执行」 |

纪律：

1. 不得把历史完整性重新塞回 C2 来制造或维持阻塞，也不得把 C2 的运行时结论说成历史完整性已证。
2. 不得把 C10 的执行完成说成整体 PASS；C10 的执行证据（调用记录、身份核验、原文封存、
   `verify` 复算）与该候选的最终裁定是两件事。
3. 原始任务的 C2 处理原则仍然有效：不擅自删除历史文档、记录与证据；本任务未删除任何历史
   文件（见 §1、H1 与 H2）。

## 3. 契约执行方式

| 入口 | 行为 |
|---|---|
| `review --criteria original` | 直接使用上表原文，编号顺序固定 |
| `review --criteria <file>` | 使用自定义条件；若出现 `C1`–`C10` 保留编号，正文必须与上表逐字一致（空白折叠后比较），否则退出码 2（`criteria_contract_mismatch`） |
| `criteria` | 打印合同表与 `CONTRACT-SHA256`，不联网 |
| `criteria --file <file> --json` | 校验自定义条件文件，输出 `contract_ok` / `problems` |
| 记录字段 `criteria_contract` | `mode` / `count` / `ids` / `criteria_sha256` / `contract_sha256`；`contract_sha256` 可事后复算 |

自定义条件若不用保留编号，请用 `A1`、`A2`… 这类自有编号；逐行格式的裸条件会自动生成 `A{n}`。

合同变更只能由用户明确授权后进行，并且必须同时更新：`scripts/sol_call.py` 的
`ORIGINAL_CONDITIONS`、本文件正文、`CONTRACT-SHA256`、`SKILL.md` 的相关段落与漂移测试。
任何自动化流程（包括 SOL 建议）都不得自行升级、放宽或重编号条件。

## 4. 历史事件 H1：首次 `--prune` 删除 4 个未受管文件

H1 是 C9 语境下发生过的**历史越界**，单独登记，不占用也不改写 C1–C10 的任何一条。

| 项 | 事实 | 等级 |
|---|---|---|
| 事件 | 首次从 v10.3.0 迁移 v11.0.0 时执行 `--apply --prune --allow-dirty`，旧版 `apply_tree` 删除了运行时 `extra` 的 4 个文件 | 自述 + 事后状态一致；无原始命令日志 |
| 对象 | `hm.txt`、`docs/CONTEXT-ENGINE.md`、`docs/DECISIONS.md`、`scripts/.copilot-tasks/.dot/session.json` | 备份清单 76 行 + 备份包成员逐字节核对 |
| 恢复 | 4/4 内容逐字节恢复，mode/uid/gid/mtime 与删除前备份一致 | 备份包 / 删除前清单 / 保留副本 / 当前运行时四方 SHA-256 相同 |
| 机制 | 旧 `apply_tree` 直接删除 `compare_maps().extra` | 旧代码无快照 → **NOT VERIFIED** |
| 现行防护 | `--prune` 必须带 `--prune-from` 且逐文件 SHA-256 核验；`apply_tree` 对未受管文件做写前/写后摘要快照，变化即中止 | 代码 + 测试可验 |
| 首次命令原文与时刻 | 仅 `docs/STATUS.md` 自述，rollout 日志覆盖不到该时间窗 | **NOT VERIFIED** |
| xattr / ACL | 备份与恢复只覆盖内容、mode、uid/gid、mtime | **NOT VERIFIED** |
| 是否存在第 5 个未受管对象 | 对账上限为备份清单 76 行 + 124 成员 | **NOT VERIFIED** |

完整取证与哈希清单见任务目录 `h1/h1-report.md` 与 `h1/h1-evidence.json`（本地证据，不入库）。

纪律：

1. 不得声称 H1「已消除」或自我豁免；H1 是否影响最终裁定、是否需要额外追认，留给第二阶段
   真实 SOL 终审判断。
2. 不得重放首次迁移、不得再次使用 `--prune`、不得清理未受管文件来「补齐」现场。
3. H1 的 8 项检查中标记 NOT VERIFIED 的部分必须原样保留在交付报告中。

## 5. 历史风险 H2：迁移前历史全集基线缺失（独立登记）

H2 与 C2 无关，也不改写任何条件。C2 的验收对象是运行时解耦（§2）；H2 记录的是「无法证明
迁移起点存在哪些历史文件」这一**独立取证缺口**。

| 项 | 事实 | 等级 |
|---|---|---|
| 已证（当前） | `docs/` 31/31 个 HEAD 跟踪文档存在、无删除；6 份退役协议归档与 HEAD 对象逐字节相同；`.audit/`、reports/、`.copilot-tasks/`、`backups/` 四目录跨轮逐文件 SHA-256 清单一致（3/3、3,339/3,339、10/10、8/8）；旧只读索引 115/115 任务目录与 `state.json` 存在 | 可复算 |
| 已知缺失 | `reports/junit.xml` 在 2026-11-21 的仓库清点中已不存在，早于本次迁移（2026-12-10） | 旧记录支持时点，非迁移所致 |
| 未证 | `.audit/`、`reports/`、任务内部文件与其余备份在**迁移起点**的全集清单；`junit.xml` 之外是否还有更早被删除的历史对象、何时删除 | **NOT VERIFIED** |
| 影响 | 不影响 C2 的运行时判定，也不能由此声称「全部历史文件从未删除」；本任务未删除任何历史文件，但「未删除」的过程证据在授权内已穷尽 | 独立历史风险 |

纪律：

1. 不得声称「全部历史文件从未删除」；只能声称「本任务未删除，且现有授权来源中未发现删除证据」。
2. 不得用当前盘点、端点比对或 HEAD 可取回替代迁移前基线；不重复对同一批现存文件取哈希。
3. 不再执行 `--prune`，不清理未受管文件，不改写 H1；H2 的 NOT VERIFIED 项原样保留在交付报告。
4. 范围争议（哪些对象必保、归档能否替代原路径、报告是否纳入）只能由目标与授权方书面决定，
   工程侧不得自行缩限或改标 met。
