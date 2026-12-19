# 候选身份与证据

「候选」是本次审查/交付的确切内容集合。没有候选身份，PASS 就没有对象；候选一变，旧结论不再
适用。本文件说明如何计算、如何比对、如何判定失效。

## 1. 候选身份摘要

由 `candidate_identity.py` 确定性计算，输出 `copilot-candidate/v1`：

```bash
python3 scripts/candidate_identity.py --workspace . --apk build/app-release.apk \
    --file logs/run.log --out .copilot-sol/candidate.json
```

| 字段 | 含义 |
|---|---|
| `kind` | `git`（Git 工作区）或 `files`（非 Git 目录） |
| `git_head` / `git_branch` | HEAD 全 SHA、当前分支 |
| `tracked_sha256` | `git ls-tree -r HEAD` 的内容摘要（跟踪文件树） |
| `git_status_sha256` | `git status --porcelain` 的摘要（工作区状态指纹） |
| `changed_files` | 每个有改动的文件：`status` + `path` + 文件 `sha256` + 模式（`f:0755`/`l:`/`o:`） |
| `dirty` | 工作区是否存在未提交改动 |
| `apk_sha256` | APK / 构建产物路径 → SHA-256（可多个） |
| `files` | 额外证据文件路径 → SHA-256 |
| `covers` | 摘要覆盖范围：`worktree-files+index-status+head-tree+worktree-mode` 或 `explicit-files` |
| `workspace` | 采集基准目录（Git 形态下是**仓库根**，见下） |
| `candidate_sha256` | 以上事实的规范化摘要（对本次候选的唯一标识） |

要点：

- 摘要只覆盖**事实**（树、状态、文件内容、文件模式），不含时间戳或路径顺序差异，同一现场重复
  计算必须得到同一 `candidate_sha256`。`covers` 写明覆盖面：工作区内容（含未跟踪文件）+ 暂存区
  状态字母 + HEAD 跟踪树 + 工作区文件模式；它**不覆盖**暂存区 blob 内容——同一状态字母但只改
  暂存区而不改工作区的情况，摘要不变，由 §1.1 的发送前门禁判断，不能只看摘要。
- 未跟踪文件与已跟踪改动同等对待——它们也进入 `changed_files`，也影响 `candidate_sha256`。
- `files` 中的文件必须存在，否则直接报错（不静默跳过）；不能让「证据文件丢了」变成「证据还
  在」。
- `status -z` 的解析按字节分段：重命名/复制是「新路径 \0 旧路径」两段，只算一条记录，旧路径
  额外记为 `status=from`。删除与重命名来源没有文件内容，`sha256` 留空而不是伪造。
- 非 Git 目录退化为 `kind=files`，且**必须**给出 `--file` 或 `--apk`：没有显式证据的身份里没有
  任何被绑定内容，直接报错；只给 `--apk` 也是有效绑定，APK 内容进入 `candidate_sha256`。Git
  仓库采集失败（HEAD 未出生、仓库损坏、`git status` 失败）一律抛错，**不降级**成 `files`。
- **证据路径以候选基准目录解析**：`--apk` / `--file` 的相对路径以 `workspace` 为基准（Git 是
  归一化后的仓库根，非 Git 是给定目录），**不**回退到进程当前工作目录——否则从别的目录调用
  时会静默绑到 CWD 下的同名文件。绝对路径原样使用（历史记录的形态）；基准目录下找不到即报错，
  不会转去 CWD 找。
- 被 `.gitignore` 忽略的产物（APK 等）**默认不进身份**：不传 `--apk` 时替换内容不改变
  `candidate_sha256`。需要绑定时显式传 `--apk`；工具不会自动扫描所有忽略文件。
