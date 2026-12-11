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
  暂存区而不改工作区的情况，摘要不变，需要靠重新评审判断影响。
- 未跟踪文件与已跟踪改动同等对待——它们也进入 `changed_files`，也影响 `candidate_sha256`。
- `files` 中的文件必须存在，否则直接报错（不静默跳过）；不能让「证据文件丢了」变成「证据还
  在」。
- `status -z` 的解析按字节分段：重命名/复制是「新路径 \0 旧路径」两段，只算一条记录，旧路径
  额外记为 `status=from`。删除与重命名来源没有文件内容，`sha256` 留空而不是伪造。
- 非 Git 目录退化为 `kind=files`，且**必须**给出 `--file`：没有显式文件的身份里没有任何被绑定
  内容，直接报错。Git 仓库采集失败（HEAD 未出生、仓库损坏、`git status` 失败）一律抛错，
  **不降级**成 `files`。
- **采集基准固定为仓库根**：从子目录发起时先 `rev-parse --show-toplevel`，之后所有 git 命令与
  文件哈希都以根为基准（`git status` 在子目录里只报该子树的改动，直接用会把根目录改动漏出
  指纹）。`workspace` 字段记录实际使用的根目录，`review`/`verify` 按它重采集。

## 2. 比对与失效

```bash
python3 scripts/copilot_sol.py verify --record .copilot-sol/review-xxx.json --workspace .
```

`verify` 会按记录里的候选形态重新采集（Git 工作区、APK 与显式证据文件都重算），与记录比对，
并重新解析记录里的 `reply_text` 核对裁定来源，输出问题列表：

| 问题 | 含义 | 处理 |
|---|---|---|
| `candidate-changed` | 现场候选与记录不一致 | 旧裁定失效，需重新评审 |
| `materials-changed` | 材料摘要与记录不一致 | 同上，材料必须与评审时一致 |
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

## 3. 证据分层（不要互相冒充）

| 层 | 例子 | 能证明什么 | 不能证明什么 |
|---|---|---|---|
| **代码/配置事实** | 文件内容、diff、`git ls-tree` | 当时源码是什么 | 代码能跑、行为正确 |
| **构建产物** | APK/二进制 SHA-256 | 产物来自该源码 | 产物在真机上正常 |
| **自动化测试** | 单测/集成测试输出 | 在特定环境下通过 | 未覆盖路径、真实外部系统 |
| **真实运行** | 真机/CI/生产日志 | 在该环境该路径下可用 | 其它设备/网络 |
| **独立判断** | SOL 的 REVIEW 结论 | 对材料与候选匹配性的独立意见 | 物理执行、文件读取 |
| **执行报告** | ZCode 自述「已修好」 | ZCode 做了什么 | 独立验证 |

禁止的替换：用执行报告顶替独立判断、用独立判断顶替测试证据、用测试证据顶替真机运行、
用旧版本的测试结果顶替新候选的测试结果。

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
| 对终审的影响 | 不由 ZCode 宣布「已消除/已豁免」，保留给真实 SOL 裁定 |

H1 的完整清单见 `references/conditions.md` §3；本地取证工件（哈希清单与四方比对脚本输出）放在
任务临时目录，不入库、不覆盖历史记录。

## 7. 报告里的候选绑定

最终报告至少绑定：

- `candidate_sha256`（评审时与交付时两次计算，必须相同）。
- `git_head` / `tracked_sha256`（源码树）。
- APK / 构建产物 SHA-256（若涉及）。
- 测试与运行命令、结果、时间。
- 记录文件路径与 `reply_sha256`。

任何一项缺失，报告中必须写 NOT VERIFIED，不能省略后当作已满足。历史越界（H1）的证据与其
NOT VERIFIED 项必须与普通条件分开列，不能合并成「已处理」。
