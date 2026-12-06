# Copilot 真实能力评测（capability-eval）

本目录是 Copilot 真实能力评测的**数据集与结果住所**。评测回答一个具体问题：

> Copilot 的参与，是否让 ZCode 的任务更准确、更省事、更少返工？

评测不另建平台：数据来自已有的任务台账（`.copilot-tasks/*/state.json`）、审计记录
（`SC*.raw.txt`、`.cognition-audit.jsonl`）、证据登记与交付记录，指标由
`scripts/capability_eval.py` 只读计算。零模型调用、零网络、不写工作区。

## 1. 数据集

- **案例来源**：本工作区全部已收口任务台账。选择规则是确定性的分层抽样：按固定类别
  顺序（`visual > cross_session > intervention > cognition > long_running > complex >
  bugfix > release > mechanical > ordinary`）每类先取一个，再按 `task_id` 补齐到上限
  （默认 16 例，满足 10–20 例的要求）。
- **默认排除**：未收口任务与评测任务自身。排除不是为了筛掉失败——筛选只发生在**建清单**
  这一步，且规则固定；清单一旦冻结，后续评测不因结果好坏增删案例。
- **冻结**：`cases.json` 记录 `case_id`（`C01`…，只追加、不改写）、`state_path` 与
  `state_sha256`。摘要变化记为“案例数据漂移”，结果仍按当前数据计算并显式标记，不丢案例。
- **补齐方向**：新案例只追加新 `case_id`；需要替换时新建清单版本，不覆盖旧清单。

重建清单（规则改动或数据不可读时）：

```bash
python3 -B scripts/capability_eval.py --select
```

## 2. 五维指标

每项指标都带口径标签（沿用 `efficiency_report.py`）：

- `measured`：台账/文件直接计数或可复算派生；
- `proxy`：间接代理，不能单独证明结论；
- `unavailable`：没有可靠来源，不猜测（值为空，不填 0 冒充数据）。

| 维度 | 指标 | 口径 | 说明 |
| --- | --- | --- | --- |
| 任务成功 | 自报收口 PASS / 成功率 | proxy | 收口结论来自 ZCode 自检，没有独立复核不能当作真实验收 |
| | 独立复核通过 / 存疑 / 未通过 / 无法识别 / 覆盖率 | measured | 只有清单显式提供 `recheck` 且状态可识别的案例才算实测；`plausible` 单列，不并入通过或失败；状态为空/拼错的单列“无法识别”且不计入覆盖率；其余逐案标“未验证” |
| 认知增益 | 有认知调用的案例、调用次数、Token、延迟 P50/P95 | measured | 只汇总台账里有 usage / latency 的调用，缺数据不猜 |
| | 建议采纳 / 部分采纳 / 拒绝 / 暂缓 / 未处置、处置率 | measured | 来自 v9.19 起登记的逐条建议处置；未处置不得靠改口径隐藏 |
| | 复核发现的问题数 | proxy | 来自复核调用的 `findings_count`，不代表已修复或全部有效 |
| 执行效率 | 任务时长 P50/P95、工作项完成/失败/重跑、任务重开 | measured | 时长 = 台账 `created` 到 `closed_at`/`updated` |
| | 每次认知 Token | proxy | 调用与 Token 的比值，不等于认知成本收益 |
| | 要求测试的案例数 | measured | 来自合同 `test_policy.commands` |
| 人工介入 | 阻塞 / 已解除、用户输入条数、多会话案例、重开案例 | measured | 用户输入来自 `.user-inputs.jsonl` |
| 证据质量 | 证据总数、归档数、引用数、引用去重率、条件证据覆盖 | measured | 引用去重率 = 唯一引用 / 全部引用 |
| | 文件型证据重读：检查 / 一致 / 不符 / 缺失 | measured | 评测时点重读；历史文件被清理属于“现在不可复核”，不反推登记时无效 |
| 阶段与缺陷 | PWW 案例、质量告警、已知交付缺陷、目标偏差 | mixed | 缺陷与偏差缺客观标注时一律计“未验证”，不自动猜测 |

## 3. 冻结判据与基线

- `metrics_version`（当前 `2026-12-06.1`）标识指标口径。**改口径必须升版本**，旧基线
  随之标记不可比。`2026-12-06.1` 起独立复核分三态（`verified`/`plausible`/`failed`）：
  `plausible` 表示证据方向成立但有未覆盖部分，单列计数，不并入通过或失败；历史清单里的
  `pass`/`fail` 仍按 `verified`/`failed` 读取，不改写旧清单。
- 覆盖率与自报成功率的分母都是**清单全部案例**：不可读案例不剔除，也不能被算作成功。
  提供了 `recheck` 但状态无法识别的案例单列 `success_recheck_invalid`，不进覆盖率分子。
- `baseline.json` 记录 `case_ids`、`metrics_version`、各指标数值与逐案收口事实。
- 比较规则：只有 `case_ids` 与 `metrics_version` **都相同**才输出数值变化；否则
  `comparable=false`，不比较，避免用不同分母制造“提升”。