- **暂存区 blob 不被摘要覆盖，混合态失败关闭**：`covers` 只有暂存区状态字母，没有 index
  内容。凡「暂存内容没有被工作区内容与 HEAD 树同时确定」的状态，`review` / `preflight` 都
  在发送前拒绝（见 §2）：
  - 两侧都变：`MM`、`AM`、`AD`、`MD`、`RM`、`TM`，以及合并冲突 `UU` / `DU` 等。index
    blob 是既非 HEAD、也非工作区的第三份内容，同一摘要可能对应不同 blob。
  - 单侧暂存但工作区内容或模式与 index 不同：`M `、`A `、`R `、`T `。正常 porcelain 会把
    这种差异报成 ` M`；只有 `assume-unchanged` / `skip-worktree` 才会把它隐藏成单侧状态。
    工具用 `git hash-object`（含 CRLF / clean filter 规则）或符号链接目标串重算工作区
    blob，再与 index oid 核对后失败关闭。
  - **`core.fileMode=false` 时模式只能按 Git 自己的基准证明**：该配置忽略物理可执行位，
    `git add` 不会改暂存模式，但 `git add --chmod` / `update-index --chmod` 仍会写 index，
    两个不同提交内容会得到同一摘要。已有路径以 HEAD 同路径模式为唯一基准；新增文件以 Git
    默认 `100644` 为基准；其他暂存模式（如 `100755`）失败关闭。`core.fileMode=true` 时仍
    按物理执行位比较。
  - **`120000` / 符号链接**：工作区是符号链接、index 是普通文件（或反过来）即拒绝。
    `core.symlinks=false` 的占位检出（普通文件内容就是链接目标串、index 仍为 `120000`）只有在
    **HEAD 同路径也是 `120000`** 时才算正常：这说明该路径本来就是链接，占位只是检出形态。
    新增路径或 HEAD 不是 `120000`（包括普通文件改成链接）时，同一工作区内容可以分别以
    `100644` / `120000` 暂存并提交成不同对象，摘要却相同——无法证明链接身份，失败关闭。
  - **子模块 `160000` 按四层核对**：父 HEAD gitlink、index gitlink、子模块实际 HEAD 必须
    一致；随后在子模块仓库内部核验 `git status --ignore-submodules=none`（暂存修改、未暂存
    修改、未跟踪非忽略文件、嵌套 gitlink 改动）、隐藏标志下跟踪文件与 index 的一致性，并
    递归核验嵌套 gitlink（深度上限 4，超出失败关闭）。未暂存指针移动、
    `submodule.<name>.ignore=all`/`dirty`/`untracked` 隐藏的脏工作区、父 index 与父 HEAD
    不同（新增或暂存新指针）、index 与子模块 HEAD 不一致、子模块未初始化/缺失/不可读
    （`git commit -a` 会把删除写进提交）、子模块内部不可证明的嵌套 gitlink 均拒绝；干净、
    已初始化且内部一致的子模块放行。未初始化目录的判定用 `rev-parse --show-toplevel`
    是否等于子模块目录本身，避免把「向上发现父仓库」误当成已初始化。
  - 非删除条目取不到 stage-0 时失败关闭（`D ` 是唯一允许的「无 stage-0」暂存态）。
  删除类（`D `、` D`）没有隐藏的第三份内容：提交内容就是「不存在」，状态字母已完整表达；
  `??` / `!!` 不是暂存态。带 `assume-unchanged` / `skip-worktree` 的跟踪文件与 index
  不一致（评审读到的工作区内容既不是 HEAD 也不是将写入的提交内容）时失败关闭；
  skip-worktree 且文件缺失属于正常稀疏检出，放行。身份 Schema 不变，历史 `verify` 的
  比对项也不变。
- **符号链接的内容是目标串**：候选按链接目标（`readlink` 字节）取 SHA-256，不跟随目标文件
  内容。两个指向不同目标、但目标文件内容相同的链接必须得到不同摘要；悬空链接同样按目标串
  计算（不是空摘要）。
- **采集基准固定为仓库根**：从子目录发起时先 `rev-parse --show-toplevel`，之后所有 git 命令与
  文件哈希都以根为基准（`git status` 在子目录里只报该子树的改动，直接用会把根目录改动漏出
  指纹）。`workspace` 字段记录实际使用的根目录，`review`/`verify` 按它重采集。

### 1.1 保护分层（摘要 / 门禁 / 发送前后 / 未覆盖）

「评审内容 == 提交内容」不是靠 `candidate_sha256` 单独保证的。按保护方式分四层，报告与裁定
必须说清某一缺口属于哪一层，不能把门禁保证写成摘要保证：

| 层 | 机制 | 覆盖对象 | 边界 |
|---|---|---|---|
| **摘要直接覆盖** | `candidate_sha256` | 工作区文件内容（含未跟踪文件）、暂存区状态字母、HEAD 跟踪树、工作区文件模式 | 不覆盖 index blob 内容、index 模式、gitlink 指针 SHA、子模块内部内容 |
| **发送前门禁** | `index_worktree_mixed`（`review` 退出 9、`preflight` 报错） | 两侧都变的暂存态、单侧暂存的工作区分歧、`fileMode=false` 模式别名、`symlinks=false` 占位身份无法证明、隐藏标志下的内容/模式分歧、不可读路径、子模块三路与内部状态 | 只在发送前检查一次；调用窗口内的并发改动由下一层处理 |
| **调用返回后门禁** | `cmd_review` 重新采集 + 重跑 `index_worktree_mixed` | 调用期间候选漂移、子模块变脏/移指针/不可读（含 `submodule.<name>.ignore=all` 让父 porcelain 为空的情形） | 只能事后发现：记录保留、`ruling_valid=false`、退出 9，不能把已发生的窗口内改动变成有效裁定 |
| **仅靠纪律（未绑定）** | 操作约定，工具不验证 | 评审期间不改工作区；Git 配置与过滤规则保持稳定 | 不构成证据；相关配置变化后旧裁定不能沿用，证据按影响重取 |

