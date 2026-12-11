# 退役 Dot 协议文档（只读归档）

v11.0.0 删除 Dot 通信/治理层时，`references/` 下 6 份协议文档从工作树移除。依据原始任务
C2 的「处理原则」——历史文档、历史任务记录和历史证据不擅自删除——这里保存退役前最后一份
内容（逐字节等于 `HEAD c49b2377` 的 Git 对象），只读保留，**不参与运行时分发**，也不作为
当前协议依据。该处理原则是行为约束，不是 C2 的验收子项；迁移前历史全集缺口独立登记为
`references/conditions.md` §5 的 H2。

| 文件 | 原路径 | SHA-256 |
|---|---|---|
| `agent-bridge.md` | `references/agent-bridge.md` | `b669090aec9ef5d387501a58e484cc93af39e25a91675b0291cd74b92d9f30d6` |
| `dot.md` | `references/dot.md` | `1a59cbedbbf0556c0f897dfc880aa0525f81f0c05759f21f23286353b9b57147` |
| `model-inference.md` | `references/model-inference.md` | `ab2a76f48bfd2577af94567f66ebea7c860e117dd52242637c21657639c6361c` |
| `review-ledger.md` | `references/review-ledger.md` | `b86852f8714f03a01ced5065a590a08e6ad9ae9e076f879d1a47d8531690f4b8` |
| `review.md` | `references/review.md` | `eea05457a06ae714663dacef8c080cea7dc1a7f6b455ded02d9746aef1acdfd4` |
| `workflow.md` | `references/workflow.md` | `0c49018f3ae455124112f2579ca5d1f515dc0a1cae74f40090733f1d45de3a23` |

归档来源：`/media/vdb/projects/copilot`，`HEAD c49b2377`（v10.3.0）。每份文件的
SHA-256 由 `git cat-file -p HEAD:<原路径>` 与归档文件分别计算并逐字比对得出。

这些文件描述的是已退役的 Dot 任务治理、浏览器协作与 sending 语义，保留它们只用于
历史审计，不构成恢复或授权。当前协议见 `SKILL.md`、`references/consult.md`、
`references/final-review.md`、`references/conditions.md`。