- 基线只增不改：新的口径写新基线文件，不用新结果覆盖旧基线来伪造进步。

生成/更新基线（仅在口径冻结后执行）：

```bash
python3 -B scripts/capability_eval.py --write-baseline
```

生成 Markdown 结果：

```bash
python3 -B scripts/capability_eval.py --markdown docs/capability-eval/report-YYYY-MM-DD.md
```

## 4. 防美化约束

1. 失败案例、不可读案例、数据漂移案例都留在清单与分母里，逐案列出原因。
2. 缺数据的指标标 `unavailable`，不填 0、不剔除样本、不改评分规则。
3. 自报 PASS 只算 `proxy`；没有独立复核就明确写“未验证”，不升级为实测。
4. 认知增益没有反事实对照：调用量、建议处置只是代理指标，不能证明因果。
5. 交付缺陷与目标偏差没有客观台账时不得编造；需要人工复核的逐案登记。
6. 文件型证据重读不符/缺失如实计入；对“源码类证据在任务后被后续合法修改”的情况，
   记为“现在不可复核”，不作篡改指控。

## 5. 已知限制（初始评测，2026-12-03）

- 16 例全部来自本人历史任务，且全部为自报 PASS；没有 PARTIAL/BLOCKED 终态案例，
  成功率不能推断真实成功率。
- 16 例中只有 6 例发生过认知调用；认知增益的分母很小。
- 清单尚未提供任何独立 `recheck`，独立复核覆盖率为 0，“成功”只能是自报口径。
- 交付缺陷与目标偏差全部未标注，按“未验证”计。
- 证据重读发现 6/179 条文件型证据摘要与当前文件不一致，原因是任务后源码被后续版本合法
  修改（其中 5 条来自 C01：v9.21.0 修改了它登记过的 `model_inference.py` 等；1 条来自
  C10）。这表示该证据“现在不可复核”，不代表登记时无效，也不作篡改指控。因此
  `evidence_files_ok/mismatch` 会随工作树前进而移动，与冻结基线比较时出现 ±N 属预期，
  不能读作“历史质量下降”。
- 评测只覆盖单工作区；跨项目结论需要独立清单，不能用本清单外推。

## 6. 可重复性

同一清单、同一数据、同一 `metrics_version` 下，输出逐字节稳定（`--stamp` 才写入
生成时间）。回归测试：`tests/test_capability_eval.py` 覆盖确定性选择、失败不排除、
漂移标记、基线不可比、证据重读与只读性。

## 7. 逐文件基线 v2（2026-12-04）

`baseline.json`（v1）只有聚合值，无法定位“哪个文件不一致”。v2 新增
`baseline-v2.json`（schema `copilot-capability-baseline/v2`），逐案例逐文件记录
`path/sha256/size/role/version/scope`，并绑定生成时的 Git commit 与 tree；v1 保留
不动。

```bash
python3 -B scripts/capability_eval.py --write-baseline-v2 --stamp
python3 -B scripts/capability_eval.py --verify-baseline-v2   # 差异时退出码 3
```

核对分 `unchanged/added/modified/missing/evolved`；只有 `state.json` 的
`status/closed_at` 变化算 `evolved`，其余差异失败关闭。删除的文件记 `missing`
（基线登记过 sha256、当前读不到内容），不会因为路径仍能从 `state.json` 枚举出来
就降级成 `modified`。符号链接不跟随；工作区外文件标 `external`，其缺失单列在
`external.missing` 里如实报出（例如系统清理 `/tmp`），不计入 corpus 身份失败，
但**内容变化仍按 `modified` 失败关闭**，工作区内文件的 `missing/modified/added`
口径不放松。历史 `175/4` 与 `173/6` 的逐文件归因见
[`baseline-v2-notes.md`](baseline-v2-notes.md)。

## 8. 三态独立复核（2026-12-06）

`cases-recheck-2026-12-06.json` 在原 16 例冻结清单上补充逐案 `recheck`，评测结果见
`report-2026-12-06.md`。要点：

- 16 例全部有独立复核结论，但**只有 1 例 verified**（C02），14 例 plausible（证据自洽、
  存在未覆盖部分），1 例 failed（C13：缺少原始推送/CI/父链输出，无法确认合并与交付范围）。
- 因此“16/16 自报 PASS”只保留为 `proxy`；本轮如实口径是 1 通过 / 14 存疑 / 1 未通过，
  覆盖率 1.000（16 个可识别结论 / 16 个案例；无法识别为 0）。plausible 不是通过，
  也不能当失败。
- 旧 `cases.json`、`baseline.json`、`baseline-v2.json` 未改写；`metrics_version` 升到
  `2026-12-06.1` 后与旧基线不可比，不输出“提升/下降”。
- 已知限制不变：16 例全部来自本人历史任务、全部为自报 PASS，没有终态 PARTIAL/BLOCKED
  案例；三态覆盖的是“收口结论可复核程度”，不是真实成功率。