仍未直接进入 V1 摘要的边界（已披露，不是已解决）：

- **`core.fileMode=false` + 隐藏标志**：Git 本身忽略物理执行位；若路径同时带
  `assume-unchanged` / `skip-worktree`，工作区可执行位变化既不进状态字母也不进门禁比较，
  评审读到的执行位可能与提交不同（提交内容不受影响）。需要评审执行位时先去掉隐藏标志并开启
  `core.fileMode`。
- **CRLF / `core.autocrlf` / clean filter**：同一盘上字节在不同过滤配置下可产生不同 Git blob；
  摘要按工作区字节计算，门禁按 `hash-object --path` 重算，二者在配置稳定时一致，但**跨配置**
  可能「同一摘要、不同提交 blob」。评审前后不要改过滤配置；需要严格绑定时用固定配置重新采集。
- **未跟踪的嵌套 Git 仓库**：只按路径（`?? inner/`）进入 `changed_files`，内部内容、HEAD 与
  工作区状态都不进摘要，也不触发子模块三路核验。需要绑定其内容时显式 `--file` 或改为已注册
  子模块。
- **index blob 与 gitlink SHA**：不直接进入 V1 摘要（见上表），保护完全依赖发送前/返回后门禁；
  门禁被绕过时摘要无法察觉。

## 2. 比对与失效

```bash
python3 scripts/copilot_sol.py verify --record .copilot-sol/review-xxx.json --workspace .
```

`verify` 会按记录里的候选形态重新采集（Git 工作区、APK 与显式证据文件都重算），与记录比对，
并重新解析记录里的 `reply_text` 核对裁定来源，输出问题列表：

| 问题 | 含义 | 处理 |
|---|---|---|
| `candidate-changed` | 现场候选与记录不一致 | 旧裁定不能沿用到当前候选；证据按影响重取，是否重新发起评审按任务需要判断 |
| `materials-changed` | 材料摘要与记录不一致 | 同上，旧结论只对其材料有效 |
| `model-identity-mismatch` | `requested != actual` | 记录无效 |
| `fallback-used` | 由兜底模型产生 | 不算有效裁定 |
| `review-model-not-primary` | 终审不是指定主模型 | 不算有效裁定 |
| `raw-reply-missing` | 原始回复缺失或摘要不符 | 记录无效（可能是伪造） |
| `verdict-not-derived-from-reply` | 存下的裁定与原文不符 | 记录被改过，无效 |
| `criteria-not-derived-from-reply` | 存下的条件与原文不符 | 同上 |
| `request-fingerprint-missing` | REVIEW 记录没有 `request_inputs` | 无法重算请求指纹，记录不可复用 |
| `request-key-not-recomputed` | `request_key` 与输入摘要不一致 | 记录被改过或来自旧版本 |
| `request-input-mismatch:<key>` | 某一项输入摘要与记录不符 | 同上 |
| `consult-not-derived-from-reply` | CONSULT 结论不是由原文推出 | 记录被改过，无效 |
| `verdict-missing` | 记录里没有裁定 | 不能当结论 |

退出码 0 表示记录有效且与现场一致；9 表示存在问题。

发送前还有一项本地失败关闭：暂存内容未被候选摘要覆盖时，`review` 直接退出 9，`preflight`
给出 `candidate: 暂存区内容未被候选摘要覆盖…` 且 `ready=false`；先 `git add` 或
`git restore --staged` 统一暂存区（并去掉 `assume-unchanged` / `skip-worktree` 隐藏），再
重新采集候选。判据不止 `MM`：所有「两侧都变」的 XY 状态，单侧暂存但实际工作区字节与
index 不一致（被隐藏标志掩盖）的状态，`core.fileMode=false` 下无法证明的暂存模式变化，
`core.symlinks=false` 下缺少 HEAD `120000` 基线的占位普通文件，无法读取的路径
（`EACCES` / `ENOTDIR` / `ELOOP`，只有 `ENOENT` 才按稀疏缺失放行），隐藏标志下与 index
不一致的跟踪文件，以及子模块指针或内部状态不一致（`ignore=all` 隐藏的脏工作区、暂存/未暂存
修改、未跟踪非忽略文件、未初始化/缺失、不可证明的嵌套 gitlink）都会被拒绝；纯删除、忽略文件
与干净的稀疏检出不受影响。这是最小防护：不改 `copilot-candidate/v1` Schema，也不新增
`verify` 比对项，历史记录仍按原样核验。

