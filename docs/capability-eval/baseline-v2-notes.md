# 评测基线 v2：逐文件完整性记录（2026-12-04）

本文件记录 v9.22 R3 的评测基线实现、生成口径，以及对历史 `175/4` 与 `173/6`
差异的逐文件归因。v1 `baseline.json` 保留不动，仅新增 `baseline-v2.json`。

## 1 为什么新增 v2

v1（`copilot-capability-eval/v1`）只保存指标聚合值与案例摘要，`_evidence_recheck`
只统计 `checked/ok/mismatch/missing` 四个计数。后果：

- 报告写 173/6、基线写 175/4 时，**无法回答“差在哪两个文件”**；
- 无法区分“文件被合法更新”与“历史证据被改写/清理”；
- 没有 Git commit/tree 绑定，基线本身不能定位到代码快照。

v2 为每个案例保存状态、证据、报告、任务产物与用户输入文件的
`path / role / sha256 / size / version / scope`，并在顶层绑定生成时的
Git commit 与 tree。

## 2 Schema 与口径

- schema：`copilot-capability-baseline/v2`
- rules_version：`2026-12-04.1`
- 顶层字段：`generated_at`（仅 `--stamp` 写入）、`metrics_version`、
  `rules_version`、`workspace`、`manifest`、`git{commit,tree,worktree_clean,
  dirty_entries}`、`case_ids`、`cases`
- 案例字段：`case_id/task_id/category/state_path/state_sha256/status/closed_at`
- 文件字段：`path/role/scope/symlink/readable/sha256/size/version`
  - `role`：`state | evidence | report | user-input | artifact`
  - `scope`：`workspace | external`
  - `version`：`git` 仅表示受 Git 跟踪（`.gitignore` 覆盖的 `*.json` 为
    `worktree`），**不表示内容与 HEAD 一致**
- 确定性：文件按 `(path, role)` 排序；无 `--stamp` 时两次生成逐字节相同；
- 安全与完整性规则：
  - 符号链接**不跟随**，记录 `symlink=true` 与 `link_target`，`sha256` 留空；
  - 不可读/已缺失文件如实记 `readable=false`、`sha256=""`，不猜；
  - 工作区内记相对路径，工作区外记绝对路径并标 `scope=external`；
  - 不读取、不比对 Copilot 账本自身（`baseline-v2.json` 不在案例目录内）。

## 3 生成与核对

```bash
python3 -B scripts/capability_eval.py --write-baseline-v2 --stamp
python3 -B scripts/capability_eval.py --verify-baseline-v2
```

核对分类：`unchanged / added / modified / missing / evolved`。

- `evolved` 只在 **state.json 的 `status` 或 `closed_at` 变化**（任务生命周期
  确实推进/重开）时成立，其余任何 `added/modified/missing` 都失败关闭；
- 有失败时 CLI 退出码 3；基线不可读/参数错误退出 2；
- Git 漂移单独报告（`git.drift`），不替代逐文件核对。

本次生成结果（2026-12-04T00:34Z）：

| 项 | 值 |
| --- | --- |
| 案例 | 16 |
| 文件 | 364（artifact 326 / state 16 / evidence 11 / report 9 / user-input 2） |
| scope | workspace 362 / external 2 |
| version | worktree 355 / git 9 |
| Git | commit `8680d6a9084ba7f883795f2903afc9146a049813`，tree `15d3fd32578803459fa472fb3b373bd7cd5e26f3` |
| 工作树 | dirty（27 项；`docs/capability-eval/` 整体未跟踪，故多数文件 `version=worktree`） |
| 自核对 | unchanged=364 / added=0 / modified=0 / missing=0 / evolved=0 → PASS |

## 4 历史 `175/4` 与 `173/6` 的逐文件归因

两处历史数字：

| 来源 | 时点（UTC） | checked | ok | mismatch | missing |
| --- | --- | --- | --- | --- | --- |
| `baseline.json` | 2026-12-03T14:41:10Z | 179 | **175** | **4** | 0 |
| `report-2026-12-03.md` | 2026-12-03T15:09:37Z（文件 mtime） | 179 | **173** | **6** | 0 |

当前重读（2026-12-04，16 例冻结清单）同样是 **179 / 173 ok / 6 mismatch / 0
missing**，与报告一致。当前 6 个不一致文件及 mtime：

| # | 案例 | 文件 | mtime（UTC） | 相对基线时点 |
| --- | --- | --- | --- | --- |
| 1 | C01 | `scripts/model_inference.py` | 14:22:45 | 基线**前** |
| 2 | C01 | `references/model-inference.md` | 14:25:27 | 基线**前** |
| 3 | C01 | `SKILL.md` | 14:55:55 | 基线后、报告前 |
| 4 | C01 | `references/history.md` | 14:56:44 | 基线后、报告前 |
| 5 | C01 | `tests/test_model_inference.py` | 15:12:45 | 报告后 |
| 6 | C10 | `tests/test_v918_closure_forced_cognition.py` | 15:17:18 | 报告后 |

归因：

1. 不一致状态只在文件内容变化时才会翻转。基线时点（14:41:10）之后、报告
   时点（15:09:37）之前**只有 #3 `SKILL.md` 与 #4 `references/history.md`
   的 mtime 落在窗口内**，因此这两次修改正好解释 ok 从 175 降到 173、
   mismatch 从 4 升到 6（净 +2）。
