# ROADMAP

状态以 `STATUS.md` 的现场证据为准；此处只记录阶段目标与边界。

| 阶段 | 目标 | 状态 |
|---|---|---|
| **Phase 28（v11.7.0）** | **按需触发机制优化**：SOL 触发从「工程任务驱动」收敛为「实质性认知价值驱动」。①CONSULT 正向条件：用户/ChatGPT 明确要求、实质性技术不确定性、多个重大方案需要独立比较、合理排查后仍无法解决、重大安全/隐私/权限/数据完整性风险；首次进入 PARTIAL 按全局规则强制一次且不受普通去重拦截。②反向排除：普通 Bug 修复、常规 UI/布局/交互、常规重构、有明确路径的性能优化、根因明确的测试修复，不得因任务规模、复杂度、命中关键词或进入某阶段触发。③FINAL REVIEW 独立按需，不因任务完成、规模、PARTIAL、CONSULT 完成、争取 SOL PASS 或补全治理流程发起；CONSULT 不自动升级 REVIEW。④Skill `description` 前 250 字符（ZCode 技能清单实际可见窗口）前置正负触发规则，正文与 `references/{consult,final-review}.md` 同步；未新增 Hook、路由、评分系统或治理角色，模型路由、候选绑定、裁定硬化、Schema 与历史记录不变 | **已实现并本地验证**（2026-12-12）：触发矩阵测试、描述窗口测试、定向与全量测试、编译检查、运行时同步 11.7.0 逐文件一致；真实新会话路由抽查与真实 SOL 调用按需记录；未 COMMIT/PUSH；见 `STATUS.md` |
| **Phase 27（v11.6.0）** | **协作能力与 SOL 高推理配置**：对齐 ChatGPT V5.4 / ZCode V10.8.0。①PARTIAL 强制 CONSULT 归 ZCode 检测与触发，Copilot 对有效请求不增加风险门槛/人工审批、不监控宿主、不注册 Hook，Dot 治理留在仓库外；②CONSULT 与 FINAL REVIEW 两条正式路径出站显式 `reasoning.effort="high"`（构造层 + 传输前双校验，适配层不得丢失或降级），`mode="standard"`；③推理强度证据分层 `reasoning_evidence`（`request` / `request+echo`），回显缺失不拒收但降层记录，`actual_effort_independently_verified` 恒 `False`，自报独立验证失效；④CONSULT 证据不足应写 `evidence_gaps`（缺失只记诊断提示 `quality_hints`，不拒收）、篇幅与问题规模匹配。模型路由、候选绑定、裁定硬化、Schema、历史记录不变 | **已交付**（v11.6.0，`f8e871a`，2026-12-12）；见 `STATUS.md` |
| **Phase 26（v11.5.1）** | **三方协作接口 V5.3 / ZCode V10.5.0 同步**：TASK 六段、REPORT 九项、CONSULT 六段/九项、REVIEW 五段/九项与 V5.3 逐项对齐，Schema 与历史记录不变；明确 PRODUCT ACCEPTANCE 七项（STATUS / TASK / CANDIDATE / ACCEPTANCE_RESULTS / EVIDENCE_ASSESSMENT / REMAINING / DECISION）由 ChatGPT 负责；ZCode 统一为「唯一工程执行者与技术决策主体」（自主整体规划、连续执行、修复、一次性交付）；最小充分与风险驱动落地（评审范围按风险、不重跑仍有效测试、`MUST_FIX`/`RECOMMENDATIONS` 严格区分、非阻塞建议不阻止 PASS、不给无价值挑战与风险）；`next_actions` 与 `NEXT_ACTIONS` 语义一致；Global Hook 仅保留兼容空操作入口，不新增 Hook、不恢复自动治理 | **已实现并本地验证**（2026-12-11）：定向与全量测试、编译检查、运行时同步 11.5.1 逐文件一致；真实 ChatGPT 往返与真实 SOL 调用**未执行（NOT VERIFIED）**；未 COMMIT/PUSH；见 `STATUS.md` |
| **Phase 25（v11.5.0）** | **三方协作接口 V5.0 适配**：CONSULT 回复改 `copilot-sol-consult/v2` 九项（`assessment` / `root_cause` / `challenges` / `options` / `recommendation` / `risks` / `evidence_gaps` / `next_actions` / `user_decision`），默认 `general` 只强制 `assessment` + `next_actions`，`options` 出现即至少两项；REVIEW 回复改 `copilot-sol-final-review/v2` 九项（`status` / `review_scope` / `candidate` / `findings` / `must_fix` / `recommendations` / `not_verified` / `residual_risks` / `SOL_IDENTITY`），`must_fix` 与 `recommendations` 分离、`SOL_IDENTITY` 由工具记录；材料直接复用 ZCode REPORT 与 CONSULT_REQUEST 六段 / REVIEW_REQUEST 五段；V5.0 ACCEPTANCE 的 `C1..Cn` 按任务书解析，只有显式 `--criteria original|v113` 逐字校验历史合同。v1 schema、历史记录、裁定硬化与候选绑定不变 | **已实现并本地验证**（2026-12-11）：定向与全量测试、编译检查、运行时同步 11.5.0 逐文件一致；真实 ChatGPT 往返与真实 SOL 调用**未执行（NOT VERIFIED）**；未 COMMIT/PUSH；见 `STATUS.md` |
| **Phase 24（v11.4.2）** | **候选身份边界补齐**：`core.fileMode=false` 下无法由物理执行位证明的暂存模式变化（HEAD 同路径模式 / 新增文件 `100644` 基准，其余失败关闭）；子模块「指针 + 内部状态」核对（父 HEAD / index / 子模块 HEAD 三路，外加 `git status --ignore-submodules=none` 的暂存/未暂存/未跟踪改动、隐藏标志与嵌套 gitlink 递归，深度上限 4），未暂存指针移动、`ignore=all`/`dirty`/`untracked` 隐藏的脏工作区、未初始化、缺失、不可证明的嵌套指针拒绝，干净且内部一致的子模块与稀疏检出放行；隐藏标志下与 index 不一致的跟踪文件失败关闭；非删除条目无 stage-0 失败关闭。`copilot-candidate/v1` Schema、历史 `verify`、C1–C10/V113 合同不变 | **已实现并本地验证**（2026-12-11）：新增回归、3.10/3.12 全量测试、真实 Git 探针、编译检查；评审缺陷修复轮同日补齐 `symlinks=false` 的 HEAD 基线、不可读路径失败关闭、`review` 返回后重跑完整门禁、`preflight`/`review` 请求指纹同口径；未 COMMIT/PUSH、未做官方运行时同步；见 `STATUS.md` |
| **Phase 23（v11.4.1）** | **候选身份可靠性加固**：`--apk`/`--file` 相对路径按候选基准目录解析（Git 仓库根、非 Git 工作区），不回退 CWD；非 Git 目录允许 APK-only 绑定且 APK 内容进入 `candidate_sha256`；被忽略产物仍只按显式绑定进入身份；暂存内容未被摘要覆盖的状态（两侧都变的 `MM`/`AM`/`AD`/`MD`/`RM`/`TM`/`UU`/`DU`，以及 `assume-unchanged`/`skip-worktree` 隐藏下的单侧不一致）在 `review`/`preflight` 失败关闭，符号链接按目标串入摘要；`ACCEPT` 明确只属历史产品验收记录，SOL 解析器只接受三态与 `continue`→`partial` 别名。`copilot-candidate/v1` Schema、历史 `verify`、C1–C10/V113 合同不变 | **已实现并本地验证**（2026-12-11）：新增回归测试、3.10/3.12 全量测试、编译检查；未 COMMIT/PUSH、未做官方运行时同步；见 `STATUS.md` |
| **Phase 22（v11.4.0）** | **统一三态**：ZCode 工程结果 / SOL 独立评审 / ChatGPT 产品验收统一为 `PASS` / `PARTIAL` / `BLOCKED`；SOL `CONTINUE`→`PARTIAL`、验收 `ACCEPT`→`PASS`；提示词、输出契约、结构化解析与记录只产生三态，旧回复/旧记录读取时归一且不改写（历史记录仍可 `verify`）；三层范围隔离不变 | **已实现并本地验证**（2026-12-11）：定向与全量测试、编译检查、运行时同步 11.4.0 逐文件一致；未 COMMIT/PUSH；见 `STATUS.md` |
| **Phase 21（v11.3.1）** | **轻量化与调用可靠性**：CONSULT 默认通用咨询（取消关键词分类、取消由关键词推导比较意图、不强制备选，只有 `option_choice` 以比较为前提）；调用日志（发送前登记、原文优先落盘、中断状态机、未收敛不自动重发、`--force --reason` 留档重试）；FINAL REVIEW 直接使用正常工作回报、不重跑已有测试、不做大材料包；重复规则去重 | **已实现并本地验证**（2026-12-11）：全量测试与编译检查、运行时同步 11.3.1 逐文件一致；未 COMMIT/PUSH；见 `STATUS.md` |
| **Phase 20（v11.3.0）** | **协作架构对齐与按需独立评审**：FINAL REVIEW 取消为普通任务强制门禁，改为风险驱动、可选发起；CONSULT 与 FINAL REVIEW 解耦；三种完成状态分层（ZCode 工程完成 / SOL 独立评审 / ChatGPT 产品验收）；CONSULT 输出契约按问题类型动态化（校验逻辑与提示词同步）；C1–C10 历史合同逐字保留，新增独立编号的 V113-01–V113-06 版本化合同 | **已实现并本地验证**（2026-12-11）：全量测试与 3.10/3.12 双环境、编译检查、运行时同步 11.3.0 逐文件一致、V113 合同与 C1–C10 分别校验；本任务要求的真实 SOL FINAL REVIEW 见 `STATUS.md` 与交付回报；未 COMMIT/PUSH |
| **Phase 19（v11.2）** | **自主推进与同步边界**：ZCode 可主动 CONSULT、正常工作回报作材料、PARTIAL 持续修复；同一候选同一合同不重复完整 REVIEW（提示不阻断）；BLOCKED 即时止损；同步入口彻底移除字节码预编译，默认只写 13 个受管文件（C9 写入范围逐文件可核对） | **已实现并本地验证**（2026-12-11）：221 项测试全绿、基线 13 文件、运行时已同步 11.2.0 且 `--check` 0/0、真实 SOL CONSULT 已取得（sol/无兜底）、6 份退役文档已归档；三轮真实 FINAL REVIEW CONTINUE 的发现已逐项补证（含无效裁定显示语义与同候选换材料不复用测试），终审见 `STATUS.md` |
| **Phase 18（v11.1）** | **合同与评审可靠性**：原始 C1–C10 单一契约来源与漂移校验、`preflight` 离线自检、`criteria` 查询、一次性评审与能力边界、`--force --reason`、同步工具未受管文件只读不变量、H1 历史事件登记 | **已实现并本地验证**（2026-12-10）：205 项测试全绿、基线 13 文件、运行时 11.1.0 逐字节一致且 4 个未受管文件未变；**未调用真实 SOL**（建设阶段），真实终审待 ChatGPT 验收后的第二阶段 |
| **Phase 17（v11.0）** | **去 Dot 化与 SOL 直接协作**：删除 Dot 通信/治理层；只保留 CONSULT 与 FINAL REVIEW；候选身份绑定、条件逐项对账、裁定单向硬化、失败不产生裁定、记录核验 | **已实现并本地验证**（2026-12-10）：123 项测试全绿、基线 12 文件、运行时已下发 11.0.0 且逐文件 SHA-256 一致；真实 SOL 已取得 continue×3（含对仓库候选的首轮终审 6 条 major，已逐项修复）/ pass / blocked / 失败无裁定；未提交（未授权）；终审裁定见 `STATUS.md` |

## 后续候选（未排期）

- 真实 SOL FINAL REVIEW 在多种候选形态（Git 工作区 / 纯文件 / 含 APK）下的端到端验证记录。
- 长材料（接近 400k 字符）下的解析稳定性与关键约束保留情况观测。
- 独立模型身份取证脚本化（`model_usage` + rollout + `usage_events` 三方对账）。

## 阶段边界

- 不重新引入任务台账、状态机、计划器、门禁、自动提醒或浏览器桥；需要变更时先说明影响并取得授权。
- 不降低候选绑定、身份核验、裁定硬化与失败纪律的强度。
- 正式裁定必须绑定候选与证据；执行报告不得被描述为独立验证。
- 历史 Phase 0–16（v5–v10）记录见 `references/history.md` 与本文件 Git 历史，只读保留。