同一门禁在 `review` 返回后重跑一次：调用窗口内候选漂移、子模块变脏/移指针/不可读时，记录保留
但 `ruling_valid=false`、退出 9（`candidate-drift-during-call` /
`candidate-index-mixed-during-call`）。这只保证「发现后不冒充有效」，不保证窗口内没有并发改动。

`ACCEPT` 不是 Copilot 裁定词：它只出现在已退役的 ChatGPT 产品验收记录里，读取历史时按 `PASS`
理解，原始记录不改写。Copilot 解析器只接受 `PASS` / `PARTIAL` / `BLOCKED` 与已登记的
`continue` → `partial` 别名；回复里写 `accept` 会以 `cognition_verdict_invalid` 被拒绝，
不能当作 Copilot 结论。

## 3. 证据分层（不要互相冒充）

材料与工作回报里用统一证据种类标注（与 ZCode 全局规范及 ChatGPT 当前自定义指令一致；接口沿用历史兼容基线）：

| 种类 | 含义 | 例子 |
|---|---|---|
| **EXECUTED** | ZCode 实际执行并观察到结果 | 命令 + 输出 + 时间 |
| **REPORTED** | 执行报告或他人转述，未经独立复核 | 「已修好」「CI 通过」但无原始输出 |
| **INDEPENDENTLY_VERIFIED** | 独立取证（另一进程/另一来源/工具重算） | 独立读文件重算 SHA-256；上游回显核对 |
| **INFERENCE** | 由已确认事实推出的判断 | 「因此该分支不可达」 |
| **ASSUMPTION** | 未确认、但为推进工作采用的前提 | 「设备默认时区为 UTC+8」 |
| **NOT_VERIFIED** | 尚未取得足以确认的证据 | 真实 ChatGPT 往返未执行 |

标注是**披露义务而不是自动判定**：未标注时按材料内容判断，不得把 REPORTED / INFERENCE /
ASSUMPTION 当成 EXECUTED 或独立验证；NOT_VERIFIED 项不得写成已通过。

| 层 | 例子 | 能证明什么 | 不能证明什么 |
|---|---|---|---|
| **代码/配置事实** | 文件内容、diff、`git ls-tree` | 当时源码是什么 | 代码能跑、行为正确 |
| **构建产物** | APK/二进制 SHA-256 | 该文件字节未被替换 | 产物由哪份源码构建、在真机上正常 |
| **自动化测试** | 单测/集成测试输出 | 在特定环境下通过 | 未覆盖路径、真实外部系统 |
| **真实运行** | 真机/CI/生产日志 | 在该环境该路径下可用 | 其它设备/网络 |
| **独立判断** | Copilot 的 REVIEW 结论 | 对材料与候选匹配性的独立意见 | 物理执行、文件读取 |
| **执行报告** | ZCode 自述「已修好」 | 这是 ZCode 的转述（REPORTED） | 工作真的发生、结果正确、独立验证 |

禁止的替换：用执行报告顶替独立判断、用独立判断顶替测试证据、用测试证据顶替真机运行、
用旧版本的测试结果顶替新候选的测试结果。候选身份只在需要绑定测试、评审与验收时给出
（Commit SHA / Tree / 产物 SHA-256）；没有候选身份的证据必须写明它跑在哪个工作区与时间窗。

评审回复的 `kind`（`defect` / `evidence_gap` / `process` / `improvement` / `limitation`）与
`history.status`（`resolved` / `open` / `unverified` / `reopened`）是**模型对材料的分类**，
不是新增证据：`kind=defect` 只表示模型认为该项阻塞判定，`history.status=resolved` 只表示
模型认为该项已由材料中的证据关闭。ZCode 仍按自己的证据判断是否接受，`reopened` 必须在记录里
带本轮新证据的 `basis`。

## 4. 证据写法

每条关键证据至少包含：**命令** + **结果** + **时间** + **环境/候选**。

```text
$ python3 -B -m unittest discover -s tests -p 'test_*.py'
Ran 90 tests in 2.34s — OK
执行时间 2026-12-10 18:02 CST；候选 candidate_sha256=…；Python 3.12.3
```