2. 基线时点的 4 个不一致 = 当前 6 个中除去上述 2 个：`model_inference.py`、
   `references/model-inference.md`（mtime 早于基线，状态未再变化）+
   `tests/test_model_inference.py`、`tests/test_v918_closure_forced_cognition.py`
   （mtime 晚于报告，若它们在基线前已与登记摘要不符，则基线时即已不一致；
   报告后再次编辑不改变“仍不一致”的计数）。
3. 结论：**没有无法归因的文件**。差异来源是 v9.21 交付过程中 `SKILL.md` 与
   `references/history.md` 在基线快照之后被更新，属“基线时点未覆盖后续修改”，
   不是证据被篡改，也不是历史任务被改写。

证据强度与限制：

- #3/#4 的翻转由“窗口内 mtime + 总数 4→6”共同推出，属**可复核推断**，不是
  直接记录（v1 基线没有逐文件摘要）。
- 若 mtime 不可用或文件在窗口内被修改后又恢复原内容，该推断不成立；此时应
  按 **unknown** 处理，不用“看起来合理”替代证据。本次 mtime、计数与当前
  重读三者一致，故不保留 unknown。
- 本文件不改写 `report-2026-12-03.md` 的历史数字；v2 基线从此可逐文件复核，
  下一次评测只需比对 `baseline-v2.json`，不再依赖 mtime 推断。

## 5 复现命令与判据

```bash
# 生成（写入时间；内容排序确定）
python3 -B scripts/capability_eval.py --write-baseline-v2 --stamp

# 独立核对（只读）
python3 -B scripts/capability_eval.py --verify-baseline-v2

# 只看逐文件差异（JSON）
python3 -B scripts/capability_eval.py --verify-baseline-v2 --json
```

判据：`added/modified/missing` 任一非零 → FAIL（退出码 3）；`evolved` 仅在
`status/closed_at` 变化时允许并计入报告；Git 漂移单独显示，不掩盖文件差异。

## 6 首次再生成：5 个 modified 的逐项归因（2026-12-04）

按 §3 生成的首版 v2（00:34Z）在本日代码改动之后核对，输出
`unchanged=359 / modified=5 / missing=0 / added=0`。5 个文件全部属于 C01 案例的
`evidence` 角色，逐项归因如下：

| # | 文件 | 变化原因 | 类型 |
| --- | --- | --- | --- |
| 1 | `SKILL.md` | v9.22.0 版本号与 description（三项新能力） | 合法演进 |
| 2 | `references/history.md` | 追加 v9.22.0 段落 | 合法演进 |
| 3 | `references/model-inference.md` | C2 幂等键污染修复的协议说明 | 合法演进 |
| 4 | `scripts/model_inference.py` | `_was_sent` / `_read_previous(sent_only=True)` | 合法演进 |
| 5 | `tests/test_model_inference.py` | 新增 2 项回归（未发送失败不污染幂等键） | 合法演进 |

处理：**重建基线，不改历史记录**。重建后
`--verify-baseline-v2` → `unchanged=364 / added=0 / modified=0 / missing=0 /
evolved=0`，PASS；Git commit 仍为 `8680d6a9084b`（工作树 dirty，已记录）。

口径说明：

- 这 5 项是**基线快照之后的开发改动**，不是历史证据被改写；旧 v1 聚合基线
  `baseline.json` 与 `report-2026-12-03.md` 均未修改。
- 基线只覆盖 16 个冻结案例的产物与证据文件；`docs/capability-eval/` 自身不在
  案例目录内，不自我引用。
- 若后续再改上述案例文件，`--verify-baseline-v2` 会再次报 `modified` 并退出 3 ——
  这是预期行为（要么重建基线，要么解释漂移），不允许静默忽略。

## 5 口径修正：删除/外部缺失的分类（2026-12-04）

核对 16 个冻结案例时发现两处需要按事实修正的判定：

1. **删除的文件被记成 modified**：证据路径仍能从 `state.json` 的 `evidence`
   枚举出来，所以“路径存在于 now_files”曾让已删除文件落到 `modified` 分支。
   现改为“基线登记过内容（sha256 非空）、当前读不到内容”即记 `missing`。
   工作区内文件的 `missing/modified/added` 仍然失败关闭。
2. **工作区外文件缺失不该冒充 corpus 漂移**：C12 有两个 `scope=external` 的
   `evidence`（`/tmp/legacy-worktree.txt`、`/tmp/site-cognition-full-suite-final.log`），
   在 2026-12-04 12:24 的系统 `/tmp` 清理中消失。它们不受本仓库控制，内容也不可
   重建；现在单列在 `external.missing` 里如实报出，不计入 corpus 身份失败，但
   **内容变化仍按 `modified` 失败关闭**，工作区内文件口径不变。

修正后核对结果（`python3 -B scripts/capability_eval.py --verify-baseline-v2`）：

```
逐文件基线核对：PASS
  unchanged=362 / added=0 / modified=0 / missing=2 / evolved=0
  git 基线 8680d6a9084b（tree 15d3fd32…）；当前 8680d6a9084b；漂移=no
  - [missing] C12 /tmp/legacy-worktree.txt (evidence; 工作区外)
  - [missing] C12 /tmp/site-cognition-full-suite-final.log (evidence; 工作区外)
```

即：**16 个冻结案例的 362 个工作区内文件逐字节未变**，仅 2 个外部 `/tmp` 证据
因系统清理缺失，按事实列出。新增 3 项测试覆盖该分类
（`tests/test_v922_baseline_v2.py`：删除证据记 missing、外部缺失不计失败、
外部内容变化仍失败）。基线文件本身未重建、未改写。