反例：「测试通过」——没有命令、没有结果、没有候选，无法追溯。

## 5. 模型身份与原始结果的独立取证

`requested_model == actual_model` 由上游回显判定（见 `references/runtime.md`）。若需要更强
的独立核验，可交叉比对三处运行期事实（都不依赖模型自述）：

1. ZCode 的模型使用库：`~/.zcode/cli/db/db.sqlite` 的 `model_usage` 表（会话/模型/时间）。
2. rollout 记录：`model.providerId` 与 `x-cpa-trace-id`。
3. CPA 侧：`usage_events`（请求模型、响应模型、耗时、token）。

三者需落在同一时间窗、同一会话、同一模型上；任一缺失只说明「未取到该层证据」，不得用其它
层替代。**Agent 自报模型名、配置文件名、SKILL 元数据都不是运行期证明。**

### 推理强度的证据分层

推理强度（`reasoning.effort`）与模型身份是两件独立的事实，核验强度也不同：

| 事实 | 证据 | 能证明什么 | 不能证明什么 |
|---|---|---|---|
| 出站请求按模型钉死 `effort`（主模型 `medium`、授权备用 `high`） | `reasoning_evidence.request_sha256` 绑定的请求体；构造层与传输前各校验一次 | 请求确实显式携带对应档位，不是靠模型默认值 | 上游真的按该档位计算 |
| 上游回显 `effort`/`mode` 一致 | `reasoning_evidence.level="request+echo"`、`upstream_echo` | 服务端接受并记录了该参数 | 上游实际推理算力或内部降级 |
| reasoning tokens 数量 | 响应 usage | 产生了推理内容 | 档位是 medium 或 high（token 数不等于档位） |

因此 `reasoning_evidence.level="request"` 只能表述为**「请求参数已验证」**；只有
`request+echo` 才多一条「上游回显一致」，仍不等于对上游实际算力的独立验证。
`actual_effort_independently_verified` 恒为 `False`，任何记录或报告自报 `True` 都会失效
（`reasoning-independent-claim-invalid`）。不得把配置声明、`build_payload` 代码行或
reasoning tokens 当成「真实调用已按目标档位（主模型 medium / 备用 high）执行」的证据。
V11.18.0 前的历史 `high` 记录仍按原版本核验；不得把旧 high 证据或旧请求指纹用于新的
medium 调用。

## 6. 历史越界的证据登记（H1）

H1（首次 `--prune` 删除 4 个未受管文件）按历史事件单独登记，不是验收条件，也不改 C9 的正文。
它的证据要求比普通变更更严，因为事故本身发生在「同步工具」这一层：

| 检查 | 要求的证据 |
|---|---|
| 是否发生 | 当时的命令/日志，或事故后状态与备份清单一致（二者缺一即 NOT VERIFIED） |
| 删了哪些对象 | 删除前清单（逐文件 SHA-256）与备份包成员逐个比对，不能用「4 个」这种口头数量代替 |
| 是否恢复 | 备份包 / 删除前清单 / 保留副本 / 当前运行时四方逐字节相同 |
| 属性 | mode / uid / gid / mtime；xattr / ACL 未记录时必须标 NOT VERIFIED |
| 机制 | 触发版本的代码原文或可复算快照；没有快照就只写「机制解释 + 事后状态一致」 |
| 当前防护 | 现行同步工具的代码路径与回归测试（未受管文件写前后不变） |
| 是否重放 | 明确声明未重跑首次迁移、未再次 `--prune`、未清理未受管文件 |
| 对终审的影响 | 不由 ZCode 宣布「已消除/已豁免」，保留给真实 Copilot 裁定 |

H1 的完整清单见 `references/conditions.md` §3；本地取证工件（哈希清单与四方比对脚本输出）放在
任务临时目录，不入库、不覆盖历史记录。

## 7. 发起了 REVIEW 时的报告候选绑定

对实际发起了 FINAL REVIEW 的任务，最终报告至少绑定：

- `candidate_sha256`（评审时与交付时两次计算，必须相同）。
- `git_head` / `tracked_sha256`（源码树）。
- APK / 构建产物 SHA-256（若涉及）。
- 测试与运行命令、结果、时间。
- 记录文件路径与 `reply_sha256`。

任何一项缺失，报告中必须写 NOT VERIFIED，不能省略后当作已满足。历史越界（H1）的证据与其
NOT VERIFIED 项必须与普通条件分开列，不能合并成「已处理」。
